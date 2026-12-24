from __future__ import annotations

from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify

from app.extensions import csrf, db, migrate


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    load_dotenv()

    app = Flask(__name__)
    app.config.from_object("app.config.Config")

    if test_config:
        app.config.update(test_config)

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)

    # 確保 Alembic / Flask-Migrate 能偵測所有模型
    with app.app_context():
        from app import models  # noqa: F401

    from app.routes.student import student
    app.register_blueprint(student)

    @app.get("/health")
    def health() -> tuple[Any, int]:
        return jsonify({"status": "ok", "service": "waterfall-study-room-booking"}), 200

    return app