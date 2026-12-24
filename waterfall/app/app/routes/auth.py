from __future__ import annotations

from typing import Any

from flask import (
    Blueprint,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from app.extensions import db
from app.services.auth_service import (
    AuthError,
    SessionIdentity,
    login_librarian,
    login_student,
    logout_current_session,
)

auth_bp = Blueprint("auth", __name__)


def _wants_json() -> bool:
    if request.is_json or request.path.startswith("/api/"):
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and (
        request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]
    )


def _identity_to_dict(identity: SessionIdentity) -> dict[str, Any]:
    return {
        "role": identity.role,
        "student_id": identity.student_id,
        "student_name": identity.student_name,
        "student_email": identity.student_email,
        "librarian_id": identity.librarian_id,
    }


def _post_login_target(identity: SessionIdentity) -> str:
    if identity.role == "LIBRARIAN":
        return url_for("rooms.manage_rooms_page")
    if "student.rooms" in current_app.view_functions:
        return url_for("student.rooms")
    return url_for("rooms.list_rooms_page")


@auth_bp.get("/login")
def login_page() -> Any:
    identity: SessionIdentity | None = getattr(g, "current_user", None)
    if identity is not None:
        return redirect(_post_login_target(identity))
    return render_template("auth/login.html", error=None, selected_role="STUDENT", account="")


@auth_bp.post("/login")
def login_submit() -> Any:
    data: dict[str, Any] = request.get_json(silent=True) if request.is_json else request.form.to_dict()
    role = str(data.get("role", "STUDENT")).strip().upper()
    account = str(data.get("account") or data.get("student_id") or data.get("username") or "").strip()
    password = str(data.get("password") or "")
    ttl_hours = int(current_app.config["SESSION_TTL_HOURS"])

    try:
        if role == "LIBRARIAN":
            identity, raw_token = login_librarian(
                account, password, ttl_hours=ttl_hours, session=db.session
            )
        elif role == "STUDENT":
            identity, raw_token = login_student(
                account, password, ttl_hours=ttl_hours, session=db.session
            )
        else:
            raise AuthError(400, "INVALID_ROLE", "身分選項不正確。")
        db.session.commit()
    except AuthError as err:
        db.session.rollback()
        if _wants_json():
            return jsonify({"error": err.code, "message": err.message}), err.status_code
        return (
            render_template(
                "auth/login.html",
                error=err.message,
                selected_role=role if role in {"STUDENT", "LIBRARIAN"} else "STUDENT",
                account=account,
            ),
            err.status_code,
        )

    cookie_name = current_app.config["AUTH_COOKIE_NAME"]
    max_age = ttl_hours * 3600
    if _wants_json():
        resp = jsonify({"user": _identity_to_dict(identity)})
    else:
        flash("登入成功。", "success")
        resp = redirect(_post_login_target(identity))

    resp.set_cookie(
        cookie_name,
        raw_token,
        max_age=max_age,
        httponly=current_app.config["SESSION_COOKIE_HTTPONLY"],
        samesite=current_app.config["SESSION_COOKIE_SAMESITE"],
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        path="/",
    )
    return resp


@auth_bp.post("/logout")
def logout_submit() -> Any:
    cookie_name = current_app.config["AUTH_COOKIE_NAME"]
    raw_token = request.cookies.get(cookie_name)
    logout_current_session(raw_token, session=db.session)
    db.session.commit()

    if _wants_json():
        resp = jsonify({"status": "logged_out"})
    else:
        flash("已安全登出。", "success")
        resp = redirect(url_for("auth.login_page"))

    resp.delete_cookie(
        cookie_name,
        httponly=current_app.config["SESSION_COOKIE_HTTPONLY"],
        samesite=current_app.config["SESSION_COOKIE_SAMESITE"],
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        path="/",
    )
    return resp


@auth_bp.get("/api/auth/me")
def api_me() -> Any:
    identity: SessionIdentity | None = getattr(g, "current_user", None)
    if identity is None:
        return jsonify({"error": "UNAUTHENTICATED", "message": "請先登入。"}), 401
    return jsonify({"user": _identity_to_dict(identity)}), 200