from __future__ import annotations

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

from app.extensions import db
from app.services.auth_service import AuthError, SessionIdentity, require_librarian, require_student
from app.services.notification_service import dispatch_notifications
from app.services.penalty_service import (
    PenaltyError,
    StudentPenaltyOverview,
    adjust_student_points_by_librarian,
    get_student_penalty_overview,
    list_all_students_penalty_overviews,
)

penalties_bp = Blueprint("penalties", __name__)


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


def _overview_to_dict(ov: StudentPenaltyOverview) -> dict[str, Any]:
    return {
        "student_db_id": ov.student_db_id,
        "student_id": ov.student_id,
        "student_name": ov.student_name,
        "current_points": ov.current_points,
        "is_suspended": ov.is_suspended,
        "active_suspension_end_at": (
            ov.active_suspension_end_at.isoformat() if ov.active_suspension_end_at else None
        ),
        "last_auto_decay_at": ov.last_auto_decay_at.isoformat() if ov.last_auto_decay_at else None,
        "next_auto_decay_at": ov.next_auto_decay_at.isoformat() if ov.next_auto_decay_at else None,
        "point_items": [
            {
                "id": item.id,
                "source_booking_id": item.source_booking_id,
                "adjustment_id": item.adjustment_id,
                "occurred_at": item.occurred_at.isoformat(),
                "is_offset": item.is_offset,
                "offset_at": item.offset_at.isoformat() if item.offset_at else None,
                "offset_type": item.offset_type.value if item.offset_type else None,
            }
            for item in ov.point_items
        ],
        "suspensions": [
            {
                "id": s.id,
                "start_at": s.start_at.isoformat(),
                "end_at": s.end_at.isoformat(),
                "reason": s.reason,
                "is_active": s.is_active,
                "ended_at": s.ended_at.isoformat() if s.ended_at else None,
                "end_reason": s.end_reason.value if s.end_reason else None,
            }
            for s in ov.suspensions
        ],
        "adjustment_logs": [
            {
                "id": log.id,
                "before_points": log.before_points,
                "after_points": log.after_points,
                "delta": log.delta,
                "reason": log.reason,
                "created_at": log.created_at.isoformat(),
            }
            for log in ov.adjustment_logs
        ],
    }


def _guard_student_page() -> SessionIdentity | Any:
    try:
        return require_student(_raw_token(), session=db.session)
    except AuthError as err:
        if err.status_code == 401:
            return redirect(url_for("auth.login_page"))
        flash(err.message, "error")
        return redirect(url_for("rooms.list_rooms_page"))


def _guard_librarian_page() -> SessionIdentity | Any:
    try:
        return require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        if err.status_code == 401:
            return redirect(url_for("auth.login_page"))
        flash(err.message, "error")
        return redirect(url_for("rooms.list_rooms_page"))


# ==================== 學生端：我的點數與停權（FR-35） ====================


@penalties_bp.get("/student/penalties")
def my_penalties_page() -> Any:
    guard = _guard_student_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    assert guard.student_db_id is not None

    overview = get_student_penalty_overview(guard.student_db_id, session=db.session)
    db.session.commit()
    _safe_dispatch_after_commit(overview.enqueued_notification_ids)
    return render_template("penalties/student.html", overview=overview, is_librarian_view=False)


@penalties_bp.get("/api/student/penalties")
def api_my_penalties() -> Any:
    try:
        identity = require_student(_raw_token(), session=db.session)
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    assert identity.student_db_id is not None

    overview = get_student_penalty_overview(identity.student_db_id, session=db.session)
    db.session.commit()
    _safe_dispatch_after_commit(overview.enqueued_notification_ids)
    return jsonify(_overview_to_dict(overview)), 200


# ==================== 館員端：違規點數管理（FR-36, FR-48, FR-49） ====================


@penalties_bp.get("/librarian/penalties")
def manage_penalties_page() -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    overviews = list_all_students_penalty_overviews(session=db.session)
    return render_template("penalties/manage.html", overviews=overviews)


@penalties_bp.get("/librarian/penalties/<student_db_id>")
def librarian_student_penalty_detail_page(student_db_id: str) -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    try:
        overview = get_student_penalty_overview(student_db_id, session=db.session)
        db.session.commit()
    except PenaltyError as err:
        db.session.rollback()
        flash(err.message, "error")
        return redirect(url_for("penalties.manage_penalties_page"))

    _safe_dispatch_after_commit(overview.enqueued_notification_ids)
    return render_template("penalties/student.html", overview=overview, is_librarian_view=True)


@penalties_bp.post("/librarian/penalties/<student_db_id>/adjust")
def adjust_penalty_form(student_db_id: str) -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    try:
        delta = int(request.form.get("delta", ""))
        reason = request.form.get("reason", "")
        result = adjust_student_points_by_librarian(
            student_db_id,
            delta,
            reason,
            librarian_account_id=guard.librarian_id,
            session=db.session,
        )
        db.session.commit()
        _safe_dispatch_after_commit(result.enqueued_notification_ids)
        flash(
            f"已調整點數：{result.adjustment_log.before_points} → {result.current_points} 點。",
            "success",
        )
    except ValueError:
        db.session.rollback()
        flash("調整點數必須為非 0 整數。", "error")
    except PenaltyError as err:
        db.session.rollback()
        flash(err.message, "error")
    return redirect(url_for("penalties.manage_penalties_page"))


@penalties_bp.get("/api/librarian/penalties")
def api_librarian_penalties() -> Any:
    try:
        require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    overviews = list_all_students_penalty_overviews(session=db.session)
    return jsonify({"students": [_overview_to_dict(ov) for ov in overviews]}), 200


@penalties_bp.get("/api/librarian/penalties/<student_db_id>")
def api_librarian_student_penalty_detail(student_db_id: str) -> Any:
    try:
        require_librarian(_raw_token(), session=db.session)
        overview = get_student_penalty_overview(student_db_id, session=db.session)
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except PenaltyError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    _safe_dispatch_after_commit(overview.enqueued_notification_ids)
    return jsonify(_overview_to_dict(overview)), 200


@penalties_bp.post("/api/librarian/penalties/<student_db_id>/adjust")
def api_librarian_adjust_penalty(student_db_id: str) -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
        payload = request.get_json(silent=True) or {}
        result = adjust_student_points_by_librarian(
            student_db_id,
            payload.get("delta"),
            str(payload.get("reason", "")),
            librarian_account_id=identity.librarian_id,
            session=db.session,
        )
        db.session.commit()
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    except PenaltyError as err:
        db.session.rollback()
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    _safe_dispatch_after_commit(result.enqueued_notification_ids)
    return (
        jsonify(
            {
                "adjustment": {
                    "id": result.adjustment_log.id,
                    "before_points": result.adjustment_log.before_points,
                    "after_points": result.adjustment_log.after_points,
                    "delta": result.adjustment_log.delta,
                    "reason": result.adjustment_log.reason,
                },
                "current_points": result.current_points,
                "suspension_updated": result.suspension_updated,
                "active_suspension_end_at": (
                    result.active_suspension_end_at.isoformat()
                    if result.active_suspension_end_at
                    else None
                ),
            }
        ),
        200,
    )