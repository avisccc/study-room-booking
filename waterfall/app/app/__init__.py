from __future__ import annotations

from typing import Any

from dotenv import load_dotenv
from flask import Flask, g, jsonify, render_template, request
from flask_wtf.csrf import CSRFError
import os
from app.config import validate_runtime_config
from app.extensions import csrf, db, migrate
from app.services.auth_service import get_current_session


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    load_dotenv()

    app = Flask(__name__)
    app.config.from_object("app.config.Config")
    if "SECRET_KEY" in os.environ:
        app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]

    if test_config:
        app.config.update(test_config)

    validate_runtime_config(app.config)
    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    # 確保 Alembic / Flask-Migrate 能偵測所有模型
    with app.app_context():
        from app import models  # noqa: F401

    from app.routes.auth import auth_bp
    from app.routes.rooms import rooms_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(rooms_bp)

    @app.before_request
    def load_current_user() -> None:
        g.current_user = None
        if request.endpoint == "health":
            return
        raw_token = request.cookies.get(app.config["AUTH_COOKIE_NAME"])
        if raw_token:
            g.current_user = get_current_session(raw_token, session=db.session)

    @app.context_processor
    def inject_current_user() -> dict[str, Any]:
        return {"current_user": getattr(g, "current_user", None)}

    @app.errorhandler(CSRFError)
    def handle_csrf_error(_err: CSRFError) -> tuple[Any, int]:
        msg = "CSRF 驗證失敗，請重新整理頁面後再試。"
        if request.path.startswith("/api/") or request.is_json:
            return jsonify({"error": "CSRF_INVALID", "message": msg}), 400
        return render_template("auth/login.html", error=msg, selected_role="STUDENT", account=""), 400

    @app.get("/health")
    def health() -> tuple[Any, int]:
        return jsonify({"status": "ok", "service": "waterfall-study-room-booking"}), 200

    from app.routes.student import student
    app.register_blueprint(student)

    return app