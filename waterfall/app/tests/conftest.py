"""A02 測試共用資料。只有明確要求 booking_dependencies 的測試使用替身。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import create_autospec
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import NotificationRecord, Student, StudyRoom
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
