from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    LibrarianAccount,
    NotificationRecord,
    NotificationStatus,
    PenaltyPointItem,
    PointAdjustmentLog,
    Student,
)


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "找不到 CSRF token 欄位"
    return match.group(1)


def _login_client(app, role: str, account: str, password: str):
    client = app.test_client()
    token = _extract_csrf(client.get("/login").get_data(as_text=True))
    resp = client.post(
        "/login",
        data={"csrf_token": token, "role": role, "account": account, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    return client, token


@pytest.fixture()
def route_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": True,
            "SECRET_KEY": "pr3-route-test-secret",
            "SESSION_COOKIE_SECURE": False,
        }
    )
    with app.app_context():
        db.create_all()
        s1 = Student(
            student_id="B11300001",
            email="b1@example.edu.tw",
            name="學生一",
            password_hash=generate_password_hash("stu-pw"),
        )
        s2 = Student(
            student_id="B11300002",
            email="b2@example.edu.tw",
            name="學生二",
            password_hash=generate_password_hash("stu-pw"),
        )
        lib = LibrarianAccount(username="librarian", password_hash=generate_password_hash("lib-pw"))
        db.session.add_all([s1, s2, lib])
        db.session.flush()

        n1 = NotificationRecord(
            recipient_id=s1.id,
            business_event_key="evt-s1",
            notification_type="BOOKING_CONFIRMED",
            status=NotificationStatus.PENDING,
            content="學生一專屬通知",
        )
        n2 = NotificationRecord(
            recipient_id=s2.id,
            business_event_key="evt-s2",
            notification_type="BOOKING_CONFIRMED",
            status=NotificationStatus.PENDING,
            content="學生二機密通知",
        )
        db.session.add_all([n1, n2])
        db.session.commit()
        yield app, s1, s2, n1, n2


def test_student_isolation_and_role_guards(route_ctx) -> None:
    app, s1, s2, n1, n2 = route_ctx
    anon = app.test_client()
    assert anon.get("/api/student/penalties").status_code == 401
    assert anon.get("/api/student/notifications").status_code == 401
    assert anon.get("/api/librarian/penalties").status_code == 401
    assert anon.get("/api/librarian/notifications").status_code == 401

    stu_client, stu_csrf = _login_client(app, "STUDENT", "B11300001", "stu-pw")
    notif_resp = stu_client.get("/api/student/notifications")
    assert notif_resp.status_code == 200
    contents = [item["content"] for item in notif_resp.get_json()["notifications"]]
    assert contents == ["學生一專屬通知"]

    pen_resp = stu_client.get("/api/student/penalties")
    assert pen_resp.status_code == 200
    assert pen_resp.get_json()["student_id"] == s1.student_id

    assert stu_client.get("/api/librarian/penalties").status_code == 403
    assert stu_client.get(f"/api/librarian/penalties/{s2.id}").status_code == 403
    assert stu_client.get("/api/librarian/notifications").status_code == 403
    assert (
        stu_client.post(
            "/api/librarian/notifications/retry",
            json={"notification_ids": [n1.id]},
            headers={"X-CSRFToken": stu_csrf},
        ).status_code
        == 403
    )


def test_csrf_over_deduction_and_single_student_sync_routes(route_ctx) -> None:
    app, s1, s2, _, _ = route_ctx
    old_time = datetime.now(timezone.utc) - timedelta(days=10)
    db.session.add_all(
        [
            PenaltyPointItem(student_id=s1.id, occurred_at=old_time),
            PenaltyPointItem(student_id=s2.id, occurred_at=old_time),
        ]
    )
    db.session.commit()

    lib_client, lib_csrf = _login_client(app, "LIBRARIAN", "librarian", "lib-pw")

    # 清單 API 不得觸發全校補算
    list_resp = lib_client.get("/api/librarian/penalties")
    assert list_resp.status_code == 200
    assert db.session.query(PenaltyPointItem).filter_by(is_offset=True).count() == 0
    assert db.session.query(NotificationRecord).filter_by(notification_type="AUTO_DECAY").count() == 0

    # 查詢單一學生僅補算該名學生
    detail_resp = lib_client.get(f"/api/librarian/penalties/{s1.id}")
    assert detail_resp.status_code == 200
    assert detail_resp.get_json()["current_points"] == 0
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s1.id, is_offset=True).count() == 1
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s2.id, is_offset=False).count() == 1

    # s2 現有 1 點：缺少 CSRF 回 400；帶 CSRF 但超額扣 5 點回 400 並保留原 1 點
    no_csrf = lib_client.post(f"/api/librarian/penalties/{s2.id}/adjust", json={"delta": 1, "reason": "測試"})
    assert no_csrf.status_code == 400

    # 直接以 s2 新增 2 點（未滿 7 天不會自動恢復）後測 -5 拒絕
    now_time = datetime.now(timezone.utc)
    db.session.add(PenaltyPointItem(student_id=s2.id, occurred_at=now_time))
    db.session.commit()

    over_resp = lib_client.post(
        f"/api/librarian/penalties/{s2.id}/adjust",
        json={"delta": -5, "reason": "超額扣點"},
        headers={"X-CSRFToken": lib_csrf},
    )
    assert over_resp.status_code == 400
    assert over_resp.get_json()["error"] == "EXCEEDS_CURRENT_POINTS"
    assert db.session.query(PointAdjustmentLog).count() == 0
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s2.id, is_offset=False).count() == 2


def test_notification_retry_route_and_csrf(route_ctx) -> None:
    app, _, _, n1, _ = route_ctx
    lib_client, lib_csrf = _login_client(app, "LIBRARIAN", "librarian", "lib-pw")

    assert (
        lib_client.post("/api/librarian/notifications/retry", json={"notification_ids": [n1.id]}).status_code
        == 400
    )

    fail_resp = lib_client.post(
        "/api/librarian/notifications/retry",
        json={"notification_ids": [n1.id], "simulate_fail": True},
        headers={"X-CSRFToken": lib_csrf},
    )
    assert fail_resp.status_code == 200
    assert fail_resp.get_json()["processed"][0]["status"] == "FAILED"

    ok_resp = lib_client.post(
        "/api/librarian/notifications/retry",
        json={"notification_ids": [n1.id], "simulate_fail": False},
        headers={"X-CSRFToken": lib_csrf},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.get_json()["processed"][0]["status"] == "SENT"

    skip_resp = lib_client.post(
        "/api/librarian/notifications/retry",
        json={"notification_ids": [n1.id], "simulate_fail": True},
        headers={"X-CSRFToken": lib_csrf},
    )
    assert skip_resp.status_code == 200
    assert skip_resp.get_json()["count"] == 0