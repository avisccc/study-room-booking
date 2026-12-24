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
from app.models import NotificationRecord, NotificationStatus
from app.services.auth_service import AuthError, SessionIdentity, require_librarian, require_student
from app.services.notification_service import (
    MockMailTransport,
    list_notifications,
    retry_failed_notifications,
)

notifications_bp = Blueprint("notifications", __name__)


def _raw_token() -> str | None:
    return request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])


def _parse_status_filter(raw: str | None) -> NotificationStatus | None:
    cleaned = (raw or "").strip().upper()
    if not cleaned or cleaned == "ALL":
        return None
    try:
        return NotificationStatus(cleaned)
    except ValueError:
        return None


def _notification_to_dict(rec: NotificationRecord, *, include_recipient: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": rec.id,
        "business_event_key": rec.business_event_key,
        "notification_type": rec.notification_type,
        "status": rec.status.value,
        "content": rec.content,
        "failure_reason": rec.failure_reason,
        "created_at": rec.created_at.isoformat(),
        "last_attempt_at": rec.last_attempt_at.isoformat() if rec.last_attempt_at else None,
    }
    if include_recipient:
        data["recipient_id"] = rec.recipient_id
        data["recipient_student_id"] = rec.recipient.student_id if rec.recipient else None
        data["recipient_name"] = rec.recipient.name if rec.recipient else None
    return data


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


# ==================== 學生端：個人通知紀錄 ====================


@notifications_bp.get("/student/notifications")
def my_notifications_page() -> Any:
    guard = _guard_student_page()
    if not isinstance(guard, SessionIdentity):
        return guard
    assert guard.student_db_id is not None

    records = list_notifications(recipient_id=guard.student_db_id, session=db.session)
    return render_template("notifications/student.html", notifications=records)


@notifications_bp.get("/api/student/notifications")
def api_my_notifications() -> Any:
    try:
        identity = require_student(_raw_token(), session=db.session)
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code
    assert identity.student_db_id is not None

    records = list_notifications(recipient_id=identity.student_db_id, session=db.session)
    return jsonify({"notifications": [_notification_to_dict(r, include_recipient=False) for r in records]}), 200


# ==================== 館員端：通知中心與 Mock Mail 重試（FR-43, FR-49） ====================


@notifications_bp.get("/librarian/notifications")
def manage_notifications_page() -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    status_filter = _parse_status_filter(request.args.get("status"))
    records = list_notifications(status=status_filter, session=db.session)
    return render_template(
        "notifications/manage.html",
        notifications=records,
        selected_status=status_filter.value if status_filter else "ALL",
    )


@notifications_bp.post("/librarian/notifications/retry")
def retry_notifications_form() -> Any:
    guard = _guard_librarian_page()
    if not isinstance(guard, SessionIdentity):
        return guard

    notification_ids = request.form.getlist("notification_ids")
    if request.form.get("retry_all_pending_failed") == "1":
        pending = list_notifications(status=NotificationStatus.PENDING, session=db.session)
        failed = list_notifications(status=NotificationStatus.FAILED, session=db.session)
        notification_ids = [r.id for r in pending + failed]

    simulate_fail = request.form.get("simulate_fail") == "1"
    transport = MockMailTransport(force_fail=True) if simulate_fail else MockMailTransport()

    processed = retry_failed_notifications(
        notification_ids,
        librarian_account_id=guard.librarian_id,
        transport=transport,
        session=db.session,
    )
    db.session.commit()

    sent_cnt = sum(1 for r in processed if r.status == NotificationStatus.SENT)
    failed_cnt = sum(1 for r in processed if r.status == NotificationStatus.FAILED)
    flash(f"已處理 {len(processed)} 筆通知（成功 {sent_cnt}、失敗 {failed_cnt}）。", "success")
    return redirect(url_for("notifications.manage_notifications_page"))


@notifications_bp.get("/api/librarian/notifications")
def api_librarian_notifications() -> Any:
    try:
        require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    status_filter = _parse_status_filter(request.args.get("status"))
    records = list_notifications(status=status_filter, session=db.session)
    return jsonify({"notifications": [_notification_to_dict(r, include_recipient=True) for r in records]}), 200


@notifications_bp.post("/api/librarian/notifications/retry")
def api_librarian_retry_notifications() -> Any:
    try:
        identity = require_librarian(_raw_token(), session=db.session)
    except AuthError as err:
        return jsonify({"error": err.code, "message": err.message}), err.status_code

    payload = request.get_json(silent=True) or {}
    raw_ids = payload.get("notification_ids")
    if not isinstance(raw_ids, list):
        return jsonify({"error": "INVALID_IDS", "message": "notification_ids 必須為陣列。"}), 400

    simulate_fail = bool(payload.get("simulate_fail", False))
    transport = MockMailTransport(force_fail=True) if simulate_fail else MockMailTransport()
    processed = retry_failed_notifications(
        [str(i) for i in raw_ids],
        librarian_account_id=identity.librarian_id,
        transport=transport,
        session=db.session,
    )
    db.session.commit()
    return (
        jsonify(
            {
                "processed": [_notification_to_dict(r, include_recipient=True) for r in processed],
                "count": len(processed),
            }
        ),
        200,
    )