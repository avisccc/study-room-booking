from datetime import timedelta, timezone

import pytest
from sqlalchemy import event, select

from app.models import (
    Booking,
    BookingInvitation,
    BookingStatus,
    InvitationStatus,
    NotificationRecord,
    StudyRoom,
    WaitlistEntry,
    WaitlistParticipant,
    WaitlistStatus,
)
from app.services.booking_service import cancel_booking, create_booking, modify_booking
from app.services.waitlist_service import (
    WaitlistError,
    expire_overdue_waitlist_entries,
    join_waitlist,
    withdraw_waitlist,
)


@pytest.fixture
def session(booking_session, booking_dependencies):
    return booking_session


def sqlite_utc(value):
    """僅用於本測試記憶體 SQLite 讀回的 UTC 欄位。"""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def join(session, period, now, *, room="r1", owner="a", consent=True, source=None):
    return join_waitlist(
        room, period, owner, agree_to_waitlist=consent, application_id=source,
        now=now, session=session,
    )


def queued(session, period, now, *, room="r1", owner="a", members=()):
    entry = WaitlistEntry(
        room_id=room, requester_id=owner, start_time=period.start, end_time=period.end,
        created_at=now, status_changed_at=now,
        participants=[WaitlistParticipant(student_id=key) for key in members],
    )
    session.add(entry)
    session.flush()
    return entry


def application(session, period):
    source = Booking(
        room_id="r1", requester_id="a", start_time=period.start, end_time=period.end,
        status=BookingStatus.PENDING_CONFIRMATION, agree_to_waitlist=True,
        invitations=[
            BookingInvitation(invitee_id=key, status=InvitationStatus.ACCEPTED) for key in ("b", "c")
        ],
    )
    session.add(source)
    session.flush()
    return source


def notices(session, kind):
    return session.scalars(
        select(NotificationRecord).where(NotificationRecord.notification_type == kind)
    ).all()


@pytest.mark.parametrize("status", [BookingStatus.BOOKED, BookingStatus.CHECKED_IN])
def test_positive_overlap_keeps_entire_slot_and_does_not_occupy(session, slot, now, status):
    busy = create_booking("r1", slot(10, 11), "b", now=now, session=session).booking
    busy.status = status
    period = slot(10, 13)
    result = join(session, period, now)
    entry = result.entry
    assert entry.status == WaitlistStatus.WAITING and entry.requester_id == "a"
    assert entry.start_time == period.start and entry.end_time == period.end
    assert entry.created_at == entry.status_changed_at == now
    assert not entry.participants and not result.enqueued_notification_ids
    assert not notices(session, "WAITLIST_JOINED")
    create_booking("r1", slot(11, 13), "a", now=now, session=session)


@pytest.mark.parametrize("reason", [
    "declined", "adjacent", "other_room", "disabled", "closed", "started", "pending", "cancelled",
])
def test_join_requires_consent_valid_slot_and_active_overlap(
    session, slot, now, booking_dependencies, reason
):
    busy = create_booking("r1", slot(9, 12), "b", now=now, session=session).booking
    if reason == "disabled":
        session.get(StudyRoom, "r1").is_active = False
    if reason == "closed":
        booking_dependencies.schedule.return_value = False, "未完整開放"
    if reason == "pending":
        busy.status = BookingStatus.PENDING_CONFIRMATION
    if reason == "cancelled":
        busy.status = BookingStatus.CANCELLED
    period = slot(12, 13) if reason == "adjacent" else slot(11, 13)
    with pytest.raises(WaitlistError):
        join(session, period, period.start if reason == "started" else now,
             room="r2" if reason == "other_room" else "r1", consent=reason != "declined")
    assert session.scalar(select(WaitlistEntry)) is None


def test_duplicate_key_and_withdrawal_keep_history(session, slot, now):
    period = slot(10, 12)
    create_booking("r1", period, "b", now=now, session=session)
    entry = join(session, period, now).entry
    with pytest.raises(WaitlistError, match="已加入"):
        join(session, period, now)
    join(session, slot(10, 11), now)
    with pytest.raises(WaitlistError):
        withdraw_waitlist(entry.id, "b", now=now, session=session)
    later = now + timedelta(minutes=10)
    result = withdraw_waitlist(entry.id, "a", now=later, session=session)
    assert result.entry.status == WaitlistStatus.WITHDRAWN
    assert entry.status_changed_at == later and sqlite_utc(entry.created_at) == now
    assert not result.enqueued_notification_ids
    with pytest.raises(WaitlistError):
        withdraw_waitlist(entry.id, "a", now=later, session=session)
    replacement = join(session, period, later).entry
    assert replacement.id != entry.id
    assert session.get(WaitlistEntry, entry.id).status == WaitlistStatus.WITHDRAWN


@pytest.mark.parametrize("reason", [
    "pending", "rejected", "closed", "empty", "declined", "wrong_owner", "other_time",
    "not_pending", "capacity", "quota",
])
def test_group_join_requires_matching_accepted_source_and_only_room_conflict(
    session, slot, now, reason
):
    period = slot(10, 12)
    create_booking("r1", period, "b", now=now, session=session)
    source = application(session, period)
    if reason in ("pending", "rejected", "closed"):
        source.invitations[0].status = InvitationStatus[reason.upper()]
    elif reason == "empty":
        source.invitations.clear()
    elif reason == "declined":
        source.agree_to_waitlist = False
    elif reason == "wrong_owner":
        source.requester_id = "b"
    elif reason == "other_time":
        source.start_time = slot(9, 12).start
    elif reason == "not_pending":
        source.status = BookingStatus.CANCELLED
    elif reason == "capacity":
        session.get(StudyRoom, "r1").capacity = 2
    elif reason == "quota":
        create_booking("r2", slot(10, 14), "a", now=now, session=session)
        create_booking("r2", slot(14, 18), "a", now=now, session=session)
    with pytest.raises(WaitlistError):
        join(session, period, now, source=source.id)
    assert session.scalar(select(WaitlistEntry)) is None
    assert not notices(session, "WAITLIST_JOINED")


def test_group_members_and_notifications_survive_promotion(session, slot, now):
    period = slot(10, 12)
    busy = create_booking("r1", period, "b", now=now, session=session).booking
    source = application(session, period)
    result = join(session, period, now, source=source.id)
    assert {p.student_id for p in result.entry.participants} == {"b", "c"}
    joined = notices(session, "WAITLIST_JOINED")
    assert {r.id for r in joined} == set(result.enqueued_notification_ids)
    assert {r.recipient_id for r in joined} == {"a", "b", "c"}
    # 模擬 A04 在同一交易結案，A03 不修改邀請。
    source.status = BookingStatus.CANCELLED
    cancelled = cancel_booking(busy.id, "b", campus_tz=period.campus_tz, now=now, session=session)
    assert result.entry.status == WaitlistStatus.PROMOTED
    booked = session.scalars(select(Booking).where(Booking.status == BookingStatus.BOOKED)).one()
    assert booked.requester_id == "a" and {p.student_id for p in booked.participants} == {"b", "c"}
    promoted = notices(session, "WAITLIST_PROMOTED")
    assert len(promoted) == 3 and {r.recipient_id for r in promoted} == {"a", "b", "c"}
    assert len(cancelled.enqueued_notification_ids) == 4
    assert len(notices(session, "BOOKING_CONFIRMED")) == 1
    with pytest.raises(WaitlistError):
        withdraw_waitlist(result.entry.id, "a", now=now, session=session)


def test_expiry_intersects_scope_includes_participants_and_is_idempotent(session, slot, now):
    due = slot(10, 11)
    first = queued(session, due, now, members=("b", "c"))
    other_room = queued(session, due, now, room="r2", members=("b",))
    unrelated = queued(session, due, now, owner="c")
    not_selected = queued(session, slot(9, 10), now, owner="b")
    future = queued(session, slot(11, 12), now, owner="b")
    scope = dict(
        room_ids=["r1"], student_db_id="b",
        waitlist_ids=[first.id, other_room.id, unrelated.id, future.id],
        now=due.start, session=session,
    )
    result = expire_overdue_waitlist_entries(**scope)
    assert result.expired_ids == [first.id]
    assert first.status == WaitlistStatus.EXPIRED
    assert first.status_changed_at == due.start and sqlite_utc(first.created_at) == now
    assert all(e.status == WaitlistStatus.WAITING for e in (other_room, unrelated, not_selected, future))
    sent = notices(session, "WAITLIST_EXPIRED")
    assert {r.recipient_id for r in sent} == {"a", "b", "c"}
    assert {r.id for r in sent} == set(result.enqueued_notification_ids)
    repeated = expire_overdue_waitlist_entries(**scope)
    assert repeated.expired_ids == repeated.enqueued_notification_ids == []
    assert len(notices(session, "WAITLIST_EXPIRED")) == 3
    assert session.scalar(select(Booking)) is None


def test_expiry_half_open_range_empty_filters_and_no_unbounded_scan(session, slot, now):
    entries = [queued(session, slot(h, h + 1), now) for h in (8, 9, 10)]
    for scope in ({}, {"start_to": slot(11, 12).start}, {"room_ids": []},
                  {"waitlist_ids": [], "student_db_id": "a"}):
        result = expire_overdue_waitlist_entries(**scope, now=slot(11, 12).start, session=session)
        assert not result.expired_ids
    result = expire_overdue_waitlist_entries(
        start_from=slot(9, 10).start, start_to=slot(10, 11).start,
        now=slot(11, 12).start, session=session,
    )
    assert result.expired_ids == [entries[1].id]
    result = expire_overdue_waitlist_entries(
        start_from=slot(10, 11).start, now=slot(11, 12).start, session=session
    )
    assert result.expired_ids == [entries[2].id]
    with pytest.raises(ValueError):
        expire_overdue_waitlist_entries(room_ids=["r1"], now=now.replace(tzinfo=None), session=session)


def test_lost_expiry_update_cannot_notify(session, slot, now):
    period = slot(9, 10)
    queued(session, period, now)

    @event.listens_for(session, "do_orm_execute")
    def simulate_lost_transition(state):
        if state.is_update:
            state.statement = state.statement.where(False)

    result = expire_overdue_waitlist_entries(student_db_id="a", now=period.start, session=session)
    assert not result.expired_ids and not result.enqueued_notification_ids
    assert not notices(session, "WAITLIST_EXPIRED")


def test_expiry_notification_failure_rolls_back_whole_operation(
    session, slot, now, booking_dependencies
):
    period = slot(9, 10)
    entry = queued(session, period, now, members=("b",))
    session.commit()
    enqueue = booking_dependencies.enqueue.side_effect

    def fail_second(payload, *, session):
        if payload.recipient_id == "b":
            raise RuntimeError("enqueue failed")
        return enqueue(payload, session=session)

    booking_dependencies.enqueue.side_effect = fail_second
    with pytest.raises(RuntimeError, match="enqueue failed"), session.begin():
        expire_overdue_waitlist_entries(room_ids=["r1"], now=period.start, session=session)
    assert entry.status == WaitlistStatus.WAITING
    assert not notices(session, "WAITLIST_EXPIRED")


def test_withdraw_at_start_expires_only_owned_record(session, slot, now):
    period = slot(9, 10)
    entry = queued(session, period, now)
    with pytest.raises(WaitlistError):
        withdraw_waitlist(entry.id, "b", now=period.start, session=session)
    assert entry.status == WaitlistStatus.WAITING
    result = withdraw_waitlist(entry.id, "a", now=period.start, session=session)
    assert result.entry.status == WaitlistStatus.EXPIRED
    assert result.enqueued_notification_ids == (notices(session, "WAITLIST_EXPIRED")[0].id,)


def test_fifo_all_room_entries_recheck_new_occupancy_and_retry_later(session, slot, now):
    period = slot(10, 14)
    busy = create_booking("r1", period, "b", now=now, session=session).booking
    # 故意讓資料寫入順序與加入時間不同。
    later = now + timedelta(minutes=2)
    second = queued(session, slot(11, 13), later)
    first = queued(session, slot(10, 12), now)
    third = queued(session, slot(13, 14), later + timedelta(seconds=1))
    outside = queued(session, slot(17, 18), later + timedelta(seconds=2))
    other_room = queued(session, slot(10, 12), now, room="r2")
    when = now + timedelta(minutes=30)
    cancel_booking(busy.id, "b", campus_tz=period.campus_tz, now=when, session=session)
    assert all(e.status == WaitlistStatus.PROMOTED for e in (first, third, outside))
    assert second.status == WaitlistStatus.WAITING and second.last_skip_reason
    assert sqlite_utc(second.status_changed_at) == sqlite_utc(second.created_at) == later
    assert other_room.status == WaitlistStatus.WAITING and other_room.last_skip_reason is None
    winner = session.scalar(select(Booking).where(
        Booking.requester_id == "a", Booking.start_time == period.start
    ))
    cancel_booking(winner.id, "a", campus_tz=period.campus_tz, now=when, session=session)
    assert second.status == WaitlistStatus.PROMOTED and second.status_changed_at == when
    assert len(notices(session, "WAITLIST_PROMOTED")) == 4


def test_skip_expired_suspended_over_quota_and_partial_conflict(session, slot, now):
    period = slot(10, 14)
    busy = create_booking("r1", period, "b", now=now, session=session).booking
    create_booking("r1", slot(14, 15), "b", now=now, session=session)
    create_booking("r2", slot(8, 12), "a", now=now, session=session)
    create_booking("r2", slot(12, 16), "a", now=now, session=session)
    due = queued(session, slot(7, 8), now, members=("c",))
    suspended = queued(session, slot(10, 11), now, owner="c")
    full = queued(session, slot(11, 12), now)
    partial = queued(session, slot(13, 15), now, owner="b")
    valid = queued(session, slot(10, 13), now + timedelta(minutes=1), owner="b")
    when = slot(7, 8).start
    result = cancel_booking(busy.id, "b", campus_tz=period.campus_tz, now=when, session=session)
    assert due.status == WaitlistStatus.EXPIRED
    for entry in (suspended, full, partial):
        assert entry.status == WaitlistStatus.WAITING and sqlite_utc(entry.status_changed_at) == now
        assert entry.last_skip_reason
    assert valid.status == WaitlistStatus.PROMOTED
    assert len(result.enqueued_notification_ids) == 4
    assert len(notices(session, "WAITLIST_EXPIRED")) == 2
    assert len(notices(session, "WAITLIST_PROMOTED")) == 1


def test_modification_does_not_trigger_promotion(session, slot, now):
    period = slot(10, 12)
    busy = create_booking("r1", period, "b", now=now, session=session).booking
    entry = join(session, period, now).entry
    modify_booking(busy.id, "b", "r2", period, now=now, session=session)
    assert entry.status == WaitlistStatus.WAITING and entry.last_skip_reason is None
    assert not notices(session, "WAITLIST_PROMOTED")
