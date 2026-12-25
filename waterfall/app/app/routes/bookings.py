from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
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
from app.models import Booking, StudyRoom
from app.services.auth_service import AuthError, SessionIdentity, require_librarian
from app.services.booking_lifecycle_service import (
    BookingLifecycleError,
    ReconcileScope,
    check_in_booking,
    complete_booking_early,
    query_bookings_for_librarian_with_notifications,
    reconcile_bookings_in_scope,
)
from app.services.notification_service import dispatch_notifications
from app.time_utils import CampusTime

bookings_bp = Blueprint("bookings", __name__)
_TAIPEI_TZ = timezone(timedelta(hours=8))


def _raw_token() -> str | None:
    return request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])


def _safe_dispatch_after_commit(notification_ids: list[str]) -> None:
    if not notification_ids:
        return
    try:
        dispatch_notifications(notification_ids, session=db.session)
        db.session.commit()
    except Exception:
        db.session.rollback()


def _guard_librarian_page() -> SessionIdentity | Any:
    try:
        return require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        if err.status_code == 401:
            return redirect(url_for("auth.login_page"))
        flash(err.message, "error")
        return redirect(url_for("rooms.list_rooms_page"))


def _parse_date(raw: str | None, *, default_today: bool = False) -> date | None:
    text = (raw or "").strip()
    if not text:
        return datetime.now(_TAIPEI_TZ).date() if default_today else None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise BookingLifecycleError(400, "INVALID_DATE", "日期格式須為 YYYY-MM-DD。") from exc


def _parse_opt_int(raw: str | None, label: str) -> int | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError as exc:
        raise BookingLifecycleError(400, "INVALID_INTEGER", f"{label}須為整數。") from exc


def _booking_to_dict(b: Booking) -> dict[str, Any]:
    participants = sorted(
        b.participants,
        key=lambda p: (
            p.student.student_id if p.student is not None else "",
            p.student.name if p.student is not None else "",
        ),
    )
    return {
        "id": b.id,
        "room_id": b.room_id,
        "room_name": b.room.name if b.room is not None else None,
        "requester_id": b.requester_id,
        "requester_student_id": b.requester.student_id if b.requester is not None else None,
        "requester_name": b.requester.name if b.requester is not None else None,
        "participant_count": len(b.participants),
        "participants": [
            {
                "student_id": p.student.student_id if p.student is not None else None,
                "name": p.student.name if p.student is not None else None,
            }
            for p in participants
        ],
        "start_time": CampusTime.ensure_utc(
            b.start_time if b.start_time.tzinfo else b.start_time.replace(tzinfo=timezone.utc)
        ).isoformat(),
        "end_time": CampusTime.ensure_utc(
            b.end_time if b.end_time.tzinfo else b.end_time.replace(tzinfo=timezone.utc)
        ).isoformat(),
        "status": b.status.value,
        "checked_in_at": b.checked_in_at.isoformat() if b.checked_in_at else None,
        "status_reason": b.status_reason,
    }


def _reconcile_to_dict(res) -> dict[str, Any]:
    return {
        "expired_pending_ids": res.expired_pending_ids,
        "marked_no_show_ids": res.marked_no_show_ids,
        "completed_ids": res.completed_ids,
        "expired_waitlist_ids": res.expired_waitlist_ids,
        "enqueued_notification_count": len(res.enqueued_notification_ids),
    }


# ==================== 館員端頁面 ====================


@bookings_bp.get("/librarian/bookings")
def manage_bookings_page() -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    rooms = list(db.session.scalars(select(StudyRoom).order_by(StudyRoom.name.asc())).all())
    raw_date = request.args.get("date")
    raw_room = (request.args.get("room_id") or "").strip() or None
    raw_start = request.args.get("start_hour")
    raw_end = request.args.get("end_hour")

    # 首次開頁（未帶任何條件）預設查今日（台北時間），避免無界掃描 (FR-48)
    try:
        target_date = _parse_date(raw_date, default_today=(raw_room is None))
        start_hour = _parse_opt_int(raw_start, "開始小時")
        end_hour = _parse_opt_int(raw_end, "結束小時")
        result = query_bookings_for_librarian_with_notifications(
            target_date=target_date,
            room_id=raw_room,
            start_hour=start_hour,
            end_hour=end_hour,
            session=db.session,
        )
        db.session.commit()
        _safe_dispatch_after_commit(result.reconcile_result.enqueued_notification_ids)
        bookings = result.bookings
        reconcile_summary = result.reconcile_result
    except BookingLifecycleError as err:
        db.session.rollback()
        flash(err.message, "error")
        target_date = datetime.now(_TAIPEI_TZ).date()
        start_hour = None
        end_hour = None
        bookings = []
        reconcile_summary = None

    return render_template(
        "bookings/manage.html",
        bookings=bookings,
        rooms=rooms,
        selected_date=target_date.isoformat() if target_date else "",
        selected_room_id=raw_room or "",
        selected_start_hour="" if start_hour is None else str(start_hour),
        selected_end_hour="" if end_hour is None else str(end_hour),
        reconcile_summary=reconcile_summary,
    )


@bookings_bp.post("/librarian/bookings/<booking_id>/check-in")
def check_in_form(booking_id: str) -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    redirect_target = url_for(
        "bookings.manage_bookings_page",
        date=request.form.get("date") or "",
        room_id=request.form.get("room_id") or "",
    )
    try:
        rec = reconcile_bookings_in_scope(
            ReconcileScope(booking_ids=(booking_id,)), session=db.session
        )
        if booking_id in rec.marked_no_show_ids:
            db.session.commit()
            _safe_dispatch_after_commit(rec.enqueued_notification_ids)
            flash("已超過開始後 10 分鐘報到期限，系統已標記為未到場並記 1 點。", "error")
            return redirect(redirect_target)
        if booking_id in rec.expired_pending_ids or booking_id in rec.completed_ids:
            db.session.commit()
            _safe_dispatch_after_commit(rec.enqueued_notification_ids)
            flash("此預約已逾時結案，無法辦理報到。", "error")
            return redirect(redirect_target)

        check_in_booking(
            booking_id,
            librarian_account_id=guard.librarian_id,
            session=db.session,
        )
        db.session.commit()
        _safe_dispatch_after_commit(rec.enqueued_notification_ids)
        flash("報到成功。", "success")
    except BookingLifecycleError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(redirect_target)


@bookings_bp.post("/librarian/bookings/<booking_id>/complete-early")
def complete_early_form(booking_id: str) -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    redirect_target = url_for(
        "bookings.manage_bookings_page",
        date=request.form.get("date") or "",
        room_id=request.form.get("room_id") or "",
    )
    try:
        rec = reconcile_bookings_in_scope(
            ReconcileScope(booking_ids=(booking_id,)), session=db.session
        )
        if booking_id in rec.completed_ids:
            db.session.commit()
            _safe_dispatch_after_commit(rec.enqueued_notification_ids)
            flash("已達原定結束時間，系統已標記為正常完成並關閉設備。", "success")
            return redirect(redirect_target)

        complete_booking_early(
            booking_id,
            librarian_account_id=guard.librarian_id,
            session=db.session,
        )
        db.session.commit()
        _safe_dispatch_after_commit(rec.enqueued_notification_ids)
        flash("已提前結束預約並關閉虛擬設備。", "success")
    except BookingLifecycleError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(redirect_target)


# ==================== 館員端 API ====================


@bookings_bp.get("/api/librarian/bookings")
def api_librarian_bookings() -> Any:
    try:
        require_librarian(_raw_token(), session=db.session)
        raw_room = (request.args.get("room_id") or "").strip() or None
        target_date = _parse_date(request.args.get("date"), default_today=(raw_room is None))
        start_hour = _parse_opt_int(request.args.get("start_hour"), "start_hour")
        end_hour = _parse_opt_int(request.args.get("end_hour"), "end_hour")
        result = query_bookings_for_librarian_with_notifications(
            target_date=target_date,
            room_id=raw_room,
            start_hour=start_hour,
            end_hour=end_hour,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except BookingLifecycleError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    _safe_dispatch_after_commit(result.reconcile_result.enqueued_notification_ids)
    return (
        jsonify(
            {
                "bookings": [_booking_to_dict(b) for b in result.bookings],
                "reconcile": _reconcile_to_dict(result.reconcile_result),
            }
        ),
        200,
    )


@bookings_bp.post("/api/librarian/bookings/<booking_id>/check-in")
def api_check_in_booking(booking_id: str) -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        rec = reconcile_bookings_in_scope(
            ReconcileScope(booking_ids=(booking_id,)), session=db.session
        )
        if booking_id in rec.marked_no_show_ids:
            db.session.commit()
            _safe_dispatch_after_commit(rec.enqueued_notification_ids)
            return (
                jsonify(
                    {
                        "error": "CHECK_IN_EXPIRED",
                        "message": "已超過開始後 10 分鐘報到期限，系統已標記為未到場並記 1 點。",
                        "booking_status": "NO_SHOW",
                    }
                ),
                409,
            )
        if booking_id in rec.expired_pending_ids or booking_id in rec.completed_ids:
            db.session.commit()
            _safe_dispatch_after_commit(rec.enqueued_notification_ids)
            return (
                jsonify({"error": "INVALID_BOOKING_STATUS", "message": "此預約已結案，無法報到。"}),
                409,
            )

        booking = check_in_booking(
            booking_id,
            librarian_account_id=identity.librarian_id,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except BookingLifecycleError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    _safe_dispatch_after_commit(rec.enqueued_notification_ids)
    return jsonify({"booking": _booking_to_dict(booking)}), 200


@bookings_bp.post("/api/librarian/bookings/<booking_id>/complete-early")
def api_complete_booking_early(booking_id: str) -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        rec = reconcile_bookings_in_scope(
            ReconcileScope(booking_ids=(booking_id,)), session=db.session
        )
        if booking_id in rec.completed_ids:
            db.session.commit()
            _safe_dispatch_after_commit(rec.enqueued_notification_ids)
            return (
                jsonify(
                    {
                        "error": "ALREADY_COMPLETED",
                        "message": "已達原定結束時間，系統已標記為正常完成。",
                        "booking_status": "COMPLETED",
                    }
                ),
                409,
            )

        booking = complete_booking_early(
            booking_id,
            librarian_account_id=identity.librarian_id,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except BookingLifecycleError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    _safe_dispatch_after_commit(rec.enqueued_notification_ids)
    return jsonify({"booking": _booking_to_dict(booking)}), 200


@bookings_bp.post("/api/librarian/bookings/reconcile")
def api_reconcile_bookings() -> Any:
    try:
        require_librarian(_raw_token(), session=db.session)
        payload = request.get_json(silent=True) or {}
        room_ids_raw = payload.get("room_ids")
        booking_ids_raw = payload.get("booking_ids")
        student_db_id = (payload.get("student_db_id") or "").strip() or None
        raw_start = (payload.get("start_from") or "").strip()
        raw_end = (payload.get("start_to") or "").strip()

        start_from = datetime.fromisoformat(raw_start) if raw_start else None
        start_to = datetime.fromisoformat(raw_end) if raw_end else None

        room_ids = tuple(str(x) for x in room_ids_raw) if isinstance(room_ids_raw, list) else None
        booking_ids = (
            tuple(str(x) for x in booking_ids_raw) if isinstance(booking_ids_raw, list) else None
        )
        if room_ids is None and booking_ids is None and student_db_id is None and start_from is None:
            raise BookingLifecycleError(
                400,
                "SCOPE_REQUIRED",
                "請至少指定 room_ids、booking_ids、student_db_id 或 start_from 其中一項範圍。",
            )

        res = reconcile_bookings_in_scope(
            ReconcileScope(
                room_ids=room_ids,
                student_db_id=student_db_id,
                booking_ids=booking_ids,
                start_from=start_from,
                start_to=start_to,
            ),
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except ValueError:
        db.session.rollback()
        return jsonify({"error": "INVALID_DATETIME", "message": "時間格式須為含時區 ISO 8601。"}), 400
    except BookingLifecycleError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    _safe_dispatch_after_commit(res.enqueued_notification_ids)
    return jsonify(_reconcile_to_dict(res)), 200