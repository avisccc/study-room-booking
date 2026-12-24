from datetime import datetime, timedelta, timezone
from unittest.mock import create_autospec
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import (
    Booking, BookingParticipant, BookingStatus, Student, StudyRoom, WaitlistEntry,
)
from app.services import penalty_service, room_service
from app.services.availability_policy import AvailabilityPolicy, Violation
from app.services.time_slot import TimeSlot

TAIPEI = ZoneInfo("Asia/Taipei")


def at(hour, day=0):
    midnight = datetime(2026, 12, 24, tzinfo=TAIPEI)
    return (midnight + timedelta(days=day, hours=hour)).astimezone(timezone.utc)


def slot(start, end):
    return TimeSlot.create(at(start), at(end), campus_tz=TAIPEI)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        for key in ("a", "b", "c"):
            session.add(Student(
                id=key, student_id=f"no-{key}", name=key,
                email=f"{key}@example.test", password_hash="unused",
            ))
        for key in ("r1", "r2"):
            session.add(StudyRoom(id=key, name=key, capacity=2))
        session.flush()
        yield session
    engine.dispose()


@pytest.fixture(autouse=True)
def schedule(monkeypatch):
    def get_room(room_id, *, session):
        return session.get(StudyRoom, room_id)

    lookup = create_autospec(room_service.get_study_room_by_id, side_effect=get_room)
    monkeypatch.setattr(room_service, "get_study_room_by_id", lookup)
    check = create_autospec(room_service.is_within_room_open_schedule, return_value=(True, None))
    monkeypatch.setattr(room_service, "is_within_room_open_schedule", check)
    return check


@pytest.fixture(autouse=True)
def eligibility(monkeypatch):
    def check(student_db_id, *, now, session):
        suspended = student_db_id == "b"
        status = penalty_service.StudentPenaltyStatus(
            student_db_id, 3 if suspended else 0, suspended, None, 0
        )
        return not suspended, "停權" if suspended else None, status

    mock = create_autospec(penalty_service.check_student_booking_eligibility, side_effect=check)
    monkeypatch.setattr(penalty_service, "check_student_booking_eligibility", mock)
    return mock


def book(session, start, end, *, room="r1", requester="a", status=BookingStatus.BOOKED, day=0):
    booking = Booking(
        room_id=room, requester_id=requester, status=status,
        start_time=at(start, day), end_time=at(end, day),
    )
    session.add(booking)
    session.flush()
    return booking


def check(
    session, start=10, end=11, *, room="r1", requester="a", participants=(),
    exclude=None, now=None,
):
    return AvailabilityPolicy.check(
        room, slot(start, end), requester, participants, exclude_booking_id=exclude,
        now=at(6) if now is None else now, session=session,
    )


def test_start_must_be_strictly_after_server_time(session):
    assert check(session, now=at(10) - timedelta(microseconds=1)).available
    for now in (at(10), at(10) + timedelta(seconds=1)):
        assert check(session, now=now).violations == {Violation.START_NOT_FUTURE}
    with pytest.raises(ValueError):
        check(session, now=at(10).replace(tzinfo=None))


def test_missing_and_disabled_room(session, schedule):
    session.get(StudyRoom, "r1").is_active = False
    for room in ("r1", "missing"):
        assert check(session, room=room).violations == {Violation.ROOM_UNAVAILABLE}
    schedule.assert_not_called()


def test_schedule_receives_entire_cross_day_interval(session, schedule):
    assert check(session, 22, 24).available
    schedule.assert_called_once_with("r1", at(22), at(24), session=session)
    schedule.return_value = False, "隔日 00:00–01:00 未開放"
    assert check(session, 22, 25).violations == {Violation.OUTSIDE_SCHEDULE}
    schedule.assert_called_with("r1", at(22), at(1, day=1), session=session)


@pytest.mark.parametrize("dependency", ["room", "schedule", "eligibility"])
def test_unimplemented_services_never_default_to_success(session, schedule, eligibility, dependency):
    checks = {
        "room": room_service.get_study_room_by_id,
        "schedule": schedule,
        "eligibility": eligibility,
    }
    checks[dependency].side_effect = NotImplementedError
    with pytest.raises(NotImplementedError):
        check(session)


def test_capacity_includes_requester_and_rechecks_current_room(session):
    assert check(session, participants=["b"]).available
    assert check(session, participants=["b", "c"]).violations == {Violation.OVER_CAPACITY}
    session.get(StudyRoom, "r1").capacity = 1
    assert check(session, participants=["b"]).violations == {Violation.OVER_CAPACITY}


@pytest.mark.parametrize("participants", [["a"], ["b", "b"], ["no-b"], ["unknown"]])
def test_participants_must_be_distinct_other_student_ids(session, participants):
    assert check(session, participants=participants).violations == {Violation.INVALID_PARTICIPANTS}


def test_public_room_check_is_separate_from_requester_eligibility(session, eligibility):
    assert AvailabilityPolicy.check_room("r1", slot(10, 11), now=at(6), session=session).available
    eligibility.assert_not_called()
    assert check(session, requester="b").violations == {Violation.REQUESTER_INELIGIBLE}
    eligibility.assert_called_once_with("b", now=at(6), session=session)
    eligibility.reset_mock()
    assert check(session, participants=["b"]).available
    eligibility.assert_called_once_with("a", now=at(6), session=session)


def test_adjacent_slots_and_cross_room_overlap(session):
    book(session, 9, 12)
    assert check(session, 8, 9).available
    assert check(session, 12, 13).available
    assert check(session, 9, 12, room="r2").available
    assert check(session, 11, 13).only_room_conflict
    assert check(session, 8, 10, requester="c").only_room_conflict


@pytest.mark.parametrize("status", list(BookingStatus))
def test_only_active_statuses_occupy_room_and_quota(session, status):
    book(session, 8, 12, status=status)
    book(session, 12, 16, room="r2")
    result = check(session, 10, 11, now=at(8))
    if status in (BookingStatus.BOOKED, BookingStatus.CHECKED_IN):
        assert result.violations == {Violation.ROOM_CONFLICT, Violation.DAILY_LIMIT}
        assert not result.only_room_conflict
    else:
        assert result.available


@pytest.mark.parametrize("status", [BookingStatus.BOOKED, BookingStatus.CHECKED_IN])
def test_end_equal_now_releases_room_and_quota(session, status):
    book(session, 6, 10, status=status)
    book(session, 10, 14, room="r2")
    assert check(session, 14, 15, now=at(10)).available
    usage = AvailabilityPolicy.check_room("r1", slot(8, 10), now=at(10), session=session)
    assert usage.violations == {Violation.START_NOT_FUTURE}


def test_room_usage_reflects_changes_in_same_transaction(session, eligibility):
    booking = book(session, 8, 12, requester="c")
    usage = AvailabilityPolicy.check_room("r1", slot(10, 11), now=at(6), session=session)
    assert usage.only_room_conflict
    booking.status = BookingStatus.CANCELLED
    session.flush()
    assert AvailabilityPolicy.check_room("r1", slot(10, 11), now=at(6), session=session).available
    eligibility.assert_not_called()


def test_waiting_and_participation_do_not_consume_personal_quota(session):
    book(session, 6, 10)
    book(session, 10, 13)
    other = book(session, 14, 18, requester="c")
    session.add(BookingParticipant(booking_id=other.id, student_id="a"))
    session.add(WaitlistEntry(room_id="r2", requester_id="a", start_time=at(14), end_time=at(16)))
    assert check(session, 14, 15, room="r2").available
    assert check(session, 14, 16, room="r2").violations == {Violation.DAILY_LIMIT}


@pytest.mark.parametrize("day", [0, 1])
def test_cross_midnight_quota_checked_on_each_taipei_date(session, day):
    book(session, 10, 14, day=day)
    book(session, 14, 17, day=day)
    assert check(session, 23, 25).available
    assert check(session, 22, 26).violations == {Violation.DAILY_LIMIT}


def test_sqlite_utc_round_trip_splits_existing_booking(session):
    book(session, 23, 26)
    book(session, 10, 14, day=1)
    session.expunge_all()
    assert session.scalar(select(Booking.start_time)).tzinfo is None
    assert check(session, 26, 28).available
    assert check(session, 26, 29).violations == {Violation.DAILY_LIMIT}


def test_tenth_allowed_eleventh_rejected_and_conflict_is_not_the_only_issue(session):
    for day in range(1, 10):
        book(session, 10, 11, day=day)
    assert check(session).available
    book(session, 10, 11, day=10)
    assert check(session).violations == {Violation.BOOKING_LIMIT}
    book(session, 10, 11, requester="c")
    result = check(session)
    assert result.violations == {Violation.BOOKING_LIMIT, Violation.ROOM_CONFLICT}
    assert not result.only_room_conflict


def test_modification_excludes_original_from_room_hours_and_count(session, eligibility):
    original = book(session, 10, 14)
    book(session, 14, 18)
    for day in range(1, 9):
        book(session, 10, 11, day=day)
    assert check(session, 9, 13, exclude=original.id).available
    assert check(session, 14, 18, room="r2", exclude=original.id).available
    assert check(session, 13, 15, exclude=original.id).only_room_conflict
    eligibility.assert_not_called()
    assert (original.room_id, original.start_time, original.end_time) == ("r1", at(10), at(14))


def test_cross_room_modification_rechecks_destination_day_quota(session):
    original = book(session, 10, 12)
    book(session, 8, 12, day=1)
    book(session, 12, 16, day=1)
    result = check(session, 23, 25, room="r2", exclude=original.id)
    assert result.violations == {Violation.DAILY_LIMIT}
    session.refresh(original)
    assert (original.room_id, original.status) == ("r1", BookingStatus.BOOKED)


@pytest.mark.parametrize(("old", "new"), [(9, 11), (11, 9)])
def test_modification_deadline_applies_to_both_starts(session, old, new):
    original = book(session, old, old + 1)
    assert check(session, new, new + 1, exclude=original.id, now=at(6)).available
    late = check(session, new, new + 1, exclude=original.id, now=at(6) + timedelta(seconds=1))
    assert late.violations == {Violation.CHANGE_DEADLINE}


def test_exclusion_requires_requesters_own_booked_record(session):
    other = book(session, 10, 11, requester="c")
    pending = book(session, 12, 13, status=BookingStatus.PENDING_CONFIRMATION)
    for booking_id in (other.id, pending.id, "missing"):
        assert Violation.INVALID_ORIGINAL in check(session, exclude=booking_id).violations


def test_conflict_does_not_mask_other_violations(session, schedule):
    book(session, 10, 11, requester="c")
    schedule.return_value = False, "未開放"
    result = check(session, requester="b", participants=["a", "c"])
    assert result.violations == {
        Violation.ROOM_CONFLICT, Violation.OUTSIDE_SCHEDULE,
        Violation.REQUESTER_INELIGIBLE, Violation.OVER_CAPACITY,
    }
    assert not result.available
    assert not result.only_room_conflict
