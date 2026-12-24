"""A10：使用實際登入、館員路由、生命週期、虛擬設備和 Mock Mail。"""

import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import (
    Booking, BookingParticipant, BookingStatus, LibrarianAccount, NotificationRecord,
    NotificationStatus, PenaltyPointItem, Student, SuspensionRecord, VirtualDevice, WaitlistEntry, WaitlistStatus,
)
from app.services import booking_lifecycle_service, booking_service, device_service
from app.services.notification_service import MockMailTransport
from app.time_utils import FixedClock


FORM = "/student/bookings/mine/devices/activate"
API = "/student/api/bookings/mine/devices/activate"
LIB = "/api/librarian/bookings/mine"
STATE = "/api/devices?room_id=r1"


@pytest.fixture
def login(app, slot, monkeypatch):
    period = slot(10, 12)
    app.config.update(CLOCK=FixedClock(period.start), MOCK_MAIL_FORCE_FAIL=False)

    # 館員路由未傳 now，僅讓生命週期服務取用與學生操作相同的測試時間。
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz):
            return app.config["CLOCK"].now().astimezone(tz)

    monkeypatch.setattr(booking_lifecycle_service, "datetime", FixedDateTime)
    with app.app_context():
        password_hash = generate_password_hash("test-pw")
        for student in db.session.scalars(select(Student)):
            student.password_hash = password_hash
        db.session.add_all([
            LibrarianAccount(username="lib", password_hash=password_hash),
            Booking(
                id="mine", room_id="r1", requester_id="a", start_time=period.start,
                end_time=period.end, participants=[BookingParticipant(student_id="b")],
            ),
            VirtualDevice(id="door", room_id="r1", name="門禁"),
            VirtualDevice(id="light", room_id="r1", name="照明"),
            VirtualDevice(id="other", room_id="r2", name="另一間設備"),
        ])
        db.session.commit()

    def sign_in(actor="a"):
        client = app.test_client()
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
        if actor:
            response = client.post("/login", data={
                "csrf_token": token, "password": "test-pw",
                "role": "LIBRARIAN" if actor == "lib" else "STUDENT",
                "account": "lib" if actor == "lib" else f"no-{actor}",
            })
            assert response.status_code == 302
        return client, {"X-CSRFToken": token}

    return sign_in


def check_in(login):
    librarian, headers = login("lib")
    result = librarian.post(LIB + "/check-in", headers=headers)
    assert result.status_code == 200 and result.json["booking"]["status"] == "CHECKED_IN"
    return librarian, headers


@pytest.mark.parametrize("early", [False, True])
def test_check_in_activate_repeat_and_finish(app, slot, login, early):
    period = slot(10, 12)
    owner, headers = login()
    assert FORM not in owner.get("/student/records").text
    if early:
        app.config["CLOCK"] = FixedClock(period.start + timedelta(minutes=10))
    librarian, lib_headers = check_in(login)
    records = owner.get("/student/records")
    assert f'action="{FORM}"' in records.text
    assert owner.get("/student/api/records").json["records"][0]["can_activate_devices"]
    token = re.search(r'name="csrf_token" value="([^"]+)"', records.text.split(FORM)[1])[1]
    result = owner.post(FORM, data={"csrf_token": token})
    assert result.status_code == 303 and result.location == "/devices?room_id=r1"
    html = owner.get(result.location).text
    assert "已啟用本室設備" in html and html.count("開啟中") == 2 and "另一間設備" not in html
    opened = owner.get(STATE).json["devices"]
    assert {d["id"] for d in opened} == {"light", "door"}
    for device in opened:
        assert device["is_activated"] and device["last_control_action"] == "ACTIVATE"
        assert device["trigger_reason"] == "REQUESTER_ACTIVATION"
        assert device["updated_at"] == app.config["CLOCK"].now().replace(tzinfo=None).isoformat()

    app.config["CLOCK"] = FixedClock(period.end - timedelta(seconds=1))
    repeat = owner.post(API, headers=headers, json={})
    assert repeat.status_code == 200 and repeat.json["changed"] is False
    assert len(repeat.json["devices"]) == 2 and repeat.json["devices_url"] == result.location
    assert owner.get(STATE).json["devices"] == opened
    if early:
        assert librarian.post(LIB + "/complete-early", headers=lib_headers).status_code == 200
    else:
        app.config["CLOCK"] = FixedClock(period.end)

    assert owner.post(API, headers=headers, json={}).status_code == 409
    closed = owner.get(STATE).json["devices"]
    assert len(closed) == 2
    for device in closed:
        assert not device["is_activated"] and device["last_control_action"] == "DEACTIVATE"
        assert ("提前結束" if early else "已達結束時間") in device["trigger_reason"]
        assert device["updated_at"] == app.config["CLOCK"].now().replace(tzinfo=None).isoformat()
    app.config["CLOCK"] = FixedClock(period.end + timedelta(minutes=1))
    assert owner.post(FORM, headers=headers).status_code == 409
    assert FORM not in owner.get("/student/records").text
    assert owner.get(STATE).json["devices"] == closed
    with app.app_context():
        assert db.session.get(Booking, "mine").status == BookingStatus.COMPLETED
        assert db.session.get(VirtualDevice, "other").last_control_action == "INIT"
        assert db.session.scalar(select(NotificationRecord)) is None


def test_api_returns_all_devices_for_existing_booking_during_suspension(app, login):
    check_in(login)
    client, headers = login()
    now = app.config["CLOCK"].now()
    with app.app_context():
        db.session.add(SuspensionRecord(
            student_id="a", start_at=now, end_at=now + timedelta(days=7), reason="停權測試",
        ))
        door = db.session.get(VirtualDevice, "door")
        door.is_activated = True
        door.trigger_reason = "ALREADY_ON"
        db.session.commit()
    response = client.post(API, headers=headers, json={})
    assert response.status_code == 200 and response.json["changed"]
    assert response.json["room_id"] == "r1"
    assert {d["id"]: d["is_activated"] for d in response.json["devices"]} == {"door": True, "light": True}
    states = client.get("/api/devices").json["devices"]
    assert {d["id"]: d["trigger_reason"] for d in states} == {
        "door": "ALREADY_ON", "light": "REQUESTER_ACTIVATION", "other": None,
    }


@pytest.mark.parametrize("path", [FORM, API])
@pytest.mark.parametrize("token", [None, "invalid"])
def test_activation_csrf_rejected_before_reconciliation(app, login, slot, path, token):
    owner, _ = login()
    app.config["CLOCK"] = FixedClock(slot(10, 12).start + timedelta(minutes=11))
    if path == FORM:
        response = owner.post(path, data={"csrf_token": token} if token else {})
    else:
        response = owner.post(path, headers={"X-CSRFToken": token} if token else {}, json={})
    assert response.status_code == 400
    message = response.json["error"] if path == API else response.text
    assert "表單驗證失敗" in message
    with app.app_context():
        assert db.session.get(Booking, "mine").status == BookingStatus.BOOKED
        assert db.session.scalar(select(PenaltyPointItem)) is None
        assert db.session.scalar(select(NotificationRecord)) is None


def test_identity_and_untrusted_fields(app, login, slot):
    check_in(login)
    owner, headers = login()
    assert owner.get(FORM).status_code == owner.get(API).status_code == 405
    for key, value in [("room_id", "r2"), ("actor_id", "b"), ("status", "CHECKED_IN")]:
        assert owner.post(API, headers=headers, json={key: value}).status_code == 400
    for actor, code in [(None, 401), ("lib", 403), ("b", 404), ("c", 404)]:
        client, auth = login(actor)
        if actor == "b":
            assert FORM not in client.get("/student/records").text
        assert client.post(API, headers=auth, json={}).status_code == code
    assert all(not d["is_activated"] for d in owner.get("/api/devices").json["devices"])

    # 未授權者不能藉過期 ID 觸發他人結案。
    app.config["CLOCK"] = FixedClock(slot(10, 12).end)
    guest, guest_headers = login("b")
    assert guest.post(API, headers=guest_headers, json={}).status_code == 404
    with app.app_context():
        assert db.session.get(Booking, "mine").status == BookingStatus.CHECKED_IN


@pytest.mark.parametrize("case", ["before", "unconfirmed", "not_checked_in", "cancelled", "no_devices"])
def test_invalid_activation_never_changes_devices(app, login, slot, case):
    client, headers = login()
    period = slot(10, 12)
    if case in ("before", "no_devices"):
        check_in(login)
    with app.app_context():
        booking = db.session.get(Booking, "mine")
        if case == "before":
            app.config["CLOCK"] = FixedClock(period.start - timedelta(seconds=1))
        elif case == "unconfirmed":
            booking.status = BookingStatus.PENDING_CONFIRMATION
            app.config["CLOCK"] = FixedClock(period.start - timedelta(seconds=1))
        elif case == "not_checked_in":
            app.config["CLOCK"] = FixedClock(period.start + timedelta(minutes=10))
        elif case == "cancelled":
            booking.status = BookingStatus.CANCELLED
        else:
            booking.room_id = "r3"
        db.session.commit()
    result = client.post(API, headers=headers, json={})
    assert result.status_code == 409
    if case == "no_devices":
        assert "沒有可啟用" in result.json["error"]
    else:
        assert FORM not in client.get("/student/records").text
    assert all(not d["is_activated"] for d in client.get("/api/devices").json["devices"])
    with app.app_context():
        assert db.session.scalar(select(PenaltyPointItem)) is None


@pytest.mark.parametrize("path", [FORM, API])
def test_no_show_rollback_then_retry_commits_only_target_once(app, login, slot, monkeypatch, path):
    owner, headers = login()
    period = slot(10, 12)
    app.config["CLOCK"] = FixedClock(period.start + timedelta(minutes=10, seconds=1))
    with app.app_context():
        db.session.get(VirtualDevice, "door").is_activated = True
        db.session.add_all([
            Booking(id="other", requester_id="a", room_id="r2", start_time=period.start, end_time=period.end),
            WaitlistEntry(id="waiting", requester_id="a", room_id="r1",
                          start_time=period.start, end_time=period.end),
        ])
        db.session.commit()

    def activate():
        if path == FORM:
            return owner.post(path, data={"csrf_token": headers["X-CSRFToken"]})
        return owner.post(path, headers=headers, json={})

    sent = []
    send = MockMailTransport.send

    def track_send(self, record):
        sent.append(record.id)
        return send(self, record)

    monkeypatch.setattr(MockMailTransport, "send", track_send)
    reconcile = booking_lifecycle_service.reconcile_bookings_in_scope
    rolled_back = []

    def fail_after_enqueue(*args, **kwargs):
        result = reconcile(*args, **kwargs)
        assert result.marked_no_show_ids == ["mine"]
        assert len(result.enqueued_notification_ids) == 1
        rolled_back.extend(result.enqueued_notification_ids)
        raise SQLAlchemyError("模擬補算已建立通知後失敗")

    with monkeypatch.context() as patch:
        patch.setattr(booking_lifecycle_service, "reconcile_bookings_in_scope", fail_after_enqueue)
        assert activate().status_code == 503
    assert len(rolled_back) == 1 and sent == []
    with app.app_context():
        assert db.session.get(Booking, "mine").status == BookingStatus.BOOKED
        assert db.session.get(VirtualDevice, "door").is_activated
        assert db.session.scalar(select(PenaltyPointItem)) is None
        assert db.session.scalar(select(NotificationRecord)) is None

    for _ in range(2):
        assert activate().status_code == 409
    with app.app_context():
        assert db.session.get(Booking, "mine").status == BookingStatus.NO_SHOW
        assert db.session.get(Booking, "other").status == BookingStatus.BOOKED
        assert db.session.get(WaitlistEntry, "waiting").status == WaitlistStatus.WAITING
        door = db.session.get(VirtualDevice, "door")
        assert not door.is_activated and "未報到" in door.trigger_reason
        point, = db.session.scalars(select(PenaltyPointItem))
        assert point.student_id == "a" and point.source_booking_id == "mine"
        notice, = db.session.scalars(select(NotificationRecord))
        assert notice.notification_type == "NO_SHOW_PENALTY" and notice.recipient_id == "a"
        assert notice.status == NotificationStatus.SENT and notice.last_attempt_at
        assert sent == [notice.id] and notice.id not in rolled_back


@pytest.mark.parametrize("failure", ["exception", "partial"])
def test_gateway_failure_rolls_back(app, login, monkeypatch, failure):
    owner, headers = login()
    check_in(login)

    def broken_gateway(room_id, *, on, reason, now, session):
        door = session.get(VirtualDevice, "door")
        door.is_activated = True
        session.flush()
        if failure == "exception":
            raise RuntimeError("模擬中斷")
        return [door]

    monkeypatch.setattr(device_service, "set_room_device_power", broken_gateway)
    result = owner.post(API, headers=headers, json={})
    assert result.status_code == 503 and "error" in result.json
    assert all(not d["is_activated"] for d in owner.get(STATE).json["devices"])


def test_service_rechecks_owner_and_refreshes_locked_booking(app, login):
    check_in(login)
    with app.app_context():
        session = db.session()
        now = app.config["CLOCK"].now()
        cached = session.get(Booking, "mine")
        with pytest.raises(booking_service.BookingError):
            booking_service.activate_devices("mine", "b", now=now, session=session)
        session.execute(update(Booking).where(Booking.id == "mine").values(
            status=BookingStatus.COMPLETED
        ).execution_options(synchronize_session=False))
        assert cached.status == BookingStatus.CHECKED_IN
        with pytest.raises(booking_service.BookingError):
            booking_service.activate_devices("mine", "a", now=now, session=session)
        assert cached.status == BookingStatus.COMPLETED
        assert not session.get(VirtualDevice, "door").is_activated
