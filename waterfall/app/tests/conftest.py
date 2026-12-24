"""A02 / A05 / A06 測試共用資料。只有明確要求 booking_dependencies 的測試使用替身。"""

import sys
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import create_app
from app.extensions import db
from app.models import NotificationRecord, RoomOpenSchedule, Student, StudyRoom
from app.services import auth_service, booking_lifecycle_service as lifecycle
from app.services import notification_service, penalty_service, room_service
from app.services.time_slot import TimeSlot


@pytest.fixture
def slot():
    taipei = ZoneInfo("Asia/Taipei")
    midnight = datetime(2026, 12, 24, tzinfo=taipei).astimezone(timezone.utc)

    def make(start, end):
        return TimeSlot.create(
            midnight + timedelta(hours=start), midnight + timedelta(hours=end), campus_tz=taipei
        )

    return make


@pytest.fixture
def now(slot):
    return slot(6, 7).start


@pytest.fixture
def seed_booking_data():
    def seed(session):
        for key in ("a", "b", "c"):
            session.add(Student(
                id=key, student_id=f"no-{key}", name=key,
                email=f"{key}@example.test", password_hash="unused",
            ))
        for key in ("r1", "r2", "r3"):
            session.add(StudyRoom(id=key, name=f"Room {key}", capacity=3))
        session.flush()

    return seed


@pytest.fixture
def booking_session(seed_booking_data):
    engine = create_engine("sqlite:///:memory:")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        seed_booking_data(session)
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def booking_dependencies(monkeypatch):
    def get_room(room_id, *, session):
        return session.get(StudyRoom, room_id)

    def eligibility(student_db_id, *, now, session):
        suspended = student_db_id == "c"
        status = penalty_service.StudentPenaltyStatus(
            student_db_id, 3 if suspended else 0, suspended, None, 0
        )
        return not suspended, "停權" if suspended else None, status

    def enqueue(payload, *, session):
        record = session.scalar(select(NotificationRecord).where(
            NotificationRecord.business_event_key == payload.business_event_key,
            NotificationRecord.notification_type == payload.notification_type,
            NotificationRecord.recipient_id == payload.recipient_id,
        ))
        if record is not None:
            return notification_service.EnqueueNotificationResult(record, True)
        record = NotificationRecord(
            business_event_key=payload.business_event_key, recipient_id=payload.recipient_id,
            notification_type=payload.notification_type, content=payload.content,
        )
        session.add(record)
        session.flush()
        return notification_service.EnqueueNotificationResult(record, False)

    def replace(service, name, **options):
        mock = create_autospec(getattr(service, name), **options)
        monkeypatch.setattr(service, name, mock)
        return mock

    return SimpleNamespace(
        room=replace(room_service, "get_study_room_by_id", side_effect=get_room),
        schedule=replace(room_service, "is_within_room_open_schedule", return_value=(True, None)),
        eligibility=replace(penalty_service, "check_student_booking_eligibility", side_effect=eligibility),
        enqueue=replace(notification_service, "enqueue_notification", side_effect=enqueue),
    )


class CampusTime:
    TZ = ZoneInfo("Asia/Taipei")

    @classmethod
    def to_taipei(cls, value):
        return value.astimezone(cls.TZ)

    @classmethod
    def make_taipei_datetime(cls, day, hour):
        return (datetime.combine(day, time(), cls.TZ) + timedelta(hours=hour)).astimezone(timezone.utc)


@pytest.fixture
def app(now, seed_booking_data):
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "AUTH_COOKIE_NAME": "student_test", "CLOCK": Mock(now=Mock(return_value=now)),
    })
    with app.app_context():
        db.create_all()
        seed_booking_data(db.session)
        db.session.get(Student, "b").name = "其他預約者"
        for i, tags in enumerate([["whiteboard", "monitor"], ["projector", "whiteboard"], ["monitor"]], 1):
            room = db.session.get(StudyRoom, f"r{i}")
            room.name, room.equipment_tags, room.capacity = f"R10{i}", tags, 2 * i + 2
            room.open_schedules = [RoomOpenSchedule(day_of_week=3, open_hour=8, close_hour=22)]
        db.session.add(StudyRoom(name="停用房", capacity=9, is_active=False, equipment_tags=["隱藏標籤"]))
        db.session.commit()
    return app


@pytest.fixture
def web(app, monkeypatch, booking_dependencies):
    monkeypatch.setitem(sys.modules, "app.time_utils", SimpleNamespace(CampusTime=CampusTime, SystemClock=Mock()))

    def require(token, *, session):
        if token != "valid":
            raise auth_service.AuthError(401, "INVALID", "登入已失效")
        return auth_service.SessionIdentity("login", "STUDENT", "a", "no-a", "林同學")

    def list_rooms(filters, *, session):
        active_only = not filters.include_inactive if hasattr(filters, "include_inactive") else filters.active_only
        return [r for r in session.scalars(select(StudyRoom))
                if (not active_only or r.is_active) and r.capacity >= (filters.min_capacity or 1)
                and set(filters.equipment_tags).issubset(r.equipment_tags)]

    def replace(module, name, **kwargs):
        mock = create_autospec(getattr(module, name), **kwargs)
        monkeypatch.setattr(module, name, mock)
        return mock

    client = app.test_client()
    client.set_cookie("student_test", "valid")
    return SimpleNamespace(
        client=client, clock=app.config["CLOCK"], deps=booking_dependencies,
        auth=replace(auth_service, "require_student", side_effect=require),
        rooms=replace(room_service, "list_study_rooms", side_effect=list_rooms),
        reconcile=replace(lifecycle, "reconcile_bookings_in_scope", return_value=lifecycle.ReconcileResult([], [], [], [])),
        dispatch=replace(notification_service, "dispatch_notifications", return_value=[]),
    )
