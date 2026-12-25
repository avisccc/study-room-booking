"""A02 / A05 / A06 測試共用資料。只有明確要求 booking_dependencies 的測試使用替身。"""

import os
import re
import sys
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    Booking, BookingParticipant, LibrarianAccount, NotificationRecord, RoomOpenSchedule, Student, StudyRoom,
    VirtualDevice,
)
from app.services import auth_service, booking_lifecycle_service as lifecycle
from app.services import notification_service, penalty_service, room_service
from app.services.time_slot import TimeSlot
from app.time_utils import FixedClock


def pytest_addoption(parser):
    parser.addoption(
        "--system-postgres", action="store_true",
        help="使用 system 的整合測試改在 WATERFALL_TEST_POSTGRES_URL 指定的 PostgreSQL 執行",
    )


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


@pytest.fixture
def booking_dependencies(monkeypatch):
    def get_room(room_id, *, session):
        return session.get(StudyRoom, room_id)

    def eligibility(student_db_id, *, now, session):
        suspended = student_db_id == "c"
        return penalty_service.BookingEligibility(
            eligible=not suspended, current_points=3 if suspended else 0, active_suspension_end_at=None
        )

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
        # 預設執行真正的範圍補算，並保留呼叫紀錄供測試核對 ID。
        reconcile=replace(lifecycle, "reconcile_bookings_in_scope", side_effect=lifecycle.reconcile_bookings_in_scope),
        dispatch=replace(notification_service, "dispatch_notifications", return_value=[]),
    )


class PlanBrowser:
    """已取得 CSRF token 的瀏覽器。call 可用 token 參數模擬缺少或竄改。"""

    def __init__(self, client, token):
        self.client, self.token = client, token
        self.get = client.get

    def call(self, method, path, json=None, *, token="valid"):
        headers = {} if token is None else {"X-CSRFToken": self.token if token == "valid" else token}
        return self.client.open(path, method=method, json={} if json is None else json, headers=headers)

    def post(self, path, json=None, **kwargs):
        return self.call("POST", path, json, **kwargs)


class PlanSystem:
    """test-plan.md 系統測試：真實登入、CSRF 與全部業務服務，只控制時間。"""

    password = "test-pw"

    def __init__(self, app, slot):
        self.app, self.slot = app, slot

    def at(self, hour, minutes=0, seconds=0):
        """將系統時間設為台北 2026-12-24 的指定時刻。"""
        moment = self.slot(hour, hour + 1).start + timedelta(minutes=minutes, seconds=seconds)
        self.app.config["CLOCK"] = FixedClock(moment)
        return moment

    def anonymous(self):
        client = self.app.test_client()
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
        return PlanBrowser(client, token)

    def sign_in(self, browser, actor, **changes):
        librarian = actor == "lib"
        return browser.client.post("/login", data={
            "csrf_token": browser.token, "role": "LIBRARIAN" if librarian else "STUDENT",
            "account": "librarian" if librarian else f"no-{actor}", "password": self.password, **changes,
        })

    def login(self, actor):
        browser = self.anonymous()
        assert self.sign_in(browser, actor).status_code == 302
        return browser

    def book(self, key, hours, *, actor="a", room="r1", members=(), **fields):
        """直接建立前置資料，不經過預約規則。"""
        period = self.slot(*hours)
        with self.app.app_context():
            db.session.add(Booking(
                id=key, room_id=room, requester_id=actor, start_time=period.start, end_time=period.end,
                participants=[BookingParticipant(student_id=m) for m in members], **fields,
            ))
            db.session.commit()

    def add(self, *records):
        with self.app.app_context():
            db.session.add_all(records)
            db.session.commit()

    def rows(self, model, **filters):
        """時刻一律為不含時區的 UTC，兩種資料庫可用相同方式比對。"""
        def plain(value):
            if isinstance(value, datetime) and value.tzinfo:
                return value.astimezone(timezone.utc).replace(tzinfo=None)
            return value

        with self.app.app_context():
            return [
                {c.name: plain(getattr(row, c.name)) for c in model.__table__.columns}
                for row in db.session.scalars(select(model).filter_by(**filters))
            ]

    def snapshot(self):
        """登入紀錄以外的全部資料，用來確認被拒絕的操作沒有留下任何更新。"""
        with self.app.app_context():
            return {
                table.name: sorted(map(repr, db.session.execute(select(table)).all()))
                for table in db.metadata.sorted_tables if table.name != "user_sessions"
            }


@pytest.fixture
def system(app, slot, monkeypatch, request):
    # 館員端路由未注入時鐘，改由各服務模組取用與學生端相同的測試時間。
    class ControlledDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return app.config["CLOCK"].now().astimezone(tz)

    for module in (lifecycle, notification_service, penalty_service, room_service):
        monkeypatch.setattr(module, "datetime", ControlledDateTime)
    app.config["MOCK_MAIL_FORCE_FAIL"] = False
    plan = PlanSystem(app, slot)
    plan.at(6)
    with app.app_context():
        password_hash = generate_password_hash(plan.password)
        for key in ("d", "e"):
            db.session.add(Student(
                id=key, student_id=f"no-{key}", name=f"{key}同學", email=f"{key}@example.test", password_hash="",
            ))
        db.session.flush()
        for student in db.session.scalars(select(Student)):
            student.password_hash = password_hash
        db.session.add(LibrarianAccount(id="lib", username="librarian", password_hash=password_hash))
        for key in ("r1", "r2"):
            db.session.add(VirtualDevice(id=f"dev-{key}", room_id=key, name="門禁"))
        db.session.commit()
    if request.config.getoption("--system-postgres"):
        _move_to_postgres(plan, request.getfixturevalue("postgres"), monkeypatch)
    return plan


def _move_to_postgres(system, postgres, monkeypatch):
    with system.app.app_context():
        tables = db.metadata.sorted_tables
        copied = {t: [dict(row._mapping) for row in db.session.execute(select(t))] for t in tables}
        db.session.remove()
        monkeypatch.setitem(db.engines, None, postgres)
    with postgres.begin() as connection:
        for table in reversed(tables):
            connection.execute(table.delete())
        for table, rows in copied.items():
            for row in rows:  # SQLite 將 UTC 時刻讀回為 naive。
                connection.execute(table.insert().values({
                    k: v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) else v for k, v in row.items()
                }))


@pytest.fixture
def postgres_system(system, postgres, monkeypatch, request):
    """與 system 相同的資料與操作方式，資料庫固定使用隔離的 PostgreSQL。"""
    if not request.config.getoption("--system-postgres"):
        _move_to_postgres(system, postgres, monkeypatch)
    return system
