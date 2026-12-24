"""NFR-08。僅將 WATERFALL_TEST_POSTGRES_URL 設為已確認隔離的瀑布組測試庫。

使用獨立連線及本次測試專屬的 schema，不讀取應用程式的 DATABASE_URL。
"""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.extensions import db
from app.models import (
    Booking, BookingStatus, InvitationStatus, NotificationRecord, WaitlistEntry, WaitlistStatus,
)
from app.services.availability_policy import Violation
from app.services.booking_service import BookingError, cancel_booking, create_booking
from app.services.invitation_service import accept_invitation, create_pending_booking
from app.services.waitlist_service import WaitlistError, join_waitlist


@pytest.fixture
def postgres(seed_booking_data):
    raw = os.environ.get("WATERFALL_TEST_POSTGRES_URL")
    if not raw:
        pytest.skip("未指定隔離的 WATERFALL_TEST_POSTGRES_URL")
    url = make_url(raw)
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        pytest.fail("並行測試需要 PostgreSQL")
    schema = f"test_booking_{uuid4().hex}"
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        execution_options={"schema_translate_map": {None: schema}},
        hide_parameters=True,
    )
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
            db.metadata.create_all(connection, checkfirst=False)
        try:
            with Session(engine) as session, session.begin():
                seed_booking_data(session)
            yield engine
        finally:
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        engine.dispose()


@pytest.mark.parametrize("limit", [
    Violation.ROOM_CONFLICT, Violation.DAILY_LIMIT, Violation.BOOKING_LIMIT,
])
def test_two_requests_compete_for_one_remaining_booking(
    postgres, booking_dependencies, now, slot, limit
):
    requests = [("r1", "a"), ("r1", "b")] if limit == Violation.ROOM_CONFLICT else [
        ("r1", "a"), ("r2", "a")
    ]
    existing = []
    if limit == Violation.DAILY_LIMIT:
        existing = [slot(11, 15), slot(15, 18)]
    elif limit == Violation.BOOKING_LIMIT:
        existing = [slot(day * 24, day * 24 + 1) for day in range(1, 10)]
    with Session(postgres) as session, session.begin():
        for period in existing:
            session.add(Booking(
                requester_id="a", room_id="r3", start_time=period.start, end_time=period.end,
                status=BookingStatus.BOOKED,
            ))

    ready = Barrier(2, timeout=30)

    def attempt(request):
        room, actor = request
        with Session(postgres) as session, session.begin():
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pid = session.scalar(select(func.pg_backend_pid()))
            ready.wait()
            try:
                result = create_booking(room, slot(10, 11), actor, now=now, session=session)
            except BookingError as exc:
                assert exc.availability.violations == {limit}
                return pid, None
            return pid, result.booking.id

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, requests))
    assert len({pid for pid, _ in results}) == 2
    winners = [key for _, key in results if key is not None]
    assert len(winners) == 1
    with Session(postgres) as session:
        assert session.scalar(select(func.count()).select_from(Booking)) == len(existing) + 1
        winner = session.get(Booking, winners[0])
        assert winner.status == BookingStatus.BOOKED
        notice = session.scalars(select(NotificationRecord)).one()
        assert notice.recipient_id == winner.requester_id
        assert winner.id in notice.business_event_key


@pytest.mark.parametrize("operation", ["join", "cancel"])
def test_concurrent_waitlist_requests_only_one_wins(
    postgres, booking_dependencies, now, slot, operation
):
    period = slot(10, 12)
    with Session(postgres) as session, session.begin():
        booking_id = create_booking("r1", period, "a", now=now, session=session).booking.id
        if operation == "cancel":
            join_waitlist("r1", period, "b", agree_to_waitlist=True, now=now, session=session)
    ready = Barrier(2, timeout=30)

    def attempt():
        with Session(postgres) as session, session.begin():
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pid = session.scalar(select(func.pg_backend_pid()))
            ready.wait()
            if operation == "join":
                try:
                    join_waitlist("r1", period, "b", agree_to_waitlist=True, now=now, session=session)
                except WaitlistError as exc:
                    assert "已加入" in str(exc)
                    return pid, False
            else:
                try:
                    cancel_booking(booking_id, "a", campus_tz=period.campus_tz, now=now, session=session)
                except BookingError:
                    return pid, False
            return pid, True

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        results = [future.result() for future in futures]
    assert len({pid for pid, _ in results}) == 2
    assert sum(success for _, success in results) == 1
    with Session(postgres) as session:
        entry = session.scalars(select(WaitlistEntry)).one()
        active = session.scalars(select(Booking).where(Booking.status == BookingStatus.BOOKED)).one()
        kinds = session.scalars(select(NotificationRecord.notification_type)).all()
        if operation == "join":
            assert entry.status == WaitlistStatus.WAITING and active.id == booking_id
            assert kinds == ["BOOKING_CONFIRMED"]
        else:
            assert entry.status == WaitlistStatus.PROMOTED and active.requester_id == "b"
            assert session.get(Booking, booking_id).status == BookingStatus.CANCELLED
            assert sorted(kinds) == ["BOOKING_CANCELLED", "BOOKING_CONFIRMED", "WAITLIST_PROMOTED"]


@pytest.mark.parametrize("conflict", [False, True])
def test_last_two_invitees_reply_concurrently_once(postgres, booking_dependencies, now, slot, conflict):
    period = slot(10, 12)
    with Session(postgres) as session, session.begin():
        if conflict:
            create_booking("r1", period, "b", now=now, session=session)
        pending = create_pending_booking(
            "r1", period, "a", ["no-b", "c@example.test"],
            agree_to_waitlist=True, now=now, session=session,
        ).booking
        booking_id = pending.id
        replies = [(i.id, i.invitee_id) for i in pending.invitations]

    ready = Barrier(2, timeout=30)

    def accept(reply):
        invitation_id, actor = reply
        with Session(postgres) as session, session.begin():
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            pid = session.scalar(select(func.pg_backend_pid()))
            ready.wait()
            result = accept_invitation(
                invitation_id, actor, campus_tz=period.campus_tz, now=now, session=session
            )
            return pid, len(result.enqueued_notification_ids)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, replies))
    assert len({pid for pid, _ in results}) == 2
    assert sorted(count for _, count in results) == [0, 3]
    with Session(postgres) as session:
        original = session.get(Booking, booking_id)
        assert all(i.status == InvitationStatus.ACCEPTED for i in original.invitations)
        assert session.scalar(select(func.count()).select_from(Booking)) == (2 if conflict else 1)
        if conflict:
            assert original.status == BookingStatus.CANCELLED
            entry = session.scalars(select(WaitlistEntry)).one()
            assert entry.status == WaitlistStatus.WAITING
            assert {p.student_id for p in entry.participants} == {"b", "c"}
            expected = "WAITLIST_JOINED"
        else:
            assert original.status == BookingStatus.BOOKED
            assert {p.student_id for p in original.participants} == {"b", "c"}
            assert session.scalar(select(WaitlistEntry)) is None
            expected = "BOOKING_CONFIRMED"
        recipients = session.scalars(
            select(NotificationRecord.recipient_id).where(NotificationRecord.notification_type == expected)
        ).all()
        assert sorted(recipients) == ["a", "b", "c"]
        assert session.scalar(select(func.count()).select_from(NotificationRecord)) == (6 if conflict else 5)
