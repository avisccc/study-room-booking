"""學生端入口與房間查詢。共用服務由 C 提供，服務未就緒時不回傳空房。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta

from flask import Blueprint, current_app, g, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from app.models import Booking, BookingStatus, StudyRoom, WaitlistEntry, WaitlistStatus
from app.services import auth_service, booking_lifecycle_service as lifecycle, notification_service, room_service
from app.services.availability_policy import AvailabilityPolicy, Violation
from app.services.time_slot import TimeSlot

student = Blueprint("student", __name__, url_prefix="/student")


@student.before_request
def require_student():
    # 與 Flask-WTF 使用的 Flask session cookie 分開，名稱待 C 登入路由定案。
    token = request.cookies.get(current_app.config.get("AUTH_COOKIE_NAME", "session_token"))
    identity = auth_service.require_student(token, session=db.session())
    if identity.role != "STUDENT" or not identity.student_db_id:
        raise auth_service.AuthError(403, "FORBIDDEN", "需要學生身分")
    g.student = identity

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


@student.errorhandler(auth_service.AuthError)
def auth_error(error):
    db.session.rollback()
    message = "請先登入學生帳號。" if error.status_code == 401 else "此功能僅供學生使用。"
    login_url = url_for("auth.login") if "auth.login" in current_app.view_functions else None
    return render_template("student/base.html", error=message, login_url=login_url), error.status_code


@student.errorhandler(NotImplementedError)
@student.errorhandler(SQLAlchemyError)
def unavailable(error):
    db.session.rollback()
    current_app.logger.error("學生服務暫時無法使用 (%s)", type(error).__name__)
    return render_template("student/base.html", error="服務暫時無法使用，請稍後再試。"), 503


@contextmanager
def student_operation(scope):
    """同一交易先補算，再執行用例。只有提交成功的通知才能交給寄送服務。"""
    session = db.session()
    ids = []
    try:
        if scope is not None:
            result = lifecycle.reconcile_bookings_in_scope(scope, now=g.now, session=session)
            # 舊版 ReconcileResult 尚無通知欄位，不能猜測或掃描其他事件的待寄紀錄。
            ids.extend(getattr(result, "enqueued_notification_ids", ()))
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


def _room_scope(room_ids, slot):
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
    if not bookings and not waiting:
        return None
    filters = dict(room_ids=room_ids, booking_ids=bookings)
    if hasattr(lifecycle.ReconcileScope, "waitlist_ids"):
        filters["waitlist_ids"] = waiting
    elif waiting:
        # 不可退回以整間房為範圍，否則會讓無關候補失效。
        raise NotImplementedError("ReconcileScope 尚未支援指定候補")
    return lifecycle.ReconcileScope(**filters)


def _query_values():
    next_hour = g.local_now + timedelta(hours=1)
    return {
        "date": request.args.get("date", next_hour.date().isoformat()),
        "start": request.args.get("start", str(next_hour.hour)),
        "end": request.args.get("end", str(next_hour.hour + 1)),
        "min_capacity": request.args.get("min_capacity", "").strip(),
        "equipment": tuple(dict.fromkeys(request.args.getlist("equipment"))),
    }


def _parse_search(values):
    try:
        day = date.fromisoformat(values["date"])
        if day.isoformat() != values["date"]:
            raise ValueError
    except ValueError:
        raise ValueError("請輸入有效的查詢日期。") from None
    if values["start"] not in map(str, range(24)) or values["end"] not in map(str, range(1, 28)):
        raise ValueError("請選擇整點的開始及結束時間。")
    start, end = int(values["start"]), int(values["end"])
    raw = values["min_capacity"]
    if raw and (not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or not 1 <= int(raw) <= 2147483647):
        raise ValueError("最低容量須為正整數。")
    try:
        finish = day + timedelta(days=end > 24)
        slot = TimeSlot.create(
            g.campus.make_taipei_datetime(day, start),
            g.campus.make_taipei_datetime(finish, end - 24 if end > 24 else end),
            campus_tz=g.campus.TZ,
        )
    except OverflowError:
        raise ValueError("查詢日期超出支援範圍。") from None
    filters = room_service.RoomSearchFilter(
        active_only=True, min_capacity=int(raw) if raw else None, equipment_tags=values["equipment"]
    )
    return slot, filters


def _hours(room, slot):
    """依日期顯示特定日覆寫或每週時段。可否預約一律由 A01 與房間服務判斷。"""
    lines = []
    for day in slot.hours_by_date():
        special = [s for s in room.open_schedules if s.specific_date == day]
        schedules = special or [
            s for s in room.open_schedules if s.specific_date is None and s.day_of_week == day.weekday()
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
                "name": room.name, "capacity": room.capacity, "tags": room.equipment_tags,
                "hours": _hours(room, slot), "available": check.available,
                "occupied": Violation.ROOM_CONFLICT in check.violations,
                "reasons": sorted(v.value for v in check.violations if v != Violation.ROOM_CONFLICT),
            })
    return render_template(
        "student/rooms.html", values=values, tags=tags, rows=rows,
        start=g.campus.to_taipei(slot.start), end=g.campus.to_taipei(slot.end),
    )
