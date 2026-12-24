from datetime import timedelta, timezone

import pytest
from sqlalchemy import event, select

from app.models import (
    Booking, BookingInvitation, BookingParticipant, BookingStatus, InvitationStatus,
    NotificationRecord, NotificationStatus, StudyRoom, WaitlistEntry, WaitlistStatus,
)
from app.services import booking_service, penalty_service, waitlist_service
from app.services.booking_service import BookingError, cancel_booking, create_booking
from app.services.invitation_service import (
    accept_invitation,
    cancel_pending_booking,
    create_pending_booking,
    expire_overdue_pending_bookings,
    reject_invitation,
)


@pytest.fixture
def session(booking_session, booking_dependencies):
    return booking_session


@pytest.fixture
def period(slot):
    return slot(10, 12)


def invite(session, period, now, *, keys=("no-b", "c@example.test"), agree=False, room="r1", owner="a"):
    return create_pending_booking(
        room, period, owner, keys, agree_to_waitlist=agree, now=now, session=session
    )


def replies(booking):
    return {i.invitee_id: i for i in booking.invitations}


def accept(session, booking, member, period, now):
    return accept_invitation(
        replies(booking)[member].id, member, campus_tz=period.campus_tz, now=now, session=session
    )


def assert_notifications(session, result, kind, recipients):
    ids = result.enqueued_notification_ids
    records = session.scalars(select(NotificationRecord).where(NotificationRecord.id.in_(ids))).all()
    assert len(records) == len(ids) == len(recipients)
    assert {r.recipient_id for r in records} == set(recipients)
    assert {r.notification_type for r in records} == {kind}
    assert {r.status for r in records} == {NotificationStatus.PENDING}
    assert len({r.business_event_key for r in records}) == 1
    return records


def test_pending_resolves_business_identifiers_preserves_intent_and_notifies_only_invitees(
    session, period, now, booking_dependencies
):
    result = invite(session, period, now, agree=True)
    booking = result.booking
    assert booking.status == BookingStatus.PENDING_CONFIRMATION and booking.agree_to_waitlist
    assert booking.requester_id == "a" and booking.status_updated_at == now
    assert set(replies(booking)) == {"b", "c"}
    assert all(i.status == InvitationStatus.PENDING for i in booking.invitations)
    assert not booking.participants and session.scalar(select(WaitlistEntry)) is None
    sent = assert_notifications(session, result, "INVITATION_SENT", {"b", "c"})
    assert all("Room r1" in n.content and "10:00" in n.content and "待確認" in n.content for n in sent)
    booking_dependencies.eligibility.assert_called_once_with("a", now=now, session=session)
    # 同房仍可成立正式預約，待確認不先占房或額度。
    create_booking("r1", period, "a", now=now, session=session)


@pytest.mark.parametrize("keys", [
    (), ("no-a",), ("a@example.test",), ("no-b", "b@example.test"),
    ("no-b", "no-b"), ("unknown",), ("b",), ("  ",), ("no-b", None), "no-b",
])
def test_invalid_invitees_leave_no_partial_records(session, period, now, keys):
    with pytest.raises(BookingError):
        invite(session, period, now, keys=keys)
    assert session.scalar(select(Booking)) is None
    assert session.scalar(select(BookingInvitation)) is None
    assert session.scalar(select(NotificationRecord)) is None


@pytest.mark.parametrize("reason", ["disabled", "schedule", "capacity", "suspended", "started"])
def test_pending_validates_room_slot_requester_and_capacity(
    session, booking_dependencies, period, now, reason
):
    if reason == "disabled":
        session.get(StudyRoom, "r1").is_active = False
    if reason == "schedule":
        booking_dependencies.schedule.return_value = False, "未開放"
    if reason == "capacity":
        session.get(StudyRoom, "r1").capacity = 2
    owner, keys = ("c", ("no-b",)) if reason == "suspended" else ("a", ("no-b", "no-c"))
    with pytest.raises(BookingError):
        invite(session, period, period.start if reason == "started" else now, owner=owner, keys=keys)
    assert session.scalar(select(Booking)) is None
    assert session.scalar(select(NotificationRecord)) is None


def test_only_invitee_can_reply_once_and_final_acceptance_reuses_booking(
    session, period, now, monkeypatch
):
    original = invite(session, period, now, agree=True).booking
    invitation_id = replies(original)["b"].id
    with pytest.raises(BookingError):
        accept_invitation(invitation_id, "c", campus_tz=period.campus_tz, now=now, session=session)
    first = accept(session, original, "b", period, now)
    assert first.booking.status == BookingStatus.PENDING_CONFIRMATION
    assert not first.enqueued_notification_ids and not original.participants
    with pytest.raises(BookingError):
        accept(session, original, "b", period, now)
    with pytest.raises(BookingError):
        reject_invitation(invitation_id, "b", "改變心意", campus_tz=period.campus_tz, now=now, session=session)
    command = booking_service.create_from_accepted_invitation
    calls = []

    def record_command(*args, **kwargs):
        calls.append((args[0], kwargs["session"], kwargs["now"]))
        return command(*args, **kwargs)

    monkeypatch.setattr(booking_service, "create_from_accepted_invitation", record_command)
    later = now + timedelta(minutes=5)
    result = accept(session, original, "c", period, later)
    assert calls == [(original.id, session, later)]
    assert result.booking.id == original.id and original.status == BookingStatus.BOOKED
    assert {p.student_id for p in original.participants} == {"b", "c"}
    assert all(i.status == InvitationStatus.ACCEPTED for i in original.invitations)
    assert original.status_updated_at == later
    assert session.scalar(select(WaitlistEntry)) is None
    assert_notifications(session, result, "BOOKING_CONFIRMED", {"a", "b", "c"})
    with pytest.raises(BookingError):
        accept(session, original, "c", period, later)
    assert len(session.scalars(select(NotificationRecord)).all()) == 5


def test_group_waitlist_then_official_cancellation_promotes_once(session, period, now):
    busy = create_booking("r1", period, "b", now=now, session=session).booking
    pending = invite(session, period, now, agree=True).booking
    accept(session, pending, "b", period, now)
    assert session.scalar(select(WaitlistEntry)) is None
    session.commit()
    result = accept(session, pending, "c", period, now)
    assert pending.status == BookingStatus.CANCELLED and "候補" in pending.status_reason
    assert all(i.status == InvitationStatus.ACCEPTED for i in pending.invitations)
    entry = result.waitlist_entry
    assert entry.status == WaitlistStatus.WAITING and entry.requester_id == "a"
    assert {p.student_id for p in entry.participants} == {"b", "c"}
    assert_notifications(session, result, "WAITLIST_JOINED", {"a", "b", "c"})
    assert session.scalars(select(Booking).where(Booking.status == BookingStatus.BOOKED)).one() == busy
    session.commit()
    cancelled = cancel_booking(busy.id, "b", campus_tz=period.campus_tz, now=now, session=session)
    assert len(cancelled.enqueued_notification_ids) == 4
    assert entry.status == WaitlistStatus.PROMOTED
    promoted = session.scalars(select(Booking).where(Booking.status == BookingStatus.BOOKED)).one()
    assert promoted.id != pending.id and promoted.requester_id == "a"
    assert {p.student_id for p in promoted.participants} == {"b", "c"}
    assert promoted.start_time.replace(tzinfo=timezone.utc) == period.start
    assert promoted.end_time.replace(tzinfo=timezone.utc) == period.end
    kinds = session.scalars(select(NotificationRecord.notification_type)).all()
    assert sorted(kinds) == sorted(
        ["INVITATION_SENT"] * 2 + ["WAITLIST_JOINED"] * 3 + ["WAITLIST_PROMOTED"] * 3
        + ["BOOKING_CONFIRMED", "BOOKING_CANCELLED"]
    )


@pytest.mark.parametrize("failure", ["no_consent", "quota", "capacity", "suspended", "disabled", "closed"])
def test_last_acceptance_rechecks_rules_and_persists_failed_application(
    session, period, slot, now, booking_dependencies, failure
):
    booking = invite(session, period, now, agree=failure != "no_consent").booking
    accept(session, booking, "b", period, now)
    if failure in ("quota", "no_consent"):
        create_booking("r1", period, "b", now=now, session=session)
    if failure == "quota":
        create_booking("r2", slot(10, 14), "a", now=now, session=session)
        create_booking("r2", slot(14, 18), "a", now=now, session=session)
    if failure == "capacity":
        session.get(StudyRoom, "r1").capacity = 2
    if failure == "disabled":
        session.get(StudyRoom, "r1").is_active = False
    if failure == "closed":
        booking_dependencies.schedule.return_value = False, "未開放"
    if failure == "suspended":
        booking_dependencies.eligibility.side_effect = None
        booking_dependencies.eligibility.return_value = penalty_service.BookingEligibility(
            eligible=False, current_points=3, active_suspension_end_at=now + timedelta(days=7)
        )
    result = accept(session, booking, "c", period, now)
    session.commit()
    assert booking.status == BookingStatus.CANCELLED and "未成立" in booking.status_reason
    assert all(i.status == InvitationStatus.ACCEPTED for i in booking.invitations)
    assert result.waitlist_entry is None and session.scalar(select(WaitlistEntry)) is None
    assert_notifications(session, result, "BOOKING_CANCELLED", {"a", "b", "c"})


def test_existing_waitlist_entry_does_not_duplicate_or_leave_application_open(session, now, period):
    create_booking("r1", period, "b", now=now, session=session)
    waiting = waitlist_service.join_waitlist(
        "r1", period, "a", agree_to_waitlist=True, now=now, session=session
    ).entry
    pending = invite(session, period, now, keys=["no-b"], agree=True).booking
    result = accept(session, pending, "b", period, now)
    assert pending.status == BookingStatus.CANCELLED and "已加入" in pending.status_reason
    assert session.scalars(select(WaitlistEntry)).one() == waiting
    assert_notifications(session, result, "BOOKING_CANCELLED", {"a", "b"})


def test_rejection_closes_only_unanswered_and_preserves_reason(session, period, now):
    booking = invite(session, period, now).booking
    invitations = replies(booking)
    with pytest.raises(BookingError):
        reject_invitation(invitations["b"].id, "a", "冒用", campus_tz=period.campus_tz, now=now, session=session)
    result = reject_invitation(
        invitations["b"].id, "b", "另有課程", campus_tz=period.campus_tz, now=now, session=session
    )
    assert booking.status == BookingStatus.CANCELLED
    assert invitations["b"].status == InvitationStatus.REJECTED
    assert invitations["b"].reason == "另有課程" and invitations["b"].responded_at == now
    assert invitations["c"].status == InvitationStatus.CLOSED and invitations["c"].responded_at is None
    assert_notifications(session, result, "INVITATION_REJECTED", {"a", "b", "c"})
    with pytest.raises(BookingError):
        accept(session, booking, "c", period, now)
    assert session.scalar(select(WaitlistEntry)) is None


def test_rejection_preserves_earlier_acceptance_and_excludes_deduplicated_id(session, period, now):
    booking = invite(session, period, now).booking
    accept(session, booking, "b", period, now)
    existing = NotificationRecord(
        business_event_key=f"invitation:{booking.id}:rejected", recipient_id="b",
        notification_type="INVITATION_REJECTED", content="已取消",
    )
    session.add(existing)
    session.flush()
    result = reject_invitation(
        replies(booking)["c"].id, "c", "時間衝突", campus_tz=period.campus_tz, now=now, session=session
    )
    session.commit()
    assert booking.status == BookingStatus.CANCELLED
    assert replies(booking)["b"].status == InvitationStatus.ACCEPTED
    assert replies(booking)["c"].status == InvitationStatus.REJECTED
    assert_notifications(session, result, "INVITATION_REJECTED", {"a", "c"})
    assert existing.id not in result.enqueued_notification_ids
    assert len(session.scalars(select(NotificationRecord)).all()) == 5


def test_owner_cancellation_one_second_before_start_never_promotes(session, period, now):
    pending = invite(session, period, now).booking
    accept(session, pending, "b", period, now)
    waiting = WaitlistEntry(room_id="r1", requester_id="b", start_time=period.start, end_time=period.end)
    session.add(waiting)
    with pytest.raises(BookingError):
        cancel_pending_booking(pending.id, "b", now=now, session=session)
    result = cancel_pending_booking(pending.id, "a", now=period.start - timedelta(seconds=1), session=session)
    assert not result.expired and pending.status == BookingStatus.CANCELLED
    assert replies(pending)["b"].status == InvitationStatus.ACCEPTED
    assert replies(pending)["c"].status == InvitationStatus.CLOSED
    assert waiting.status == WaitlistStatus.WAITING and waiting.last_skip_reason is None
    assert_notifications(session, result, "BOOKING_CANCELLED", {"a", "b", "c"})
    with pytest.raises(BookingError):
        cancel_pending_booking(pending.id, "a", now=now, session=session)


@pytest.mark.parametrize("action", ["accept", "reject", "cancel"])
def test_at_start_persist_expiry_instead_of_reply_or_owner_cancellation(session, period, now, action):
    pending = invite(session, period, now).booking
    accept(session, pending, "b", period, now)
    if action == "accept":
        result = accept(session, pending, "c", period, period.start)
    elif action == "reject":
        result = reject_invitation(
            replies(pending)["c"].id, "c", "太晚", campus_tz=period.campus_tz,
            now=period.start, session=session,
        )
    else:
        result = cancel_pending_booking(pending.id, "a", now=period.start, session=session)
    session.commit()
    assert result.expired and "逾期" in pending.status_reason
    assert pending.status == BookingStatus.CANCELLED
    assert replies(pending)["b"].status == InvitationStatus.ACCEPTED
    assert replies(pending)["c"].status == InvitationStatus.CLOSED
    assert replies(pending)["c"].responded_at is None
    assert_notifications(session, result, "BOOKING_CANCELLED", {"a", "b", "c"})
    assert not expire_overdue_pending_bookings(
        booking_ids=[pending.id], now=period.start, session=session
    ).expired_ids
    with pytest.raises(BookingError):
        accept(session, pending, "c", period, period.start)
    assert len(session.scalars(select(NotificationRecord)).all()) == 5


def test_both_expiry_hooks_scope_repeat_and_keep_notification_ids_separate(session, slot, now):
    period = slot(10, 11)
    selected = invite(session, period, now).booking
    same_student = invite(session, period, now).booking
    other_room = invite(session, period, now, room="r2").booking
    unrelated = invite(session, period, now, keys=["no-c"]).booking
    future = invite(session, slot(11, 12), now).booking
    accept(session, selected, "b", period, now)
    queue = WaitlistEntry(room_id="r1", requester_id="b", start_time=period.start, end_time=period.end)
    session.add(queue)
    session.flush()
    scope = dict(room_ids=["r1"], student_db_id="b", now=period.start, session=session)
    ids = [selected.id, other_room.id, unrelated.id, future.id]
    expired = expire_overdue_pending_bookings(booking_ids=ids, **scope)
    assert expired.expired_ids == [selected.id]
    assert_notifications(session, expired, "BOOKING_CANCELLED", {"a", "b", "c"})
    assert all(b.status == BookingStatus.PENDING_CONFIRMATION for b in (
        same_student, other_room, unrelated, future
    ))
    assert queue.status == WaitlistStatus.WAITING
    expired_queue = waitlist_service.expire_overdue_waitlist_entries(waitlist_ids=[queue.id], **scope)
    assert expired_queue.expired_ids == [queue.id]
    assert_notifications(session, expired_queue, "WAITLIST_EXPIRED", {"b"})
    assert set(expired.enqueued_notification_ids).isdisjoint(expired_queue.enqueued_notification_ids)
    for repeated in (
        expire_overdue_pending_bookings(booking_ids=ids, **scope),
        waitlist_service.expire_overdue_waitlist_entries(waitlist_ids=[queue.id], **scope),
    ):
        assert repeated.expired_ids == repeated.enqueued_notification_ids == []


def test_expiry_scope_bounds_empty_sets_and_no_unbounded_scan(session, slot, now):
    entries = [invite(session, slot(h, h + 1), now).booking for h in (8, 9, 10)]
    when = slot(11, 12).start
    for scope in ({}, {"room_ids": []}, {"booking_ids": [], "student_db_id": "a"}, {"start_to": when}):
        assert not expire_overdue_pending_bookings(now=when, session=session, **scope).expired_ids
    result = expire_overdue_pending_bookings(
        start_from=slot(9, 10).start, start_to=slot(10, 11).start,
        now=when, session=session, student_db_id="a",
    )
    assert result.expired_ids == [entries[1].id]
    with pytest.raises(ValueError):
        expire_overdue_pending_bookings(room_ids=["r1"], now=now.replace(tzinfo=None), session=session)


def test_lost_expiry_transition_never_closes_invitations_or_notifies(session, period, now):
    pending = invite(session, period, now).booking

    @event.listens_for(session, "do_orm_execute")
    def lose_transition(state):
        if state.is_update:
            state.statement = state.statement.where(False)

    result = expire_overdue_pending_bookings(room_ids=["r1"], now=period.start, session=session)
    assert not result.expired_ids and not result.enqueued_notification_ids
    assert all(i.status == InvitationStatus.PENDING for i in pending.invitations)
    assert len(session.scalars(select(NotificationRecord)).all()) == 2


@pytest.mark.parametrize("lost_update", [BookingInvitation, Booking])
def test_lost_reply_or_cancellation_rolls_back_group_waitlist(session, period, now, lost_update):
    create_booking("r1", period, "b", now=now, session=session)
    pending = invite(session, period, now, keys=["no-c"], agree=True).booking
    session.commit()

    @event.listens_for(session, "do_orm_execute")
    def lose_transition(state):
        if state.is_update and state.statement.table.name == lost_update.__tablename__:
            state.statement = state.statement.where(False)

    error = BookingError if lost_update is BookingInvitation else RuntimeError
    with pytest.raises(error), session.begin():
        accept(session, pending, "c", period, now)
    assert pending.status == BookingStatus.PENDING_CONFIRMATION
    assert replies(pending)["c"].status == InvitationStatus.PENDING
    assert session.scalar(select(WaitlistEntry)) is None
    assert sorted(session.scalars(select(NotificationRecord.notification_type))) == [
        "BOOKING_CONFIRMED", "INVITATION_SENT",
    ]


@pytest.mark.parametrize("operation", ["invite", "confirm", "waitlist", "expire"])
def test_partial_notification_failure_rolls_back_whole_transaction(
    session, period, now, booking_dependencies, operation
):
    if operation == "waitlist":
        create_booking("r1", period, "b", now=now, session=session)
    if operation != "invite":
        pending = invite(session, period, now, agree=True).booking
        accept(session, pending, "b", period, now)
    before = len(session.scalars(select(NotificationRecord)).all())
    session.commit()
    enqueue = booking_dependencies.enqueue.side_effect

    def fail_next(payload, *, session):
        if payload.recipient_id == "c":
            raise RuntimeError("enqueue failed")
        return enqueue(payload, session=session)

    booking_dependencies.enqueue.side_effect = fail_next
    with pytest.raises(RuntimeError, match="enqueue failed"), session.begin():
        if operation == "invite":
            invite(session, period, now)
        elif operation == "expire":
            expire_overdue_pending_bookings(room_ids=["r1"], now=period.start, session=session)
        else:
            accept(session, pending, "c", period, now)
    assert len(session.scalars(select(NotificationRecord)).all()) == before
    assert session.scalar(select(WaitlistEntry)) is None
    assert session.scalar(select(BookingParticipant)) is None
    if operation == "invite":
        assert session.scalar(select(Booking)) is None
    else:
        assert pending.status == BookingStatus.PENDING_CONFIRMATION
        assert replies(pending)["b"].status == InvitationStatus.ACCEPTED
        assert replies(pending)["c"].status == InvitationStatus.PENDING
