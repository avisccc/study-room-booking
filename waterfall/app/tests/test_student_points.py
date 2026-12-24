"""A09：以實際登入、點數服務與 Mock Mail 驗證學生導覽及本人查詢。"""

import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import (
    LibrarianAccount, NotificationRecord, NotificationStatus, PenaltyPointItem,
    Student, SuspensionRecord, VirtualDevice,
)
from app.services import penalty_service
from app.services.notification_service import MockMailTransport
from app.time_utils import FixedClock


PAGE = "/student/penalties"
API = "/api/student/penalties"
DAY = timedelta(days=1)


@pytest.fixture
def login(app, now, monkeypatch):
    # 點數路由未傳入 now，服務另讀取 UTC。登入與 CSRF 維持原本的時鐘。
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr(penalty_service, "datetime", FixedDateTime)
    app.config.update(CLOCK=FixedClock(now), MOCK_MAIL_FORCE_FAIL=False)

    def sign_in(role="STUDENT"):
        with app.app_context():
            password_hash = generate_password_hash("test-pw")
            if role == "STUDENT":
                account = "no-a"
                db.session.get(Student, "a").password_hash = password_hash
            else:
                account = "librarian"
                db.session.add(LibrarianAccount(username=account, password_hash=password_hash))
            db.session.commit()
        client = app.test_client()
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
        response = client.post("/login", data={
            "csrf_token": token, "role": role, "account": account, "password": "test-pw",
        })
        assert response.status_code == 302
        if role == "STUDENT":
            assert response.location == "/student/rooms"
        return client, {"X-CSRFToken": token}

    return sign_in


def test_student_navigation_and_revoked_session(app, login):
    client, headers = login()
    with app.app_context():
        db.session.add(VirtualDevice(room_id="r1", name="測試門禁"))
        db.session.commit()
    rooms = client.get("/student/rooms")
    assert rooms.status_code == 200
    nav = rooms.text.split("<nav", 1)[1].split("</nav>", 1)[0]
    for label, path, content in [
        ("我的點數", PAGE, "目前沒有違規記點紀錄"),
        ("我的通知", "/student/notifications", "我的通知紀錄"),
        ("虛擬設備", "/devices", "測試門禁"),
    ]:
        assert f'href="{path}">{label}</a>' in nav
        page = client.get(path)
        assert page.status_code == 200 and content in page.text

    cookie = app.config["AUTH_COOKIE_NAME"]
    old_token = client.get_cookie(cookie).value
    assert client.post("/logout").status_code == 400
    assert client.post("/logout", headers=headers).status_code == 302
    client.set_cookie(cookie, old_token)
    assert client.get(PAGE).location == "/login"
    assert client.get(API).status_code == 401


def test_points_reject_anonymous_and_librarian(app, login):
    anonymous = app.test_client()
    assert anonymous.get(PAGE).location == "/login"
    assert anonymous.get(API).status_code == 401
    librarian, _ = login("LIBRARIAN")
    assert librarian.get(PAGE).location == "/rooms"
    assert librarian.get(API).status_code == 403


@pytest.mark.parametrize("first, fail_mail", [(PAGE, False), (API, True)])
def test_fifo_recovery_is_private_and_dispatched_once(app, login, now, monkeypatch, first, fail_mail):
    client, _ = login()
    app.config["MOCK_MAIL_FORCE_FAIL"] = fail_mail
    with app.app_context():
        db.session.get(Student, "a").last_auto_decay_at = now - 14 * DAY
        for age in (18, 17, 16):
            db.session.add(PenaltyPointItem(id=str(age), student_id="a", occurred_at=now - age * DAY))
        db.session.add(PenaltyPointItem(id="private", student_id="b", occurred_at=now - 8 * DAY))
        db.session.add(SuspensionRecord(
            student_id="b", start_at=now - 7 * DAY, end_at=now, reason="他人停權紀錄",
        ))
        db.session.commit()

    attempts = []
    send = MockMailTransport.send

    def track_send(self, record):
        attempts.append(record.business_event_key)
        return send(self, record)

    monkeypatch.setattr(MockMailTransport, "send", track_send)
    forged = {"student_db_id": "b", "student_id": "no-b"}
    response = client.get(first, query_string=forged)
    assert response.status_code == 200
    if first == PAGE:
        assert "1 點" in response.text and "他人停權紀錄" not in response.text
    else:
        assert response.json["student_db_id"] == "a" and response.json["current_points"] == 1
    assert sorted(attempts) == ["penalty-auto-decay:17", "penalty-auto-decay:18"]
    html = client.get(PAGE, query_string=forged).text
    assert "1 點" in html and "可正常預約" in html and "他人停權紀錄" not in html
    overview = client.get(API, query_string=forged).json
    assert overview["student_db_id"] == "a" and overview["current_points"] == 1
    assert overview["next_auto_decay_at"] == (now + 7 * DAY).isoformat()
    assert overview["suspensions"] == []
    assert {item["id"]: item["offset_type"] for item in overview["point_items"]} == {
        "18": "AUTO_DECAY", "17": "AUTO_DECAY", "16": None,
    }
    assert len(attempts) == 2
    with app.app_context():
        # SQLite 將 UTC 時刻讀回為 naive。
        assert db.session.get(PenaltyPointItem, "18").offset_at == (now - 7 * DAY).replace(tzinfo=None)
        assert db.session.get(PenaltyPointItem, "17").offset_at == now.replace(tzinfo=None)
        assert not db.session.get(PenaltyPointItem, "private").is_offset
        assert db.session.scalar(select(SuspensionRecord)).is_active
        notices = db.session.scalars(select(NotificationRecord)).all()
        status = NotificationStatus.FAILED if fail_mail else NotificationStatus.SENT
        assert len(notices) == 2
        assert all(n.recipient_id == "a" and n.status == status and n.last_attempt_at for n in notices)


def test_new_point_after_recovery_starts_its_own_cycle(app, login, now):
    client, _ = login()
    with app.app_context():
        db.session.add(PenaltyPointItem(student_id="a", occurred_at=now - 8 * DAY))
        db.session.commit()
    cleared = client.get(API).json
    assert cleared["current_points"] == 0
    assert cleared["last_auto_decay_at"] is None and cleared["next_auto_decay_at"] is None
    with app.app_context():
        penalty_service.adjust_student_points_by_librarian("a", 1, "新記點", now=now, session=db.session)
        db.session.commit()
    fresh = client.get(API).json
    assert fresh["current_points"] == 1
    assert fresh["next_auto_decay_at"] == (now + 7 * DAY).isoformat()


# 每筆調整為（距查詢幾天前，增減點數）。到期案例在查詢當下恢復一點後仍有三點。
@pytest.mark.parametrize("case, adjustments, points, remaining_days", [
    ("auto", [(7, 2), (1, 1)], 2, 6),
    ("manual", [(3, 2), (1, 1), (0, -1)], 2, 0),
    ("expiry", [(7, 4)], 3, 0),
    ("extended", [(3, 2), (2, 1), (1, 1)], 4, 6),
    ("longer", [(3, 2), (2, 1), (1, 1)], 4, 8),
])
def test_points_match_booking_eligibility(app, login, now, case, adjustments, points, remaining_days):
    client, headers = login()
    with app.app_context():
        for days_ago, delta in adjustments:
            if case == "longer" and days_ago == 1:
                # PEN-03：既有期限晚於此次加點後七天。
                db.session.scalar(select(SuspensionRecord)).end_at = now + 8 * DAY
            penalty_service.adjust_student_points_by_librarian(
                "a", delta, "測試調點", now=now - days_ago * DAY, session=db.session,
            )
        db.session.commit()

    suspended = remaining_days > 0
    html = client.get(PAGE).text
    assert f"{points} 點" in html
    overview = client.get(API).json
    assert overview["current_points"] == points and overview["is_suspended"] is suspended
    suspension, = overview["suspensions"]
    if suspended:
        deadline = "2027-01-01" if case == "longer" else "2026-12-30"
        assert f"停權中（至 {deadline} 06:00）" in html
        assert overview["active_suspension_end_at"] == (now + remaining_days * DAY).isoformat()
    else:
        assert "可正常預約" in html and "停權中（至" not in html
        assert overview["active_suspension_end_at"] is None
        reason = "NATURAL_EXPIRY" if case == "expiry" else "MANUAL_POINT_REDUCTION"
        assert suspension["end_reason"] == reason
        if case == "manual":
            newest, *older = overview["point_items"]
            assert not newest["is_offset"]
            assert sum(item["offset_type"] == "MANUAL_DEDUCT" for item in older) == 1

    result = client.post("/student/api/bookings", headers=headers, json={
        "room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12,
    })
    assert result.status_code == (409 if suspended else 201)
    if suspended:
        assert "預約者目前無法成立預約" in result.json["error"]
    assert client.get(API).json == overview
    if case == "expiry":
        with app.app_context():
            expiry, = db.session.scalars(select(NotificationRecord).where(
                NotificationRecord.business_event_key == f"suspension-expired:{suspension['id']}"
            ))
            assert expiry.status == NotificationStatus.SENT
