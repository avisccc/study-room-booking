from __future__ import annotations

from app import create_app
from app.extensions import db


def test_app_boots_and_creates_schema() -> None:
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "smoke-test-only-key",
        }
    )

    with app.app_context():
        db.create_all()
        assert "students" in db.metadata.tables
        assert "user_sessions" in db.metadata.tables
        assert "notification_records" in db.metadata.tables

    client = app.test_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"