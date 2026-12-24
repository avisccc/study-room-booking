from __future__ import annotations
from flask import g, has_app_context
import re
from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    Booking,
    BookingStatus,
    LibrarianAccount,
    PenaltyPointItem,
    Student,
    StudyRoom,
    VirtualDevice,
)


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _login(app, role: str, account: str, password: str):
    if has_app_context():
        g.pop("csrf_token", None)
    client = app.test_client()
    token = _extract_csrf(client.get("/login").get_data(as_text=True))
    resp = client.post(
        "/login",
        data={"csrf_token": token, "role": role, "account": account, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 302, resp.get_data(as_text=True)
    return client, token


@pytest.fixture()
def route_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": True,
            "SECRET_KEY": "bookings-route-test-secret",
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
        lib = LibrarianAccount(username="librarian", password_hash=generate_password_hash("lib-pw"))
        room = StudyRoom(name="R101", capacity=4, equipment_tags=[], is_active=True)
        db.session.add_all([s1, lib, room])
        db.session.flush()
        dev = VirtualDevice(
            room_id=room.id,
            name="門禁與電源",
            is_activated=True,
            last_control_action="ACTIVATE",
            trigger_reason="學生啟用",
        )
        db.session.add(dev)
        db.session.commit()
        yield app, s1, room, dev


def test_bookings_api_auth_csrf_and_reconcile_scope_required(route_ctx) -> None:
    app, _, _, _ = route_ctx
    anon = app.test_client()
    assert anon.get("/api/librarian/bookings").status_code == 401

    stu, stu_csrf = _login(app, "STUDENT", "B11300001", "stu-pw")
    assert stu.get("/api/librarian/bookings").status_code == 403
    assert (
        stu.post(
            "/api/librarian/bookings/reconcile",
            json={"room_ids": ["r1"]},
            headers={"X-CSRFToken": stu_csrf},
        ).status_code
        == 403
    )

    lib, lib_csrf = _login(app, "LIBRARIAN", "librarian", "lib-pw")
    assert lib.post("/api/librarian/bookings/reconcile", json={"room_ids": ["r1"]}).status_code == 400
    no_scope = lib.post(
        "/api/librarian/bookings/reconcile",
        json={},
        headers={"X-CSRFToken": lib_csrf},
    )
    assert no_scope.status_code == 400
    assert no_scope.get_json()["error"] == "SCOPE_REQUIRED"


def test_check_in_overdue_persists_no_show_and_early_complete(route_ctx) -> None:
    app, s1, room, dev = route_ctx
    now = datetime.now(timezone.utc)

    overdue = Booking(
        room_id=room.id,
        requester_id=s1.id,
        start_time=now - timedelta(minutes=20),
        end_time=now + timedelta(minutes=40),
        status=BookingStatus.BOOKED,
    )
    active = Booking(
        room_id=room.id,
        requester_id=s1.id,
        start_time=now - timedelta(minutes=2),
        end_time=now + timedelta(minutes=58),
        status=BookingStatus.BOOKED,
    )
    db.session.add_all([overdue, active])
    db.session.commit()

    lib, lib_csrf = _login(app, "LIBRARIAN", "librarian", "lib-pw")

    # 逾時報到 -> 應持久化 NO_SHOW 並記點，回傳 409（不被 rollback）
    r_late = lib.post(
        f"/api/librarian/bookings/{overdue.id}/check-in",
        headers={"X-CSRFToken": lib_csrf},
    )
    assert r_late.status_code == 409
    assert r_late.get_json()["booking_status"] == "NO_SHOW"
    assert db.session.get(Booking, overdue.id).status == BookingStatus.NO_SHOW
    assert db.session.query(PenaltyPointItem).filter_by(source_booking_id=overdue.id).count() == 1

    # 正常報到後提前結束 -> 關閉虛擬設備
    r_ok = lib.post(
        f"/api/librarian/bookings/{active.id}/check-in",
        headers={"X-CSRFToken": lib_csrf},
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json()["booking"]["status"] == "CHECKED_IN"

    r_done = lib.post(
        f"/api/librarian/bookings/{active.id}/complete-early",
        headers={"X-CSRFToken": lib_csrf},
    )
    assert r_done.status_code == 200
    assert r_done.get_json()["booking"]["status"] == "COMPLETED"
    assert db.session.get(VirtualDevice, dev.id).is_activated is False