from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import Any

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import select

from app.extensions import db
from app.models import Booking, BookingStatus, WaitlistEntry, WaitlistStatus
from app.services.auth_service import AuthError, SessionIdentity, require_librarian
from app.services.booking_lifecycle_service import (
    ReconcileScope,
    reconcile_bookings_in_scope,
)
from app.services.notification_service import dispatch_notifications
from app.services.room_service import (
    RoomError,
    RoomFilter,
    RoomView,
    ScheduleRuleInput,
    create_study_room,
    deactivate_study_room,
    list_study_rooms,
    update_room_open_schedules,
    update_study_room,
)
from app.time_utils import CampusTime, SystemClock

rooms_bp = Blueprint("rooms", __name__)

_DAY_LABELS = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")


def _raw_token() -> str | None:
    return request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])


def _room_view_to_dict(view: RoomView) -> dict[str, Any]:
    return {
        "id": view.id,
        "name": view.name,
        "capacity": view.capacity,
        "equipment_tags": list(view.equipment_tags),
        "is_active": view.is_active,
        "available": view.available,
        "schedules": [
            {
                "day_of_week": s.day_of_week,
                "specific_date": s.specific_date.isoformat() if s.specific_date else None,
                "open_hour": s.open_hour,
                "close_hour": s.close_hour,
            }
            for s in view.schedules
        ],
    }


def _parse_tags_text(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    if not raw:
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _parse_room_filter() -> RoomFilter:
    min_cap_raw = request.args.get("min_capacity", "").strip()
    min_capacity: int | None = None
    if min_cap_raw:
        try:
            min_capacity = int(min_cap_raw)
        except ValueError as exc:
            raise RoomError(400, "INVALID_CAPACITY", "容納人數條件必須為整數。") from exc
        if min_capacity <= 0:
            raise RoomError(400, "INVALID_CAPACITY", "容納人數條件必須為正整數。")

    equipment_raw = request.args.getlist("equipment")
    tags: list[str] = []
    for item in equipment_raw:
        tags.extend(_parse_tags_text(item))

    date_raw = request.args.get("date", "").strip()
    start_hour_raw = request.args.get("start_hour", "").strip()
    end_hour_raw = request.args.get("end_hour", "").strip()

    start_time: datetime | None = None
    end_time: datetime | None = None
    if date_raw or start_hour_raw or end_hour_raw:
        if not (date_raw and start_hour_raw and end_hour_raw):
            raise RoomError(400, "INVALID_TIME_RANGE", "查詢時段須同時填寫日期、開始與結束整點。")
        try:
            target_date = date.fromisoformat(date_raw)
            start_hour = int(start_hour_raw)
            end_hour = int(end_hour_raw)
            start_time = CampusTime.make_taipei_datetime(target_date, start_hour, 0)
            end_time = CampusTime.make_taipei_datetime(target_date, end_hour, 0)
        except ValueError as exc:
            raise RoomError(400, "INVALID_TIME_RANGE", f"查詢日期或時段格式不正確：{exc}") from exc

    only_available = request.args.get("only_available", "").lower() in {"1", "true", "on", "yes"}
    return RoomFilter(
        include_inactive=False,
        min_capacity=min_capacity,
        equipment_tags=tuple(tags),
        start_time=start_time,
        end_time=end_time,
        only_available=only_available,
    )


def _require_librarian_for_page() -> SessionIdentity | Any:
    try:
        return require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        if err.status_code == 401:
            return redirect(url_for("auth.login_page"))
        return render_template("rooms/list.html", rooms=[], error=err.message, day_labels=_DAY_LABELS), 403


@rooms_bp.get("/")
def index() -> Any:
    return redirect(url_for("rooms.list_rooms_page"))


# ==================== 公開房間查詢（不含個資） ====================

def _current_now() -> datetime:
    clock = current_app.config.get("CLOCK") or SystemClock()
    return CampusTime.ensure_utc(clock.now())


def _reconcile_rooms_for_filter(rf: RoomFilter) -> None:
    if rf.start_time is None or rf.end_time is None or rf.start_time >= rf.end_time:
        return

    current_now = _current_now()
    # 先忽略 only_available，避免已被逾時預約占住的房間被濾掉而未補算
    candidate_rooms = list_study_rooms(
        replace(
            rf,
            include_inactive=False,
            start_time=None,
            end_time=None,
            only_available=False,
        ),
        session=db.session,
    )
    room_ids = tuple(r.id for r in candidate_rooms if r.is_active)
    if not room_ids:
        return

    def overlapping(model: Any, statuses: tuple[Any, ...]) -> tuple[str, ...]:
        return tuple(
            db.session.scalars(
                select(model.id)
                .where(
                    model.room_id.in_(room_ids),
                    model.status.in_(statuses),
                    model.start_time < rf.end_time,
                    model.end_time > rf.start_time,
                    model.start_time <= current_now,
                )
                .order_by(model.id)
            ).all()
        )

    booking_ids = overlapping(Booking, (BookingStatus.BOOKED, BookingStatus.CHECKED_IN))
    waitlist_ids = overlapping(WaitlistEntry, (WaitlistStatus.WAITING,))
    if not booking_ids and not waitlist_ids:
        return

    try:
        result = reconcile_bookings_in_scope(
            ReconcileScope(
                room_ids=room_ids,
                booking_ids=booking_ids,
                waitlist_ids=waitlist_ids,
            ),
            now=current_now,
            include_reminders=False,
            session=db.session,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    if result.enqueued_notification_ids:
        try:
            dispatch_notifications(
                tuple(dict.fromkeys(result.enqueued_notification_ids)),
                session=db.session,
            )
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error("通知寄送中斷，保留原通知紀錄 (%s)", type(exc).__name__)

@rooms_bp.get("/rooms")
def list_rooms_page() -> Any:
    error: str | None = None
    rooms: list[RoomView] = []
    try:
        rf = _parse_room_filter()
        _reconcile_rooms_for_filter(rf)
        rooms = list_study_rooms(rf, session=db.session)
    except RoomError as err:
        error = err.message
    return render_template("rooms/list.html", rooms=rooms, error=error, day_labels=_DAY_LABELS)


@rooms_bp.get("/api/rooms")
def api_list_rooms() -> Any:
    try:
        rf = _parse_room_filter()
        _reconcile_rooms_for_filter(rf)
        rooms = list_study_rooms(rf, session=db.session)
    except RoomError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    return jsonify({"rooms": [_room_view_to_dict(r) for r in rooms]}), 200


# ==================== 館員房間管理（HTML 頁面） ====================


@rooms_bp.get("/librarian/rooms")
def manage_rooms_page() -> Any:
    guard = _require_librarian_for_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    rooms = list_study_rooms(RoomFilter(include_inactive=True), session=db.session)
    return render_template("rooms/manage.html", rooms=rooms, day_labels=_DAY_LABELS)


@rooms_bp.post("/librarian/rooms")
def create_room_form() -> Any:
    guard = _require_librarian_for_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    try:
        name = request.form.get("name", "")
        capacity = int(request.form.get("capacity", "0"))
        tags = _parse_tags_text(request.form.get("equipment_tags", ""))
        room = create_study_room(
            name, capacity, tags, librarian_account_id=guard.librarian_id, session=db.session
        )
        db.session.commit()
        flash(f"已新增討論室 {room.name}。", "success")
    except ValueError:
        db.session.rollback()
        flash("容納人數必須為正整數。", "error")
    except RoomError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(url_for("rooms.manage_rooms_page"))


@rooms_bp.post("/librarian/rooms/<room_id>/update")
def update_room_form(room_id: str) -> Any:
    guard = _require_librarian_for_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    try:
        name = request.form.get("name")
        capacity_raw = request.form.get("capacity", "").strip()
        capacity = int(capacity_raw) if capacity_raw else None
        tags = _parse_tags_text(request.form.get("equipment_tags", ""))
        update_study_room(
            room_id,
            name=name,
            capacity=capacity,
            equipment_tags=tags,
            librarian_account_id=guard.librarian_id,
            session=db.session,
        )
        db.session.commit()
        flash("討論室設定已更新。", "success")
    except ValueError:
        db.session.rollback()
        flash("容納人數必須為正整數。", "error")
    except RoomError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(url_for("rooms.manage_rooms_page"))


@rooms_bp.post("/librarian/rooms/<room_id>/deactivate")
def deactivate_room_form(room_id: str) -> Any:
    guard = _require_librarian_for_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    try:
        room = deactivate_study_room(room_id, librarian_account_id=guard.librarian_id, session=db.session)
        db.session.commit()
        flash(f"已停用討論室 {room.name}。", "success")
    except RoomError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(url_for("rooms.manage_rooms_page"))


@rooms_bp.post("/librarian/rooms/<room_id>/schedules")
def update_schedule_form(room_id: str) -> Any:
    guard = _require_librarian_for_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    try:
        open_hour = int(request.form.get("open_hour", ""))
        close_hour = int(request.form.get("close_hour", ""))
        specific_date_raw = request.form.get("specific_date", "").strip()
        if specific_date_raw:
            rules = [
                ScheduleRuleInput(
                    specific_date=date.fromisoformat(specific_date_raw),
                    open_hour=open_hour,
                    close_hour=close_hour,
                )
            ]
            replace_all_weekly = False
        else:
            rules = [
                ScheduleRuleInput(day_of_week=dow, open_hour=open_hour, close_hour=close_hour)
                for dow in range(7)
            ]
            replace_all_weekly = True

        update_room_open_schedules(
            room_id,
            rules,
            replace_all_weekly=replace_all_weekly,
            librarian_account_id=guard.librarian_id,
            session=db.session,
        )
        db.session.commit()
        flash("開放時間已更新。", "success")
    except ValueError:
        db.session.rollback()
        flash("日期或整點時間格式不正確。", "error")
    except RoomError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(url_for("rooms.manage_rooms_page"))


# ==================== 館員房間管理（JSON API） ====================


@rooms_bp.get("/api/librarian/rooms")
def api_librarian_list_rooms() -> Any:
    try:
        require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    rooms = list_study_rooms(RoomFilter(include_inactive=True), session=db.session)
    return jsonify({"rooms": [_room_view_to_dict(r) for r in rooms]}), 200


@rooms_bp.post("/api/librarian/rooms")
def api_librarian_create_room() -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        payload = request.get_json(silent=True) or {}
        room = create_study_room(
            str(payload.get("name", "")),
            payload.get("capacity"),
            _parse_tags_text(payload.get("equipment_tags")),
            librarian_account_id=identity.librarian_id,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except RoomError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    return (
        jsonify(
            {
                "room": {
                    "id": room.id,
                    "name": room.name,
                    "capacity": room.capacity,
                    "equipment_tags": list(room.equipment_tags or []),
                    "is_active": room.is_active,
                }
            }
        ),
        201,
    )


@rooms_bp.patch("/api/librarian/rooms/<room_id>")
def api_librarian_update_room(room_id: str) -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        payload = request.get_json(silent=True) or {}
        room = update_study_room(
            room_id,
            name=payload.get("name") if "name" in payload else None,
            capacity=payload.get("capacity") if "capacity" in payload else None,
            equipment_tags=_parse_tags_text(payload.get("equipment_tags"))
            if "equipment_tags" in payload
            else None,
            librarian_account_id=identity.librarian_id,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except RoomError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    return (
        jsonify(
            {
                "room": {
                    "id": room.id,
                    "name": room.name,
                    "capacity": room.capacity,
                    "equipment_tags": list(room.equipment_tags or []),
                    "is_active": room.is_active,
                }
            }
        ),
        200,
    )


@rooms_bp.post("/api/librarian/rooms/<room_id>/deactivate")
def api_librarian_deactivate_room(room_id: str) -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        room = deactivate_study_room(
            room_id, librarian_account_id=identity.librarian_id, session=db.session
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except RoomError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    return jsonify({"room": {"id": room.id, "is_active": room.is_active}}), 200


def _parse_required_int(item: dict[str, Any], field: str) -> int:
    if field not in item or item[field] is None:
        raise RoomError(400, "INVALID_SCHEDULES", f"缺少必填整數欄位：{field}。")
    value = item[field]
    if isinstance(value, bool) or not isinstance(value, int):
        raise RoomError(400, "INVALID_SCHEDULES", f"{field} 必須為整數。")
    return value


def _parse_optional_int(item: dict[str, Any], field: str) -> int | None:
    value = item.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise RoomError(400, "INVALID_SCHEDULES", f"{field} 必須為整數。")
    return value


@rooms_bp.put("/api/librarian/rooms/<room_id>/schedules")
def api_librarian_update_schedules(room_id: str) -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise RoomError(400, "INVALID_JSON", "請求主體必須為 JSON 物件。")
        raw_rules = payload.get("schedules")
        if not isinstance(raw_rules, list):
            raise RoomError(400, "INVALID_SCHEDULES", "schedules 必須為陣列。")
        rules: list[ScheduleRuleInput] = []
        for item in raw_rules:
            if not isinstance(item, dict):
                raise RoomError(400, "INVALID_SCHEDULES", "每筆開放時間規則格式不正確。")
            raw_date = item.get("specific_date")
            try:
                spec_date = date.fromisoformat(raw_date) if raw_date else None
            except (TypeError, ValueError) as exc:
                raise RoomError(400, "INVALID_DATE", "specific_date 格式須為 YYYY-MM-DD。") from exc
            rules.append(
                ScheduleRuleInput(
                    day_of_week=_parse_optional_int(item, "day_of_week"),
                    specific_date=spec_date,
                    open_hour=_parse_required_int(item, "open_hour"),
                    close_hour=_parse_required_int(item, "close_hour"),
                )
            )
        raw_clear = payload.get("clear_specific_dates")
        if raw_clear is None:
            clear_dates: list[date] = []
        elif not isinstance(raw_clear, list):
            raise RoomError(400, "INVALID_DATE", "clear_specific_dates 必須為陣列。")
        else:
            try:
                clear_dates = [date.fromisoformat(d) for d in raw_clear]
            except (TypeError, ValueError) as exc:
                raise RoomError(400, "INVALID_DATE", "clear_specific_dates 格式須為 YYYY-MM-DD。") from exc

        updated = update_room_open_schedules(
            room_id,
            rules,
            replace_all_weekly=bool(payload.get("replace_all_weekly", False)),
            clear_specific_dates=clear_dates,
            librarian_account_id=identity.librarian_id,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except RoomError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    return jsonify(
        {
            "schedules": [
                {
                    "day_of_week": s.day_of_week,
                    "specific_date": s.specific_date.isoformat() if s.specific_date else None,
                    "open_hour": s.open_hour,
                    "close_hour": s.close_hour,
                }
                for s in updated
            ]
        }
    ), 200