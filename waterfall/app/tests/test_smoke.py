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
        tables = db.metadata.tables
        assert "students" in tables
        assert "user_sessions" in tables
        assert "booking_participants" in tables
        assert "waitlist_participants" in tables
        assert "notification_records" in tables

        # 對齊 SDS v1.1 / D4 的關鍵欄位檢查
        assert "current_points" not in tables["students"].c
        assert "participant_ids" not in tables["waitlist_entries"].c
        assert "status_changed_at" in tables["waitlist_entries"].c
        assert "adjustment_id" in tables["penalty_point_items"].c
        assert "ended_at" in tables["suspension_records"].c
        assert "end_reason" in tables["suspension_records"].c
        assert "account_id" in tables["librarian_audit_logs"].c
        assert "target_type" in tables["librarian_audit_logs"].c

    client = app.test_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"