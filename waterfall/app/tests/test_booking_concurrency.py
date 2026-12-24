"""NFR-08。僅將 WATERFALL_TEST_POSTGRES_URL 設為已確認隔離的瀑布組測試庫。

使用獨立連線及本次測試專屬的 schema，不讀取應用程式的 DATABASE_URL。
"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.extensions import db
from app.models import (
    Booking, BookingStatus, InvitationStatus, NotificationRecord, VirtualDevice, WaitlistEntry, WaitlistStatus,
)
from app.services.availability_policy import Violation
from app.services.booking_lifecycle_service import (
    ReconcileScope, complete_booking_early, reconcile_bookings_in_scope,
)
from app.services.booking_service import BookingError, activate_devices, cancel_booking, create_booking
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


def _track_device_locks(session, action):
    locks = []

    @event.listens_for(session.connection(), "after_cursor_execute")
    def trace_lock(conn, cursor, statement, params, context, many):
        # 補算也會查詢待確認預約，未選到列的查詢不持有該預約的列鎖。
        if not cursor.rowcount:
            return
        sql = " ".join(statement.split())
        if "FOR UPDATE" in sql and ".virtual_devices " in sql:
            assert ".virtual_devices.name ASC," in sql and ".virtual_devices.id ASC" in sql
            locks.append("devices")
        elif "FOR UPDATE" in sql and ".bookings " in sql:
            locks.append("booking")
        elif action == "expiry" and sql.startswith("UPDATE ") and ".bookings SET " in sql:
            locks.append("booking")

    return locks


@pytest.mark.parametrize("first,second,expected", [
    ("activate", "activate", "unchanged"),
    ("activate", "early", "closed"), ("early", "activate", "denied"),
    ("activate", "expiry", "closed"), ("expiry", "activate", "denied"),
])
def test_device_operations_lock_booking_before_devices(
    postgres, app, monkeypatch, slot, first, second, expected
):
    period = slot(10, 12)
    scope = ReconcileScope(booking_ids=("mine",), waitlist_ids=())
    with app.app_context():
        # 使用與路由相同的 Flask-SQLAlchemy Session，兩個 context 各自取連線。
        monkeypatch.setitem(db.engines, None, postgres)
    with Session(postgres) as session, session.begin():
        session.add(Booking(
            id="mine", requester_id="a", room_id="r1", status=BookingStatus.CHECKED_IN,
            checked_in_at=period.start, start_time=period.start, end_time=period.end,
        ))
        for key in ("b", "a"):
            session.add(VirtualDevice(
                id=key, room_id="r1", name="燈", is_activated=first != "activate",
            ))

    def operate(session, action, now):
        locks = _track_device_locks(session, action)
        if action == "early":
            complete_booking_early("mine", now=period.end - timedelta(seconds=1), session=session)
        elif action == "expiry":
            result = reconcile_bookings_in_scope(scope, now=period.end, session=session)
            assert result.completed_ids == ["mine"]
        else:
            reconcile_bookings_in_scope(scope, now=now, session=session)
            try:
                changed = activate_devices("mine", "a", now=now, session=session).changed
            except BookingError:
                assert locks == ["booking"]
                return "denied"
            assert locks == ["booking", "devices"]
            return "activated" if changed else "unchanged"
        assert locks == ["booking", "devices"]
        return "closed"

    waiting = Queue()

    def contender():
        with app.app_context(), db.session.begin():
            session = db.session()
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            # 保留首筆交易提交前的 ORM 物件，確認取得鎖後會重讀狀態。
            cached = session.scalars(select(VirtualDevice)).all()
            assert len(cached) == 2
            waiting.put(session.scalar(select(func.pg_backend_pid())))
            return operate(session, second, period.start + timedelta(minutes=1))

    with ThreadPoolExecutor(max_workers=1) as pool:
        with app.app_context(), db.session.begin():
            session = db.session()
            result = operate(session, first, period.start)
            assert result == ("activated" if first == "activate" else "closed")
            future = pool.submit(contender)
            pid = waiting.get(timeout=10)
            deadline = monotonic() + 5
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not session.scalar(blocked, {"pid": pid}):
                if future.done():
                    pytest.fail(f"第二筆操作未等待預約鎖：{future.result()}")
                assert monotonic() < deadline, "第二筆交易未進入鎖等待"
                sleep(0.01)
        assert future.result(timeout=10) == expected

    duplicate = first == second
    early = "early" in (first, second)
    with Session(postgres) as session:
        booking = session.get(Booking, "mine")
        assert booking.status == (BookingStatus.CHECKED_IN if duplicate else BookingStatus.COMPLETED)
        for device in session.scalars(select(VirtualDevice)):
            assert device.is_activated == duplicate
            assert device.last_control_action == ("ACTIVATE" if duplicate else "DEACTIVATE")
            if duplicate:
                assert device.trigger_reason == "REQUESTER_ACTIVATION"
                assert device.updated_at == period.start
            else:
                assert ("提前結束" if early else "已達結束時間") in device.trigger_reason
                assert device.updated_at == (period.end - timedelta(seconds=1) if early else period.end)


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
