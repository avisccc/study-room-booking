"""學生端入口與房間查詢。共用服務由 C 提供，服務未就緒時不回傳空房。"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date, timedelta

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for
from flask_wtf.csrf import CSRFError, generate_csrf
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from app.models import (
    Booking, BookingInvitation, BookingStatus, InvitationStatus, StudyRoom, WaitlistEntry, WaitlistStatus,
)
from app.services import auth_service, booking_lifecycle_service as lifecycle, notification_service, room_service
from app.services import booking_service, invitation_service, student_records, waitlist_service
from app.services.availability_policy import AvailabilityPolicy, Violation
from app.services.time_slot import TimeSlot

student = Blueprint("student", __name__, url_prefix="/student")


@student.before_request
def require_student():
    # 與 Flask-WTF 使用的 Flask session cookie 分開。
    token = request.cookies.get(current_app.config.get("AUTH_COOKIE_NAME", "waterfall_auth"))
    identity = auth_service.require_student(token, session=db.session())
    if identity.role != "STUDENT" or not identity.student_db_id:
        raise auth_service.AuthError(403, "FORBIDDEN", "需要學生身分")
    g.student = identity
    if "auth.logout_submit" in current_app.view_functions:
        g.logout_url = url_for("auth.logout_submit")

    # 延後載入，避免尚未合併的時間模組阻斷其他 Blueprint 及 /health。
    try:
        from app.time_utils import CampusTime, SystemClock
    except ModuleNotFoundError as exc:
        if exc.name != "app.time_utils":
            raise
        raise NotImplementedError("缺少共用時間服務") from exc
    g.campus = CampusTime
    clock = current_app.config.get("CLOCK") or SystemClock()
    g.now = clock.now()
    g.local_now = CampusTime.to_taipei(g.now)


@student.after_request
def private_response(response):
    response.cache_control.no_store = True
    return response


def _api():
    return request.endpoint.startswith("student.api_")


def _error(message, code):
    if _api():
        return {"error": message}, code
    return render_template("student/base.html", error=message), code


@student.errorhandler(CSRFError)
def invalid_csrf(error):
    return _error("表單驗證失敗，請重新整理頁面再送出。", 400)


@student.errorhandler(auth_service.AuthError)
def auth_error(error):
    db.session.rollback()
    message = "請先登入學生帳號。" if error.status_code == 401 else "此功能僅供學生使用。"
    if _api():
        return _error(message, error.status_code)
    login_url = url_for("auth.login_page") if "auth.login_page" in current_app.view_functions else None
    return render_template("student/base.html", error=message, login_url=login_url), error.status_code


@student.errorhandler(NotImplementedError)
@student.errorhandler(booking_service.DeviceActivationError)
@student.errorhandler(SQLAlchemyError)
def unavailable(error):
    db.session.rollback()
    current_app.logger.error("學生服務暫時無法使用 (%s)", type(error).__name__)
    return _error("服務暫時無法使用，請稍後再試。", 503)


@contextmanager
def student_operation(scope, **command_locks):
    """同一交易先補算，再執行用例。只有提交成功的通知才能交給寄送服務。

    用例須鎖定房間時，以 command_locks 傳入 lifecycle.lock_scopes 的對象，與補算一起依固定順序鎖定。
    """
    session = db.session()
    ids = []
    try:
        if scope is not None:
            if command_locks:
                lifecycle.lock_scopes((scope,), now=g.now, session=session, **command_locks)
            # FR-42：開始與結束提醒只由館員查詢觸發。
            result = lifecycle.reconcile_bookings_in_scope(
                scope, now=g.now, include_reminders=False, session=session
            )
            ids.extend(result.enqueued_notification_ids)
            session.flush()
        yield ids
        session.commit()
    except Exception:
        session.rollback()
        raise

    if ids:
        try:
            notification_service.dispatch_notifications(tuple(dict.fromkeys(ids)), session=session)
            session.commit()
        except Exception as exc:
            session.rollback()
            current_app.logger.error("通知寄送中斷，保留原通知紀錄 (%s)", type(exc).__name__)


def _room_scope(room_ids, slot, *, requester_id=None):
    """SRS §5.5 僅選重疊紀錄的 ID，不能用 start_from 排除較早開始的占用。"""
    if not room_ids:
        return None

    def overlapping(model, statuses):
        return tuple(db.session.scalars(select(model.id).where(
            model.room_id.in_(room_ids), model.status.in_(statuses),
            model.start_time < slot.end, model.end_time > slot.start,
            model.start_time <= g.now,
        ).order_by(model.id)))

    bookings = overlapping(Booking, (BookingStatus.BOOKED, BookingStatus.CHECKED_IN))
    waiting = overlapping(WaitlistEntry, (WaitlistStatus.WAITING,))
    if requester_id is not None:
        # 寫入前另補算本人跨房的到期紀錄，與指定房間的重疊紀錄取聯集。
        own = db.session.scalars(select(Booking.id).where(
            Booking.requester_id == requester_id, Booking.start_time <= g.now,
            Booking.status.in_((BookingStatus.BOOKED, BookingStatus.CHECKED_IN)),
        ))
        return _exact_scope(tuple(sorted(set(bookings).union(own))), waiting)
    return _exact_scope(bookings, waiting, room_ids=room_ids)


def _exact_scope(bookings, waiting=(), *, room_ids=None):
    if not bookings and not waiting:
        return None
    # 保留空 tuple，避免只查預約或候補時擴大另一類紀錄的範圍。
    return lifecycle.ReconcileScope(room_ids=room_ids, booking_ids=bookings, waitlist_ids=waiting)


def _query_values():
    next_hour = g.local_now + timedelta(hours=1)
    return {
        "date": request.args.get("date", next_hour.date().isoformat()),
        "start": request.args.get("start", str(next_hour.hour)),
        "end": request.args.get("end", str(next_hour.hour + 1)),
        "min_capacity": request.args.get("min_capacity", "").strip(),
        "equipment": tuple(dict.fromkeys(request.args.getlist("equipment"))),
    }


def _parse_slot(values):
    try:
        day = date.fromisoformat(values["date"])
        if day.isoformat() != values["date"]:
            raise ValueError
    except ValueError:
        raise ValueError("請輸入有效的查詢日期。") from None
    if values["start"] not in map(str, range(24)) or values["end"] not in map(str, range(1, 28)):
        raise ValueError("請選擇整點的開始及結束時間。")
    start, end = int(values["start"]), int(values["end"])
    try:
        finish = day + timedelta(days=end > 24)
        return TimeSlot.create(
            g.campus.make_taipei_datetime(day, start),
            g.campus.make_taipei_datetime(finish, end - 24 if end > 24 else end),
            campus_tz=g.campus.TZ,
        )
    except OverflowError:
        raise ValueError("查詢日期超出支援範圍。") from None


def _room_filter(min_capacity=None, equipment_tags=()):
    # main 骨架與 C 的房間服務均預設只列啟用房間。
    if hasattr(room_service, "RoomFilter"):
        return room_service.RoomFilter(min_capacity=min_capacity, equipment_tags=equipment_tags)
    return room_service.RoomSearchFilter(min_capacity=min_capacity, equipment_tags=equipment_tags)


def _parse_search(values):
    slot = _parse_slot(values)
    raw = values["min_capacity"]
    if raw and (not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or not 1 <= int(raw) <= 2147483647):
        raise ValueError("最低容量須為正整數。")
    filters = _room_filter(int(raw) if raw else None, values["equipment"])
    return slot, filters


def _hours(room, slot):
    """依日期顯示特定日覆寫或每週時段。可否預約一律由 A01 與房間服務判斷。"""
    lines = []
    rules = room.schedules if hasattr(room, "schedules") else room.open_schedules
    for day in slot.hours_by_date():
        special = [s for s in rules if s.specific_date == day]
        schedules = special or [
            s for s in rules if s.specific_date is None and s.day_of_week == day.weekday()
        ]
        times = sorted(f"{s.open_hour:02}:00–{s.close_hour:02}:00" for s in schedules)
        lines.append((day, "、".join(times) or "未開放"))
    return lines


@student.get("", strict_slashes=False)
@student.get("/rooms")
def rooms():
    values = _query_values()
    tags = sorted({
        tag for equipment in db.session.scalars(
            select(StudyRoom.equipment_tags).where(StudyRoom.is_active.is_(True))
        ) for tag in equipment
    })
    try:
        slot, filters = _parse_search(values)
        if not set(filters.equipment_tags).issubset(tags):
            raise ValueError("所選設備已無法使用，請重新選擇。")
    except ValueError as exc:
        return render_template("student/rooms.html", values=values, tags=tags, error=str(exc)), 400

    matched = room_service.list_study_rooms(filters, session=db.session())
    active = sorted((room for room in matched if room.is_active), key=lambda room: room.name)
    scope = _room_scope(tuple(room.id for room in active), slot)
    with student_operation(scope):
        rows = []
        for room in active:
            check = AvailabilityPolicy.check_room(room.id, slot, now=g.now, session=db.session())
            rows.append({
                "id": room.id, "name": room.name, "capacity": room.capacity, "tags": room.equipment_tags,
                "hours": _hours(room, slot), "available": check.available,
                "occupied": Violation.ROOM_CONFLICT in check.violations,
                "reasons": sorted(v.value for v in check.violations if v != Violation.ROOM_CONFLICT),
            })
    return render_template(
        "student/rooms.html", values=values, tags=tags, rows=rows,
        start=g.campus.to_taipei(slot.start), end=g.campus.to_taipei(slot.end),
    )


@student.get("/records")
@student.get("/api/records", endpoint="api_records")
@student.get("/waitlist", endpoint="waitlist", defaults={"waitlist_only": True})
@student.get("/api/waitlist", endpoint="api_waitlist", defaults={"waitlist_only": True})
def records(waitlist_only=False):
    actor = g.student.student_db_id
    page = request.args.get("page", "1")
    if not page.isascii() or not page.isdecimal() or len(page) > 9 or int(page) < 1:
        return _error("頁碼須為正整數。", 400)
    page = int(page)
    keys, more = student_records.page_keys(
        actor, page, now=g.now, session=db.session(), waitlist_only=waitlist_only
    )
    scope = _exact_scope(
        tuple(key.id for key in keys if key.due and key.kind == "booking"),
        tuple(key.id for key in keys if key.due and key.kind == "waitlist"),
    )
    with student_operation(scope):
        rows = student_records.load_page(actor, keys, campus=g.campus, now=g.now, session=db.session())
    if _api():
        key = "waitlist" if waitlist_only else "records"
        return {key: rows, "page": page, "has_next": more, "csrf_token": generate_csrf()}
    return render_template("student/records.html", rows=rows, page=page, more=more, waitlist_only=waitlist_only)


@student.get("/invitations")
@student.get("/api/invitations", endpoint="api_invitations")
def invitations():
    actor = g.student.student_db_id
    keys = student_records.pending_invitation_keys(actor, session=db.session())
    with student_operation(_exact_scope(tuple(key.id for key in keys))):
        # 補算可能已關閉部分邀請，重新讀取後只提供本人的待回覆項目。
        rows = student_records.load_page(actor, keys, campus=g.campus, now=g.now, session=db.session())
        pending = [row for row in rows if row["pending_invitation_id"]]
    if _api():
        return {"invitations": pending, "csrf_token": generate_csrf()}
    return render_template("student/invitations.html", rows=pending)


@student.post("/invitations/<invitation_id>/accept", defaults={"accept": True})
@student.post("/invitations/<invitation_id>/reject", defaults={"accept": False})
@student.post("/api/invitations/<invitation_id>/accept", endpoint="api_accept", defaults={"accept": True})
@student.post("/api/invitations/<invitation_id>/reject", endpoint="api_reject", defaults={"accept": False})
def reply_invitation(invitation_id, accept):
    actor = g.student.student_db_id
    invitation = db.session.execute(
        select(BookingInvitation.booking_id, BookingInvitation.status)
        .where(BookingInvitation.id == invitation_id, BookingInvitation.invitee_id == actor)
    ).one_or_none()
    if invitation is None:
        return _error("找不到本人的邀請。", 404)
    if invitation.status != InvitationStatus.PENDING:
        return _error("邀請已回覆或結束，請查看我的紀錄。", 409)
    try:
        data = _input()
        if set(data) - {"csrf_token"} != (set() if accept else {"reason"}):
            raise ValueError("接受邀請無須額外欄位，拒絕時請只填寫原因。")
        if not accept:
            reason = data["reason"]
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("請填寫拒絕原因。")
    except ValueError as exc:
        return _error(str(exc), 400)

    booking_id = invitation.booking_id
    with student_operation(_exact_scope((booking_id,))) as ids:
        # 逾期由補算先結案。業務拒絕仍須提交這次補算與通知。
        status, message = db.session.execute(
            select(Booking.status, Booking.status_reason).where(Booking.id == booking_id)
        ).one()
        if status != BookingStatus.PENDING_CONFIRMATION:
            return _error(message or "邀請已結束。", 409)
        context = dict(campus_tz=g.campus.TZ, now=g.now, session=db.session())
        try:
            if accept:
                result = invitation_service.accept_invitation(invitation_id, actor, **context)
            else:
                result = invitation_service.reject_invitation(invitation_id, actor, reason.strip(), **context)
        except booking_service.BookingError as exc:
            return _error(str(exc), 409)
        ids.extend(result.enqueued_notification_ids)
        status = result.booking.status
        message = result.booking.status_reason
        if result.expired:
            return _error(message, 409)
        if status == BookingStatus.PENDING_CONFIRMATION:
            message = "已接受邀請，仍待其他受邀者回覆。目前尚未占房。"
    return _success(booking_id, status, message, waitlisted=result.waitlist_entry is not None)


def _owned(booking_id):
    return db.session.scalar(select(Booking).where(
        Booking.id == booking_id, Booking.requester_id == g.student.student_db_id,
    ))


def _input():
    if request.is_json:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError("請提供有效的 JSON 物件。")
        return data
    if any(len(values) != 1 for _, values in request.form.lists()):
        raise ValueError("請勿重複送出同一欄位。")
    return request.form.to_dict()


def _invitation_fields(data):
    if request.is_json:
        keys = data.get("invitees", [])
        consent = data.get("agree_to_waitlist", False)
        if not isinstance(keys, list) or any(not isinstance(k, str) or not k.strip() for k in keys):
            raise ValueError("受邀者請使用學號或 Email 字串陣列。")
        if not isinstance(consent, bool):
            raise ValueError("候補意向須為布林值。")
    else:
        keys = [k for k in re.split(r"[\s,，]+", data.get("invitees", "")) if k]
        consent = "agree_to_waitlist" in data
        if consent and data["agree_to_waitlist"] != "1":
            raise ValueError("候補意向無效。")
    if consent and not keys:
        raise ValueError("多人候補意向僅適用於有受邀者的申請。")
    return keys, consent


def _booking_page(values, booking=None, *, cancel=False, error=None, code=200, can_waitlist=False):
    if _api():
        if can_waitlist:
            return {"error": error, "can_waitlist": True}, code
        return _error(error, code)
    options = [] if cancel else room_service.list_study_rooms(_room_filter(), session=db.session())
    original = None
    if booking is not None:
        slot = booking_service._source_slot(booking, g.campus.TZ, db.session())
        original = {
            "id": booking.id, "room": booking.room.name,
            "start": g.campus.to_taipei(slot.start), "end": g.campus.to_taipei(slot.end),
            "pending": booking.status == BookingStatus.PENDING_CONFIRMATION,
        }
    return render_template(
        "student/booking_form.html", original=original, cancel=cancel, values=values, can_waitlist=can_waitlist,
        options=sorted((r for r in options if r.is_active), key=lambda r: r.name), error=error,
    ), code


def _success(key, status, message, code=200, *, target="student.records", **details):
    if _api():
        return {"id": key, "status": status.value, "message": message, **details}, code
    flash(message, "success")
    return redirect(url_for(target), code=303)


@student.get("/bookings/new")
@student.post("/bookings")
@student.post("/api/bookings", endpoint="api_create")
@student.route("/bookings/<booking_id>/edit", methods=["GET", "POST"])
@student.post("/api/bookings/<booking_id>/edit", endpoint="api_edit")
def booking_form(booking_id=None):
    actor = g.student.student_db_id
    booking = _owned(booking_id) if booking_id else None
    if booking_id and booking is None:
        return _error("找不到可操作的預約。", 404)
    if booking and booking.status != BookingStatus.BOOKED:
        return _error("僅可修改已預約的紀錄。待確認申請請先取消再重建。", 409)

    if request.method == "GET":
        if booking:
            slot = booking_service._source_slot(booking, g.campus.TZ, db.session())
            start, end = g.campus.to_taipei(slot.start), g.campus.to_taipei(slot.end)
            values = {
                "room_id": booking.room_id, "date": start.date().isoformat(),
                "start": str(start.hour), "end": str(end.hour + 24 * (end.date() - start.date()).days),
            }
        else:
            values = dict(_query_values(), room_id=request.args.get("room_id", ""))
        return _booking_page(values, booking)

    values = {}
    try:
        data = _input()
        fields = {"date", "start", "end", "room_id"}
        optional = set() if booking else {"invitees", "agree_to_waitlist"}
        if not fields.issubset(data) or set(data) - fields - optional - {"csrf_token"}:
            raise ValueError("請確認預約欄位完整，且未加入其他欄位。")
        if not isinstance(data["room_id"], str) or not data["room_id"].strip():
            raise ValueError("請選擇討論室。")
        values = {key: str(data[key]) for key in fields}
        if not booking:
            if not request.is_json:
                values.update({key: data[key] for key in optional if key in data})
            invitees, consent = _invitation_fields(data)
        slot = _parse_slot(values)
    except ValueError as exc:
        return _booking_page(values, booking, error=str(exc), code=400)

    room_id = values["room_id"]
    scope = _room_scope((room_id,), slot, requester_id=actor)
    room_ids = {room_id, booking.room_id} if booking else {room_id}
    error = None
    can_waitlist = False
    with student_operation(
        scope, room_ids=room_ids, student_ids=(actor,), booking_ids=(booking_id,) if booking else (),
    ) as ids:
        try:
            if booking and booking.room_id not in room_ids:
                # 等待鎖時原預約已換到其他房間，不得再追加房間鎖。
                raise booking_service.BookingError("紀錄已變更，請重新查詢")
            if booking:
                result = booking_service.modify_booking(
                    booking_id, actor, room_id, slot, now=g.now, session=db.session()
                )
            elif invitees:
                result = invitation_service.create_pending_booking(
                    room_id, slot, actor, invitees, agree_to_waitlist=consent, now=g.now, session=db.session()
                )
            else:
                result = booking_service.create_booking(room_id, slot, actor, now=g.now, session=db.session())
        except booking_service.BookingError as exc:
            # 業務拒絕發生於命令寫入前，仍須提交相關補算及通知。
            ids.extend(exc.enqueued_notification_ids)
            error = str(exc)
            can_waitlist = booking is None and not invitees and exc.only_room_conflict
        else:
            ids.extend(result.enqueued_notification_ids)
            key, status = result.booking.id, result.booking.status
    if error:
        return _booking_page(values, booking, error=error, code=409, can_waitlist=can_waitlist)
    if booking:
        return _success(key, status, "預約已修改，參與名單不變。")
    if status == BookingStatus.PENDING_CONFIRMATION:
        return _success(key, status, "邀請已送出，待全員接受後才會確認預約。目前尚未占房。", 201)
    return _success(key, status, "預約已成立。", 201)


@student.route("/bookings/<booking_id>/cancel", methods=["GET", "POST"])
@student.post("/api/bookings/<booking_id>/cancel", endpoint="api_cancel")
def cancel_booking(booking_id):
    booking = _owned(booking_id)
    if booking is None:
        return _error("找不到可操作的預約。", 404)
    pending = booking.status == BookingStatus.PENDING_CONFIRMATION
    if not pending and booking.status != BookingStatus.BOOKED:
        return _error("這筆預約已無法取消。", 409)
    if request.method == "GET":
        return _booking_page({}, booking, cancel=True)
    try:
        if set(_input()) - {"csrf_token"}:
            raise ValueError("取消預約無須提供其他欄位。")
    except ValueError as exc:
        return _error(str(exc), 400)

    actor = g.student.student_db_id
    slot = booking_service._source_slot(booking, g.campus.TZ, db.session())
    scope = _exact_scope((booking_id,)) if slot.start <= g.now else None
    error = None
    with student_operation(scope) as ids:
        try:
            if pending:
                result = invitation_service.cancel_pending_booking(
                    booking_id, actor, now=g.now, session=db.session()
                )
                if result.expired:
                    error = "申請已逾期，無法主動取消。"
            else:
                result = booking_service.cancel_booking(
                    booking_id, actor, campus_tz=g.campus.TZ, now=g.now, session=db.session()
                )
            ids.extend(result.enqueued_notification_ids)
        except booking_service.BookingError as exc:
            error = "申請已逾期，無法主動取消。" if pending and scope else str(exc)
    if error:
        return _error(error, 409)
    return _success(booking_id, BookingStatus.CANCELLED, "待確認申請已取消。" if pending else "預約已取消。")


@student.post("/bookings/<booking_id>/devices/activate")
@student.post("/api/bookings/<booking_id>/devices/activate", endpoint="api_activate_devices")
def activate_devices(booking_id):
    if _owned(booking_id) is None:
        return _error("找不到可操作的預約。", 404)
    try:
        if set(_input()) - {"csrf_token"}:
            raise ValueError("啟用設備無須提供其他欄位。")
    except ValueError as exc:
        return _error(str(exc), 400)

    with student_operation(_exact_scope((booking_id,))):
        try:
            result = booking_service.activate_devices(
                booking_id, g.student.student_db_id, now=g.now, session=db.session()
            )
        except booking_service.BookingError as exc:
            # 到期或未到場的結案、關機、記點及通知仍須提交。
            return _error(str(exc), 409)
        target = url_for("devices.list_devices_page", room_id=result.room_id)
        message = "已啟用本室設備。" if result.changed else "本室設備已在啟用狀態。"
        if _api():
            return {
                "id": booking_id, "room_id": result.room_id, "message": message,
                "changed": result.changed, "devices_url": target,
                "devices": [
                    {"id": d.id, "name": d.name, "is_activated": d.is_activated}
                    for d in result.devices
                ],
            }
    flash(message, "success")
    return redirect(target, code=303)


@student.get("/waitlist/new")
@student.post("/waitlist")
@student.post("/api/waitlist", endpoint="api_join_waitlist")
def join_waitlist():
    actor = g.student.student_db_id
    preview = request.method == "GET"
    try:
        data = request.args if preview else _input()
        fields = {"room_id", "date", "start", "end"}
        if not fields.issubset(data) or set(data) - fields - {"csrf_token", "agree_to_waitlist"}:
            raise ValueError("單人候補僅需討論室、日期、起訖時間與候補意向。")
        room_id = data["room_id"]
        if not isinstance(room_id, str) or not room_id.strip():
            raise ValueError("請選擇討論室。")
        if not preview:
            consent = data.get("agree_to_waitlist")
            if not (consent is True if request.is_json else consent == "1"):
                raise ValueError("請明確同意加入候補。")
        values = {key: str(data[key]) for key in fields}
        slot = _parse_slot(values)
        if slot.start <= g.now:
            raise ValueError("候補開始時間須晚於現在。")
    except ValueError as exc:
        return _error(str(exc), 400)

    scope = _room_scope((room_id,), slot, requester_id=actor)
    with student_operation(scope, room_ids=(room_id,), student_ids=(actor,)) as ids:
        if preview:
            check = AvailabilityPolicy.check(room_id, slot, actor, now=g.now, session=db.session())
            ids.extend(check.enqueued_notification_ids)
            if not check.only_room_conflict:
                if check.available:
                    return _error("此時段已空出，請重新查詢並直接預約。", 409)
                return _error("無法候補：" + "、".join(sorted(v.value for v in check.violations)), 409)
            name = db.session.scalar(select(StudyRoom.name).where(StudyRoom.id == room_id))
            return render_template(
                "student/waitlist.html", room=name, values=values,
                start=g.campus.to_taipei(slot.start), end=g.campus.to_taipei(slot.end),
            )
        # 送出時由服務鎖定後重驗。多人名單只能由全員接受的邀請流程建立。
        try:
            result = waitlist_service.join_waitlist(
                room_id, slot, actor, agree_to_waitlist=True, now=g.now, session=db.session()
            )
        except waitlist_service.WaitlistError as exc:
            ids.extend(exc.enqueued_notification_ids)
            return _error(str(exc), 409)
        ids.extend(result.enqueued_notification_ids)
        key, status = result.entry.id, result.entry.status
    return _success(key, status, "已加入候補，尚未取得預約。", 201, target="student.waitlist")


@student.post("/waitlist/<waitlist_id>/withdraw")
@student.post("/api/waitlist/<waitlist_id>/withdraw", endpoint="api_withdraw_waitlist")
def withdraw_waitlist(waitlist_id):
    actor = g.student.student_db_id
    entry = db.session.execute(
        select(WaitlistEntry.status, (WaitlistEntry.start_time <= g.now).label("due"))
        .where(WaitlistEntry.id == waitlist_id, WaitlistEntry.requester_id == actor)
    ).one_or_none()
    if entry is None:
        return _error("找不到本人的候補。", 404)
    if entry.status != WaitlistStatus.WAITING:
        return _error("候補已結案，無法退出。", 409)
    try:
        if set(_input()) - {"csrf_token"}:
            raise ValueError("退出候補無須提供其他欄位。")
    except ValueError as exc:
        return _error(str(exc), 400)

    scope = _exact_scope((), (waitlist_id,)) if entry.due else None
    with student_operation(scope) as ids:
        try:
            result = waitlist_service.withdraw_waitlist(waitlist_id, actor, now=g.now, session=db.session())
        except waitlist_service.WaitlistError as exc:
            # 補算可能已使本筆失效，仍須提交狀態及待寄通知。
            return _error("已到開始時間，候補已失效。" if entry.due else str(exc), 409)
        ids.extend(result.enqueued_notification_ids)
        status = result.entry.status
        if status == WaitlistStatus.EXPIRED:
            return _error("已到開始時間，候補已失效。", 409)
    return _success(waitlist_id, status, "已退出候補，紀錄已保留。", target="student.waitlist")
