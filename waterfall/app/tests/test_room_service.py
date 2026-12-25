from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    Booking,
    BookingParticipant,
    BookingStatus,
    LibrarianAccount,
    LibrarianActionType,
    LibrarianAuditLog,
    Student,
    VirtualDevice,
)
from app.services.room_service import (
    RoomError,
    RoomFilter,
    ScheduleRuleInput,
    create_study_room,
    deactivate_study_room,
    is_within_room_open_schedule,
    list_study_rooms,
    update_room_open_schedules,
    update_study_room,
)
from app.time_utils import CampusTime


@pytest.fixture()
def app_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "test-secret",
        }
    )
    with app.app_context():
        db.create_all()
        s1 = Student(student_id="B1", email="b1@example.edu.tw", name="S1", password_hash=generate_password_hash("pw"))
        s2 = Student(student_id="B2", email="b2@example.edu.tw", name="S2", password_hash=generate_password_hash("pw"))
        s3 = Student(student_id="B3", email="b3@example.edu.tw", name="S3", password_hash=generate_password_hash("pw"))
        lib = LibrarianAccount(username="librarian", password_hash=generate_password_hash("pw"))
        db.session.add_all([s1, s2, s3, lib])
        db.session.commit()
        yield s1, s2, s3, lib


def test_create_room_creates_device_and_audit(app_ctx) -> None:
    _, _, _, lib = app_ctx
    now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
    room = create_study_room("R101", 4, ["whiteboard", "Monitor"], librarian_account_id=lib.id, now=now, session=db.session)
    db.session.commit()

    assert db.session.query(VirtualDevice).filter_by(room_id=room.id).count() == 1
    log = db.session.query(LibrarianAuditLog).filter_by(target_id=room.id).one()
    assert log.action_type == LibrarianActionType.ROOM_CREATE
    assert log.account_id == lib.id
    assert log.target_type == "StudyRoom"

    with pytest.raises(RoomError) as e_dup:
        create_study_room("R101", 4, session=db.session)
    assert e_dup.value.status_code == 409

    with pytest.raises(RoomError) as e_cap:
        create_study_room("R102", 0, session=db.session)
    assert e_cap.value.status_code == 400


def test_schedule_specific_override_and_cross_midnight(app_ctx) -> None:
    _, _, _, lib = app_ctx
    now = datetime(2026, 12, 24, 0, 0, tzinfo=timezone.utc)
    room = create_study_room("R201", 6, ["projector"], librarian_account_id=lib.id, now=now, session=db.session)
    rules = [ScheduleRuleInput(day_of_week=d, open_hour=0, close_hour=24) for d in range(7)]
    rules.append(ScheduleRuleInput(specific_date=date(2026, 12, 25), open_hour=10, close_hour=14))
    update_room_open_schedules(room.id, rules, replace_all_weekly=True, librarian_account_id=lib.id, now=now, session=db.session)
    db.session.commit()

    # 跨午夜（12/24 22:00 - 12/25 00:00 僅屬 12/24，可通過）
    assert is_within_room_open_schedule(
        room.id,
        CampusTime.make_taipei_datetime(date(2026, 12, 24), 22),
        CampusTime.make_taipei_datetime(date(2026, 12, 24), 24),
        session=db.session,
    )
    # 12/25 特定日期覆寫為 10–14
    assert not is_within_room_open_schedule(
        room.id,
        CampusTime.make_taipei_datetime(date(2026, 12, 25), 8),
        CampusTime.make_taipei_datetime(date(2026, 12, 25), 10),
        session=db.session,
    )
    assert is_within_room_open_schedule(
        room.id,
        CampusTime.make_taipei_datetime(date(2026, 12, 25), 10),
        CampusTime.make_taipei_datetime(date(2026, 12, 25), 14),
        session=db.session,
    )


def test_protect_active_bookings_on_shrink_schedule_and_deactivate(app_ctx) -> None:
    s1, s2, s3, lib = app_ctx
    now = CampusTime.make_taipei_datetime(date(2026, 12, 24), 9)
    room = create_study_room("R301", 4, ["whiteboard"], librarian_account_id=lib.id, now=now, session=db.session)
    update_room_open_schedules(
        room.id,
        [ScheduleRuleInput(day_of_week=d, open_hour=8, close_hour=22) for d in range(7)],
        replace_all_weekly=True,
        librarian_account_id=lib.id,
        now=now,
        session=db.session,
    )
    booking = Booking(
        room_id=room.id,
        requester_id=s1.id,
        start_time=CampusTime.make_taipei_datetime(date(2026, 12, 24), 12),
        end_time=CampusTime.make_taipei_datetime(date(2026, 12, 24), 14),
        status=BookingStatus.BOOKED,
    )
    db.session.add(booking)
    db.session.flush()
    db.session.add_all(
        [
            BookingParticipant(booking_id=booking.id, student_id=s2.id),
            BookingParticipant(booking_id=booking.id, student_id=s3.id),
        ]
    )
    db.session.commit()

    # 有效預約共 3 人，不可縮容至 2
    with pytest.raises(RoomError) as e_shrink:
        update_study_room(room.id, capacity=2, librarian_account_id=lib.id, now=now, session=db.session)
    assert e_shrink.value.status_code == 409

    # 不可改開放時間到不含 12–14
    with pytest.raises(RoomError) as e_sched:
        update_room_open_schedules(
            room.id,
            [ScheduleRuleInput(day_of_week=3, open_hour=14, close_hour=22)],
            librarian_account_id=lib.id,
            now=now,
            session=db.session,
        )
    assert e_sched.value.status_code == 409

    # 不可停用有有效預約之房間
    with pytest.raises(RoomError) as e_deact:
        deactivate_study_room(room.id, librarian_account_id=lib.id, now=now, session=db.session)
    assert e_deact.value.status_code == 409

    # 左閉右開邊界：14–16 應視為可預約，12–13 不可預約
    res_adjacent = list_study_rooms(
        RoomFilter(
            start_time=CampusTime.make_taipei_datetime(date(2026, 12, 24), 14),
            end_time=CampusTime.make_taipei_datetime(date(2026, 12, 24), 16),
        ),
        now=now,
        session=db.session,
    )
    assert res_adjacent[0].available is True

    res_overlap = list_study_rooms(
        RoomFilter(
            start_time=CampusTime.make_taipei_datetime(date(2026, 12, 24), 12),
            end_time=CampusTime.make_taipei_datetime(date(2026, 12, 24), 13),
        ),
        now=now,
        session=db.session,
    )
    assert res_overlap[0].available is False

    # 取消預約後應可停用並保留歷史
    booking.status = BookingStatus.CANCELLED
    db.session.commit()
    deactivate_study_room(room.id, librarian_account_id=lib.id, now=now, session=db.session)
    db.session.commit()
    assert db.session.query(Booking).count() == 1

@pytest.mark.parametrize(
    "bad_fields",
    [
        {"day_of_week": 0, "open_hour": None, "close_hour": 22},
        {"day_of_week": 0, "open_hour": 8, "close_hour": None},
        {"day_of_week": 0, "open_hour": "8", "close_hour": 22},
        {"day_of_week": 0, "open_hour": "abc", "close_hour": 22},
        {"day_of_week": 0, "open_hour": 8, "close_hour": "22"},
        {"day_of_week": 0, "open_hour": 8.5, "close_hour": 22},
        {"day_of_week": 0, "open_hour": True, "close_hour": 22},
        {"day_of_week": 0, "open_hour": 8, "close_hour": False},
        {"day_of_week": "0", "open_hour": 8, "close_hour": 22},
        {"day_of_week": True, "open_hour": 8, "close_hour": 22},
        {"day_of_week": 1.5, "open_hour": 8, "close_hour": 22},
    ],
)
def test_update_room_schedules_rejects_non_int_types_in_service(app_ctx, bad_fields: dict) -> None:
    _, _, _, lib = app_ctx
    now = datetime(2026, 12, 24, 0, 0, tzinfo=timezone.utc)
    room = create_study_room("R301", 4, ["whiteboard"], librarian_account_id=lib.id, now=now, session=db.session)
    update_room_open_schedules(
        room.id,
        [ScheduleRuleInput(day_of_week=0, open_hour=8, close_hour=22)],
        librarian_account_id=lib.id,
        now=now,
        session=db.session,
    )
    db.session.commit()

    before_schedules = [
        r.schedules
        for r in list_study_rooms(RoomFilter(include_inactive=True), session=db.session)
        if r.id == room.id
    ]
    before_logs = db.session.query(LibrarianAuditLog).count()

    rule = ScheduleRuleInput(
        day_of_week=bad_fields["day_of_week"],
        open_hour=bad_fields["open_hour"],
        close_hour=bad_fields["close_hour"],
    )
    with pytest.raises(RoomError) as exc_info:
        update_room_open_schedules(
            room.id,
            [rule],
            librarian_account_id=lib.id,
            now=now,
            session=db.session,
        )
    assert exc_info.value.status_code == 400
    assert db.session.query(LibrarianAuditLog).count() == before_logs
    after_schedules = [
        r.schedules
        for r in list_study_rooms(RoomFilter(include_inactive=True), session=db.session)
        if r.id == room.id
    ]
    assert after_schedules == before_schedules


@pytest.fixture()
def librarian_schedule_api():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "test-secret",
        }
    )
    with app.app_context():
        db.create_all()
        lib = LibrarianAccount(username="librarian", password_hash=generate_password_hash("pw"))
        db.session.add(lib)
        db.session.commit()
        now = datetime(2026, 12, 24, 0, 0, tzinfo=timezone.utc)
        room = create_study_room("R302", 4, ["whiteboard"], librarian_account_id=lib.id, now=now, session=db.session)
        update_room_open_schedules(
            room.id,
            [ScheduleRuleInput(day_of_week=0, open_hour=8, close_hour=22)],
            librarian_account_id=lib.id,
            now=now,
            session=db.session,
        )
        db.session.commit()
        room_id = room.id

    client = app.test_client()
    # 沿用 /login 表單欄位；若後續改過登入欄位或 CSRF 設定，對照 tests/test_bookings_routes.py 調整
    login_resp = client.post(
        "/login",
        data={"role": "LIBRARIAN", "account": "librarian", "password": "pw"},
    )
    assert "waterfall_auth=" in " ".join(login_resp.headers.getlist("Set-Cookie")), login_resp.get_data(as_text=True)
    yield app, client, room_id


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"schedules": {}},
        {"schedules": ["bad"]},
        {"schedules": [{"day_of_week": 0, "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": 8}]},
        {"schedules": [{"day_of_week": 0, "open_hour": None, "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": 8, "close_hour": None}]},
        {"schedules": [{"day_of_week": 0, "open_hour": "8", "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": "abc", "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": 8, "close_hour": "22"}]},
        {"schedules": [{"day_of_week": 0, "open_hour": 8.5, "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": True, "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": 8, "close_hour": False}]},
        {"schedules": [{"day_of_week": "0", "open_hour": 8, "close_hour": 22}]},
        {"schedules": [{"day_of_week": True, "open_hour": 8, "close_hour": 22}]},
        {"schedules": [{"day_of_week": 1.5, "open_hour": 8, "close_hour": 22}]},
        {"schedules": [{"day_of_week": 0, "open_hour": 8, "close_hour": 22, "specific_date": 20261225}]},
        {"schedules": [], "clear_specific_dates": "2026-12-25"},
        {"schedules": [], "clear_specific_dates": ["not-a-date"]},
        {"schedules": [], "clear_specific_dates": [123]},
    ],
)
def test_api_update_room_schedules_rejects_invalid_payloads(librarian_schedule_api, payload) -> None:
    app, client, room_id = librarian_schedule_api
    with app.app_context():
        before_schedules = [
            r.schedules
            for r in list_study_rooms(RoomFilter(include_inactive=True), session=db.session)
            if r.id == room_id
        ]
        before_logs = db.session.query(LibrarianAuditLog).count()

    resp = client.put(f"/api/librarian/rooms/{room_id}/schedules", json=payload)
    assert resp.status_code == 400
    body = resp.get_json()
    assert isinstance(body, dict) and body.get("error") and body.get("message")

    with app.app_context():
        assert db.session.query(LibrarianAuditLog).count() == before_logs
        after_schedules = [
            r.schedules
            for r in list_study_rooms(RoomFilter(include_inactive=True), session=db.session)
            if r.id == room_id
        ]
        assert after_schedules == before_schedules