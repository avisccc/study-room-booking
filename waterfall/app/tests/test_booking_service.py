from datetime import timedelta, timezone

import pytest
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql

from app.models import (
    Booking,
    BookingInvitation,
    BookingParticipant,
    BookingStatus,
    InvitationStatus,
    NotificationRecord,
    NotificationStatus,
    StudyRoom,
    WaitlistEntry,
    WaitlistParticipant,
    WaitlistStatus,
)
from app.services.availability_policy import Violation
from app.services.booking_service import (
    BookingError,
    cancel_booking,
    create_booking,
    create_from_accepted_invitation,
    create_from_waitlist,
    modify_booking,
)


@pytest.fixture
def session(booking_session, booking_dependencies):
    return booking_session


def application(session, slot, invitees=("b", "c")):
    booking = Booking(
        room_id="r1", requester_id="a", start_time=slot.start, end_time=slot.end,
        status=BookingStatus.PENDING_CONFIRMATION, agree_to_waitlist=True,
        invitations=[
            BookingInvitation(invitee_id=key, status=InvitationStatus.ACCEPTED,
                              responded_at=slot.start - timedelta(hours=7))
            for key in invitees
        ],
    )
    session.add(booking)
    session.flush()
    return booking


def waiting(session, slot, members=("b", "c")):
    entry = WaitlistEntry(
        room_id="r1", requester_id="a", start_time=slot.start, end_time=slot.end,
        participants=[WaitlistParticipant(student_id=key) for key in members],
    )
    session.add(entry)
    session.flush()
    return entry


def notifications(session):
    return session.scalars(select(NotificationRecord)).all()


def assert_notified(session, result, kind, recipients):
    records = session.scalars(select(NotificationRecord).where(
        NotificationRecord.id.in_(result.enqueued_notification_ids)
    )).all()
    assert len(records) == len(recipients) == len(result.enqueued_notification_ids)
    assert {r.recipient_id for r in records} == recipients
    assert len({r.business_event_key for r in records}) == 1
    for record in records:
        assert record.notification_type == kind
        assert record.status == NotificationStatus.PENDING
        assert result.booking.status_reason in record.content
        assert result.booking.room.name in record.content


def test_create_uses_same_time_and_transaction(session, booking_dependencies, now, slot):
    requested = slot(23, 25)
    result = create_booking("r1", requested, "a", now=now, session=session)
    booking = result.booking
    assert booking.id and booking.status == BookingStatus.BOOKED
    assert booking.requester_id == "a" and not booking.participants
    assert (booking.start_time, booking.end_time) == (requested.start, requested.end)
    assert booking.status_updated_at == booking.created_at == now
    booking_dependencies.eligibility.assert_called_once_with("a", now=now, session=session)
    booking_dependencies.schedule.assert_called_once_with(
        "r1", requested.start, requested.end, session=session
    )
    assert_notified(session, result, "BOOKING_CONFIRMED", {"a"})
    message = notifications(session)[0].content
    assert "2026-12-24 23:00" in message and "2026-12-25 01:00" in message
    session.rollback()
    assert session.scalar(select(Booking)) is None
    assert notifications(session) == []


def test_pending_and_waiting_do_not_occupy_but_new_booking_does(session, slot, now):
    application(session, slot(9, 11))
    waiting(session, slot(9, 11))
    create_booking("r1", slot(9, 11), "a", now=now, session=session)
    create_booking("r1", slot(11, 12), "a", now=now, session=session)
    create_booking("r2", slot(9, 11), "a", now=now, session=session)
    with pytest.raises(BookingError) as exc:
        create_booking("r1", slot(10, 12), "b", now=now, session=session)
    assert exc.value.only_room_conflict
    assert len(notifications(session)) == 3
    assert len(session.scalars(select(WaitlistEntry)).all()) == 1


def test_conflict_and_over_quota_do_not_offer_waitlist(session, slot, now):
    for room in ("r1", "r2"):
        create_booking(room, slot(10, 14), "a", now=now, session=session)
    with pytest.raises(BookingError) as exc:
        create_booking("r1", slot(10, 11), "a", now=now, session=session)
    assert exc.value.availability.violations == {Violation.ROOM_CONFLICT, Violation.DAILY_LIMIT}
    assert not exc.value.only_room_conflict
    assert len(session.scalars(select(Booking)).all()) == len(notifications(session)) == 2
    assert session.scalar(select(WaitlistEntry)) is None


@pytest.mark.parametrize(("room", "actor", "hour", "violation"), [
    ("r1", "a", 6, Violation.START_NOT_FUTURE),
    ("r1", "c", 10, Violation.REQUESTER_INELIGIBLE),
    ("missing", "a", 10, Violation.ROOM_UNAVAILABLE),
])
def test_rejected_create_writes_nothing(session, slot, now, room, actor, hour, violation):
    with pytest.raises(BookingError) as exc:
        create_booking(room, slot(hour, hour + 1), actor, now=now, session=session)
    assert exc.value.availability.violations == {violation}
    assert session.scalar(select(Booking)) is None
    assert not notifications(session)


def test_unavailable_notification_service_requires_outer_rollback(
    session, booking_dependencies, slot, now
):
    booking_dependencies.enqueue.side_effect = NotImplementedError
    with pytest.raises(NotImplementedError), session.begin():
        create_booking("r1", slot(9, 10), "a", now=now, session=session)
    assert session.scalar(select(Booking)) is None


def test_cross_room_lock_order_in_postgresql_sql(session, slot, now):
    """只驗證 PostgreSQL SQL 產生結果，實際競爭見 test_booking_concurrency。"""
    booking = create_booking("r2", slot(9, 11), "a", now=now, session=session).booking
    locks = []

    @event.listens_for(session, "do_orm_execute")
    def capture_locks(state):
        if state.is_select:
            sql = str(state.statement.compile(dialect=postgresql.dialect()))
            if "FOR UPDATE" in sql or "FOR NO KEY UPDATE" in sql:
                locks.append(sql)

    modify_booking(booking.id, "a", "r1", slot(10, 12), now=now, session=session)
    assert "ORDER BY study_rooms.id FOR UPDATE" in locks[0]
    assert "FROM students" in locks[1]
    assert "FROM bookings" in locks[2]


def test_modify_changes_room_time_preserves_members_and_releases_slot(session, slot, now):
    booking = create_booking("r2", slot(9, 11), "a", now=now, session=session).booking
    booking.participants.append(BookingParticipant(student_id="c", accepted_at=now))
    session.flush()
    participant_id = booking.participants[0].id
    assert booking.room.id == "r2"
    entry = waiting(session, slot(12, 13))
    result = modify_booking(booking.id, "a", "r1", slot(10, 12), now=now, session=session)
    assert result.booking.id == booking.id and booking.room.id == "r1"
    assert booking.status == BookingStatus.BOOKED and booking.status_updated_at == now
    assert [p.id for p in booking.participants] == [participant_id]
    assert_notified(session, result, "BOOKING_MODIFIED", {"a", "c"})
    other = modify_booking(booking.id, "a", "r1", slot(11, 13), now=now, session=session)
    assert_notified(session, other, "BOOKING_MODIFIED", {"a", "c"})
    assert set(result.enqueued_notification_ids).isdisjoint(other.enqueued_notification_ids)
    assert entry.status == WaitlistStatus.WAITING
    create_booking("r2", slot(9, 11), "b", now=now, session=session)


def test_modification_replaces_hours_and_count_at_both_limits(session, slot, now):
    original = create_booking("r1", slot(10, 14), "a", now=now, session=session).booking
    create_booking("r2", slot(10, 14), "a", now=now, session=session)
    for day in range(1, 9):
        create_booking("r1", slot(24 * day, 24 * day + 1), "a", now=now, session=session)
    with pytest.raises(BookingError) as exc:
        create_booking("r3", slot(34, 35), "a", now=now, session=session)
    assert exc.value.availability.violations == {Violation.BOOKING_LIMIT}
    modify_booking(original.id, "a", "r1", slot(9, 13), now=now, session=session)
    assert original.start_time == slot(9, 13).start
    assert len(session.scalars(select(Booking)).all()) == 10


@pytest.mark.parametrize(("old", "new"), [(9, 10), (10, 9)])
def test_modify_deadline_both_starts(session, slot, now, old, new):
    booking = create_booking("r1", slot(old, old + 1), "a", now=now, session=session).booking
    with pytest.raises(BookingError) as exc:
        modify_booking(booking.id, "a", "r2", slot(new, new + 1),
                       now=now + timedelta(seconds=1), session=session)
    assert exc.value.availability.violations == {Violation.CHANGE_DEADLINE}
    assert booking.room_id == "r1" and len(notifications(session)) == 1
    modify_booking(booking.id, "a", "r2", slot(new, new + 1), now=now, session=session)
    assert booking.room_id == "r2"


@pytest.mark.parametrize("status", list(BookingStatus))
def test_modification_requires_owner_and_booked(session, slot, now, status):
    booking = application(session, slot(10, 11))
    booking.status = status
    actor = "b" if status == BookingStatus.BOOKED else "a"
    with pytest.raises(BookingError):
        modify_booking(booking.id, actor, "r2", slot(12, 13), now=now, session=session)
    assert booking.room_id == "r1" and booking.status == status
    assert not notifications(session)


def test_rejected_modification_preserves_original_and_prior_work(session, slot, now):
    original = create_booking("r1", slot(9, 10), "a", now=now, session=session).booking
    create_booking("r2", slot(10, 14), "a", now=now, session=session)
    create_booking("r2", slot(14, 17), "a", now=now, session=session)
    with pytest.raises(BookingError) as exc:
        modify_booking(original.id, "a", "r2", slot(10, 12), now=now, session=session)
    assert exc.value.availability.violations == {Violation.ROOM_CONFLICT, Violation.DAILY_LIMIT}
    session.commit()
    assert original.room_id == "r1"
    assert original.start_time.replace(tzinfo=timezone.utc) == slot(9, 10).start
    assert len(notifications(session)) == 3


def test_acceptance_uses_original_and_notifies_once(session, slot, now):
    original = application(session, slot(12, 14))
    key = original.id
    session.commit()
    result = create_from_accepted_invitation(
        key, ["c", "b"], campus_tz=slot(12, 14).campus_tz, now=now, session=session
    )
    assert result.booking.id == key and original.status == BookingStatus.BOOKED
    assert original.agree_to_waitlist
    assert {p.student_id for p in original.participants} == {"b", "c"}
    assert {p.student_id: p.accepted_at for p in original.participants} == {
        i.invitee_id: i.responded_at for i in original.invitations
    }
    assert_notified(session, result, "BOOKING_CONFIRMED", {"a", "b", "c"})
    with pytest.raises(BookingError):
        create_from_accepted_invitation(
            key, ["b", "c"], campus_tz=slot(12, 14).campus_tz, now=now, session=session
        )
    assert len(session.scalars(select(Booking)).all()) == 1
    assert len(notifications(session)) == 3


def test_acceptance_preserves_already_recorded_participant(session, slot, now):
    requested = slot(12, 14)
    original = application(session, requested)
    accepted = BookingParticipant(student_id="b", accepted_at=now - timedelta(hours=1))
    original.participants.append(accepted)
    session.flush()
    key = accepted.id
    result = create_from_accepted_invitation(
        original.id, ["b", "c"], campus_tz=requested.campus_tz, now=now, session=session
    )
    members = {member.student_id: member.id for member in result.booking.participants}
    assert set(members) == {"b", "c"} and members["b"] == key
    assert_notified(session, result, "BOOKING_CONFIRMED", {"a", "b", "c"})


@pytest.mark.parametrize(("status", "members"), [
    (InvitationStatus.PENDING, ["b", "c"]),
    (InvitationStatus.REJECTED, ["b", "c"]),
    (InvitationStatus.CLOSED, ["b", "c"]),
    (InvitationStatus.ACCEPTED, ["b"]),
    (InvitationStatus.ACCEPTED, ["b", "b"]),
])
def test_invalid_invitation_source(session, slot, now, status, members):
    requested = slot(12, 14)
    booking = application(session, requested)
    booking.invitations[0].status = status
    with pytest.raises(BookingError):
        create_from_accepted_invitation(
            booking.id, members, campus_tz=requested.campus_tz, now=now, session=session
        )
    assert booking.status == BookingStatus.PENDING_CONFIRMATION and not booking.participants
    assert not notifications(session)


@pytest.mark.parametrize("members", [(), ("b", "c")])
def test_waitlist_creates_once_with_complete_slot_and_members(session, slot, now, members):
    requested = slot(23, 26)
    entry = waiting(session, requested, members)
    result = create_from_waitlist(entry.id, campus_tz=requested.campus_tz, now=now, session=session)
    assert entry.status == WaitlistStatus.PROMOTED and entry.status_changed_at == now
    booking = result.booking
    assert booking.status == BookingStatus.BOOKED and booking.requester_id == "a"
    assert (booking.start_time, booking.end_time) == (requested.start, requested.end)
    assert {p.student_id for p in booking.participants} == set(members)
    assert_notified(session, result, "WAITLIST_PROMOTED", {"a", *members})
    with pytest.raises(BookingError):
        create_from_waitlist(entry.id, campus_tz=requested.campus_tz, now=now, session=session)
    assert len(session.scalars(select(Booking)).all()) == 1
    assert len(notifications(session)) == 1 + len(members)


@pytest.mark.parametrize("status", [WaitlistStatus.WITHDRAWN, WaitlistStatus.EXPIRED])
def test_closed_waitlist_cannot_book(session, slot, now, status):
    requested = slot(12, 14)
    entry = waiting(session, requested)
    entry.status = status
    with pytest.raises(BookingError):
        create_from_waitlist(entry.id, campus_tz=requested.campus_tz, now=now, session=session)
    assert entry.status == status and session.scalar(select(Booking)) is None
    assert not notifications(session)


@pytest.mark.parametrize("source", ["invitation", "waitlist"])
def test_lost_conditional_update_cannot_notify_or_create_participants(session, slot, now, source):
    requested = slot(12, 14)
    original = application(session, requested) if source == "invitation" else waiting(session, requested)

    @event.listens_for(session, "do_orm_execute")
    def simulate_lost_transition(state):
        if state.is_update:
            state.statement = state.statement.where(False)

    with pytest.raises(BookingError):
        if source == "invitation":
            create_from_accepted_invitation(
                original.id, ["b", "c"], campus_tz=requested.campus_tz, now=now, session=session
            )
        else:
            create_from_waitlist(original.id, campus_tz=requested.campus_tz, now=now, session=session)
    assert not notifications(session)
    assert session.scalar(select(BookingParticipant)) is None
    assert session.scalar(select(Booking).where(Booking.status == BookingStatus.BOOKED)) is None


@pytest.mark.parametrize("source", ["invitation", "waitlist"])
@pytest.mark.parametrize("reason", [Violation.OVER_CAPACITY, Violation.START_NOT_FUTURE, Violation.ROOM_CONFLICT])
def test_source_revalidated_without_closing_on_failure(session, slot, now, source, reason):
    requested = slot(12, 14)
    if reason == Violation.OVER_CAPACITY:
        session.get(StudyRoom, "r1").capacity = 2
    elif reason == Violation.START_NOT_FUTURE:
        now = requested.start
    else:
        create_booking("r1", slot(13, 15), "b", now=now, session=session)
    before = notifications(session)
    if source == "invitation":
        booking = application(session, requested)
        with pytest.raises(BookingError) as exc:
            create_from_accepted_invitation(
                booking.id, ["b", "c"], campus_tz=requested.campus_tz, now=now, session=session
            )
        assert booking.status == BookingStatus.PENDING_CONFIRMATION
    else:
        entry = waiting(session, requested)
        with pytest.raises(BookingError) as exc:
            create_from_waitlist(entry.id, campus_tz=requested.campus_tz, now=now, session=session)
        assert entry.status == WaitlistStatus.WAITING
    assert exc.value.availability.violations == {reason}
    assert notifications(session) == before


@pytest.mark.parametrize("source", ["invitation", "waitlist", "modify"])
def test_outer_rollback_after_partial_enqueue(session, booking_dependencies, slot, now, source):
    requested = slot(12, 14)
    if source == "waitlist":
        original = waiting(session, requested)
    elif source == "invitation":
        original = application(session, requested)
    else:
        original = create_booking("r1", requested, "a", now=now, session=session).booking
        original.participants.append(BookingParticipant(student_id="b", accepted_at=now))
    key = original.id
    session.commit()
    enqueue = booking_dependencies.enqueue.side_effect

    def fail_second(payload, *, session):
        if payload.recipient_id != "a":
            raise RuntimeError("enqueue failed")
        return enqueue(payload, session=session)

    booking_dependencies.enqueue.side_effect = fail_second
    with pytest.raises(RuntimeError, match="enqueue failed"), session.begin():
        if source == "waitlist":
            create_from_waitlist(key, campus_tz=requested.campus_tz, now=now, session=session)
        elif source == "invitation":
            create_from_accepted_invitation(
                key, ["b", "c"], campus_tz=requested.campus_tz, now=now, session=session
            )
        else:
            modify_booking(key, "a", "r2", slot(11, 13), now=now, session=session)
    if source == "modify":
        assert original.room_id == "r1" and len(notifications(session)) == 1
    else:
        assert not notifications(session)
        assert session.scalar(select(BookingParticipant)) is None
        if source == "waitlist":
            assert original.status == WaitlistStatus.WAITING
            assert session.scalar(select(Booking)) is None
        else:
            assert original.status == BookingStatus.PENDING_CONFIRMATION


def test_cancel_at_three_hours_keeps_history_and_cannot_repeat(session, now, slot):
    period = slot(9, 11)
    booking = create_booking("r1", period, "a", now=now, session=session).booking
    booking.participants.append(BookingParticipant(student_id="b", accepted_at=now))
    withdrawn = waiting(session, period, members=())
    withdrawn.status = WaitlistStatus.WITHDRAWN
    result = cancel_booking(booking.id, "a", campus_tz=period.campus_tz, now=now, session=session)
    assert booking.status == BookingStatus.CANCELLED and booking.status_updated_at == now
    assert booking.status_reason and [p.student_id for p in booking.participants] == ["b"]
    assert_notified(session, result, "BOOKING_CANCELLED", {"a", "b"})
    assert withdrawn.status == WaitlistStatus.WITHDRAWN
    later = waiting(session, slot(12, 13))
    with pytest.raises(BookingError):
        cancel_booking(booking.id, "a", campus_tz=period.campus_tz, now=now, session=session)
    assert later.status == WaitlistStatus.WAITING
    assert len(notifications(session)) == 3


@pytest.mark.parametrize("reason", ["late", "other", "missing", "pending", "checked_in", "completed", "no_show"])
def test_rejected_cancellation_never_promotes(session, now, slot, reason):
    period = slot(9, 10)
    booking = create_booking("r1", period, "a", now=now, session=session).booking
    if reason == "pending":
        booking.status = BookingStatus.PENDING_CONFIRMATION
    elif reason in ("checked_in", "completed", "no_show"):
        booking.status = BookingStatus[reason.upper()]
    original = booking.status
    entry = waiting(session, slot(12, 13))
    with pytest.raises(BookingError):
        cancel_booking(
            booking.id if reason != "missing" else "missing",
            "b" if reason == "other" else "a", campus_tz=period.campus_tz,
            now=now + timedelta(seconds=1) if reason == "late" else now, session=session,
        )
    assert booking.status == original and entry.status == WaitlistStatus.WAITING
    assert len(notifications(session)) == 1


def test_lost_cancel_transition_does_not_process_queue(session, now, slot):
    period = slot(10, 11)
    booking = create_booking("r1", period, "a", now=now, session=session).booking
    entry = waiting(session, slot(12, 13))

    @event.listens_for(session, "do_orm_execute")
    def simulate_lost_transition(state):
        if state.is_update:
            state.statement = state.statement.where(False)

    with pytest.raises(BookingError):
        cancel_booking(booking.id, "a", campus_tz=period.campus_tz, now=now, session=session)
    assert booking.status == BookingStatus.BOOKED
    assert entry.status == WaitlistStatus.WAITING and entry.last_skip_reason is None
    assert len(notifications(session)) == 1


def test_cancel_failure_rolls_back_prior_promotion_and_notifications(
    session, booking_dependencies, slot, now
):
    period = slot(10, 11)
    booking = create_booking("r1", period, "b", now=now, session=session).booking
    entry = waiting(session, period, members=("c",))
    key = booking.id
    session.commit()
    enqueue = booking_dependencies.enqueue.side_effect

    def fail_on_cancellation(payload, *, session):
        if payload.notification_type == "BOOKING_CANCELLED":
            assert entry.status == WaitlistStatus.PROMOTED
            raise RuntimeError("enqueue failed")
        return enqueue(payload, session=session)

    booking_dependencies.enqueue.side_effect = fail_on_cancellation
    with pytest.raises(RuntimeError, match="enqueue failed"), session.begin():
        cancel_booking(key, "b", campus_tz=period.campus_tz, now=now, session=session)
    assert booking.status == BookingStatus.BOOKED and entry.status == WaitlistStatus.WAITING
    assert session.scalars(select(Booking)).one().id == key
    assert session.scalar(select(BookingParticipant)) is None
    assert len(notifications(session)) == 1
