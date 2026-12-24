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
from app.models import Booking, BookingStatus, NotificationRecord
from app.services.availability_policy import Violation
from app.services.booking_service import BookingError, create_booking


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
