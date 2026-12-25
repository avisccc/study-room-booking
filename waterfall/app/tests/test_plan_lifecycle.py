"""test-plan.md 報到、點數與通知（6.3）的補充測試。預期結果以 SRS v1.1 為準。"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import (
    Booking, BookingStatus, LibrarianAuditLog, NotificationRecord, NotificationStatus, PenaltyPointItem,
    PointAdjustmentLog, SuspensionRecord, VirtualDevice,
)
from app.services.notification_service import MockMailTransport

BOOK = "/student/api/bookings"
QUERY = "/api/librarian/bookings"
ADJUST = "/api/librarian/penalties/a/adjust"
RETRY = "/api/librarian/notifications/retry"
DATA = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}


def look_up(lib, **params):
    response = lib.get(QUERY, query_string={"date": "2026-12-24", "room_id": "r1", **params})
    assert response.status_code == 200
    return {b["id"]: b["status"] for b in response.json["bookings"]}


@pytest.mark.parametrize("offset, allowed", [
    ((-1, 59), False), ((0, 0), True), ((5, 0), True), ((10, 0), True), ((10, 1), False),
])
def test_ci01_check_in_window_and_only_once(system, offset, allowed):
    """CI-01（FR-32）：開始前 1 秒、恰好開始、+5 分、恰好 +10 分、+10 分 1 秒。"""
    system.book("mine", (10, 12), members=["b"])
    lib = system.login("lib")
    now = system.at(10, *offset)
    response = lib.post(QUERY + "/mine/check-in")
    booking, = system.rows(Booking)
    if not allowed:
        assert response.status_code == 409 and booking["checked_in_at"] is None
        assert booking["status"] == (BookingStatus.NO_SHOW if offset[0] >= 10 else BookingStatus.BOOKED)
        assert system.rows(LibrarianAuditLog) == []
        return
    assert response.status_code == 200 and booking["status"] == BookingStatus.CHECKED_IN
    assert booking["checked_in_at"] == now.replace(tzinfo=None)
    before = system.snapshot()
    assert lib.post(QUERY + "/mine/check-in").status_code == 409
    assert system.snapshot() == before


@pytest.mark.parametrize("early", [True, False])
def test_ci02_finish_once_and_devices_stay_off(system, early):
    """CI-02（FR-34）：館員提前結束，或結束時間到後由館員查詢觸發。"""
    system.book("mine", (10, 12))
    student, lib = system.login("a"), system.login("lib")
    system.at(10)
    assert lib.post(QUERY + "/mine/check-in").status_code == 200
    activate = BOOK + "/mine/devices/activate"
    assert student.post(activate).status_code == 200
    assert system.rows(VirtualDevice, id="dev-r1")[0]["is_activated"]

    now = system.at(11) if early else system.at(12)
    if early:
        assert lib.post(QUERY + "/mine/complete-early").status_code == 200
    assert look_up(lib) == {"mine": "COMPLETED"}
    booking, = system.rows(Booking)
    device, = system.rows(VirtualDevice, id="dev-r1")
    assert booking["status_updated_at"] == device["updated_at"] == now.replace(tzinfo=None)
    assert not device["is_activated"]

    before = system.snapshot()
    system.at(11, 30) if early else system.at(12, 30)
    assert look_up(lib) == {"mine": "COMPLETED"}
    assert lib.post(QUERY + "/mine/complete-early").status_code == 409
    assert student.post(activate).status_code == 409
    assert system.snapshot() == before


def test_pen06_adjust_logs_and_invalid_input_rejected(system):
    """PEN-06（FR-36）"""
    now = system.at(9)
    lib = system.login("lib")
    assert lib.post(ADJUST, {"delta": 1, "reason": "喧嘩"}).json["current_points"] == 1
    assert lib.post(ADJUST, {"delta": -1, "reason": "申訴成立"}).json["current_points"] == 0
    logs = sorted(system.rows(PointAdjustmentLog), key=lambda g: g["delta"])
    assert [(g["before_points"], g["after_points"], g["delta"], g["reason"]) for g in logs] == [
        (1, 0, -1, "申訴成立"), (0, 1, 1, "喧嘩"),
    ]
    assert all(g["created_at"] == now.replace(tzinfo=None) for g in logs)

    assert lib.post(ADJUST, {"delta": 2, "reason": "再次違規"}).status_code == 200
    before = system.snapshot()
    for data in [
        {"delta": 1}, {"delta": 1, "reason": "  "}, {"delta": -1, "reason": ""},
        {"delta": 0.5, "reason": "小數"}, {"delta": 1.5, "reason": "小數"}, {"delta": "1.5", "reason": "小數"},
        {"delta": -3, "reason": "超過現有點數"},
    ]:
        assert lib.post(ADJUST, data).status_code == 400, data
    form = lib.client.post("/librarian/penalties/a/adjust", data={
        "csrf_token": lib.token, "delta": "1.5", "reason": "小數",
    }, follow_redirects=True)
    assert "整數" in form.text
    assert system.snapshot() == before
    assert len(system.rows(PenaltyPointItem, student_id="a", is_offset=False)) == 2


def test_not02_each_event_notifies_the_right_people_once(system):
    """NOT-02（FR-41）：對照 SRS 5.6 的事件與收件人，並由學生自己的通知頁查看。"""
    people = {key: system.login(key) for key in "abcd"}

    def reply(actor, action, data=None):
        invitation, = people[actor].get("/student/api/invitations").json["invitations"]
        path = f"/student/api/invitations/{invitation['pending_invitation_id']}/{action}"
        response = people[actor].post(path, data)
        assert response.status_code == 200
        return response.json["status"]

    seen = Counter()

    def new_notices():
        current = Counter(
            (n["notification_type"], key) for key, browser in people.items()
            for n in browser.get("/api/student/notifications").json["notifications"]
        )
        added = current - seen
        seen.update(added)
        return added

    def expected(kind, recipients):
        return Counter({(kind, key): 1 for key in recipients})

    owner = people["a"]
    single = owner.post(BOOK, DATA).json["id"]
    assert new_notices() == expected("BOOKING_CONFIRMED", "a")
    assert owner.post(f"{BOOK}/{single}/edit", dict(DATA, room_id="r2")).status_code == 200
    assert new_notices() == expected("BOOKING_MODIFIED", "a")
    assert owner.post(f"{BOOK}/{single}/cancel").status_code == 200
    assert new_notices() == expected("BOOKING_CANCELLED", "a")

    group = owner.post(BOOK, dict(DATA, invitees=["no-b", "no-c"])).json["id"]
    assert new_notices() == expected("INVITATION_SENT", "bc")
    assert reply("b", "accept") == "PENDING_CONFIRMATION"
    assert new_notices() == Counter()
    assert reply("c", "accept") == "BOOKED"
    # 全員接受只有一種成功通知，每人一筆。
    assert new_notices() == expected("BOOKING_CONFIRMED", "abc")
    assert owner.post(f"{BOOK}/{group}/edit", dict(DATA, room_id="r2")).status_code == 200
    assert new_notices() == expected("BOOKING_MODIFIED", "abc")
    assert owner.post(f"{BOOK}/{group}/cancel").status_code == 200
    assert new_notices() == expected("BOOKING_CANCELLED", "abc")

    assert owner.post(BOOK, dict(DATA, invitees=["no-b", "no-c"])).status_code == 201
    assert new_notices() == expected("INVITATION_SENT", "bc")
    assert reply("b", "reject", {"reason": "有課"}) == "CANCELLED"
    assert new_notices() == expected("INVITATION_REJECTED", "abc")
    assert "R101" in people["c"].get("/student/notifications").text


@pytest.mark.parametrize("kind, status, moment, sent", [
    ("START_REMINDER", BookingStatus.BOOKED, (9, 29, 59), False),
    ("START_REMINDER", BookingStatus.BOOKED, (9, 30), True),
    ("START_REMINDER", BookingStatus.BOOKED, (9, 59, 59), True),
    ("START_REMINDER", BookingStatus.BOOKED, (10,), False),
    ("END_REMINDER", BookingStatus.CHECKED_IN, (11, 49, 59), False),
    ("END_REMINDER", BookingStatus.CHECKED_IN, (11, 50), True),
    ("END_REMINDER", BookingStatus.CHECKED_IN, (11, 59, 59), True),
    ("END_REMINDER", BookingStatus.CHECKED_IN, (12,), False),
])
def test_not03_reminder_window_requester_only_and_once(system, kind, status, moment, sent):
    """NOT-03（FR-42）：恰好 30／10 分鐘符合，已開始／已結束不再提醒。"""
    system.book("mine", (10, 12), members=["b"], status=status)
    lib = system.login("lib")
    system.at(*moment)
    for _ in range(2):
        look_up(lib)
        notices = system.rows(NotificationRecord)
        assert [(n["notification_type"], n["recipient_id"]) for n in notices] == ([(kind, "a")] if sent else [])


def test_not04_mail_failure_keeps_booking_and_retry_reuses_record(system):
    """NOT-04（FR-43）"""
    system.app.config["MOCK_MAIL_FORCE_FAIL"] = True
    created = system.login("a").post(BOOK, DATA)
    assert created.status_code == 201 and system.rows(Booking)[0]["status"] == BookingStatus.BOOKED
    failed, = system.rows(NotificationRecord)
    assert failed["status"] == NotificationStatus.FAILED and failed["failure_reason"]

    system.app.config["MOCK_MAIL_FORCE_FAIL"] = False
    system.at(7)
    lib = system.login("lib")
    assert lib.post(RETRY, {"notification_ids": [failed["id"]]}).json["count"] == 1
    sent, = system.rows(NotificationRecord)
    assert sent["id"] == failed["id"] and sent["status"] == NotificationStatus.SENT
    assert sent["failure_reason"] is None and sent["last_attempt_at"] > failed["last_attempt_at"]

    system.at(8)
    before = system.snapshot()
    assert lib.post(RETRY, {"notification_ids": [failed["id"]]}).json["count"] == 0
    assert system.snapshot() == before
    assert system.rows(Booking)[0]["status"] == BookingStatus.BOOKED


def test_pen05_page_shows_recovered_points_and_own_suspension(system):
    """PEN-05（FR-35）：a 有 1 點、b 停權中、c 有一點已滿 7 天應恢復。"""
    now = system.at(9)
    day = timedelta(days=1)
    system.add(
        PenaltyPointItem(student_id="a", occurred_at=now - day),
        *[PenaltyPointItem(student_id="b", occurred_at=now - day) for _ in range(3)],
        SuspensionRecord(student_id="b", start_at=now - day, end_at=now + 6 * day, reason="乙的停權"),
        *[PenaltyPointItem(student_id="c", occurred_at=now - days * day) for days in (8, 2)],
    )
    for actor, points, suspended in [("a", 1, False), ("b", 3, True), ("c", 1, False)]:
        browser = system.login(actor)
        forged = {"student_db_id": "b", "student_id": "no-b"}
        page = browser.get("/student/penalties", query_string=forged).text
        assert f"{points} 點" in page
        assert ("停權中（至 2026-12-30 09:00）" in page) is suspended
        assert ("乙的停權" in page) is suspended
        data = browser.get("/api/student/penalties", query_string=forged).json
        assert (data["student_db_id"], data["current_points"], data["is_suspended"]) == (actor, points, suspended)


@pytest.mark.parametrize("ending", ["early", "no_show"])
def test_dev01_dev02_dev03_only_checked_in_requester_controls_the_room(system, ending):
    """DEV-01～03（FR-45～47）：mine 在 r1，另一房 r2 的設備不受影響。"""
    system.book("mine", (10, 12), members=["b"])
    owner, member, lib = system.login("a"), system.login("b"), system.login("lib")
    activate = BOOK + "/mine/devices/activate"

    def device(room):
        shown, = owner.get("/api/devices", query_string={"room_id": room}).json["devices"]
        return shown

    other = device("r2")
    system.at(10, 5)
    before = system.snapshot()
    assert owner.post(activate).status_code == 409  # 尚未報到
    assert system.snapshot() == before
    if ending == "early":
        assert lib.post(QUERY + "/mine/check-in").status_code == 200
        before = system.snapshot()
        assert member.post(activate).status_code == 404
        assert system.snapshot() == before
        assert owner.post(activate).status_code == 200
        assert device("r1")["is_activated"] and device("r1")["last_control_action"] == "ACTIVATE"
        page = owner.get("/devices", query_string={"room_id": "r1"}).text
        assert "開啟中" in page and "R102" not in page
        now = system.at(11)
        assert lib.post(QUERY + "/mine/complete-early").status_code == 200
    else:
        turn_on_devices(system)
        other = device("r2")
        now = system.at(10, 11)
        look_up(lib)

    booking, = system.rows(Booking)
    assert booking["status"].value == ("COMPLETED" if ending == "early" else "NO_SHOW")
    closed, = system.rows(VirtualDevice, room_id="r1")
    assert not closed["is_activated"] and closed["updated_at"] == now.replace(tzinfo=None)
    assert ("提前結束" if ending == "early" else "未報到") in closed["trigger_reason"]
    before = system.snapshot()
    system.at(11, 30)
    for _ in range(2):
        look_up(lib)
    assert owner.post(activate).status_code == 409
    assert system.snapshot() == before and device("r2") == other


# ==================== 重複觸發 ====================


@pytest.fixture
def sent(monkeypatch):
    """實際交給 Mock Mail 寄送的通知 ID。"""
    records, send = [], MockMailTransport.send

    def track(self, record):
        records.append(record.id)
        return send(self, record)

    monkeypatch.setattr(MockMailTransport, "send", track)
    return records


def turn_on_devices(system):
    with system.app.app_context():
        for device in db.session.scalars(select(VirtualDevice)):
            device.is_activated = True
        db.session.commit()


def test_not01_same_event_once_but_new_events_notify_again(system, sent):
    """NOT-01（FR-44、NFR-13）：提醒重複觸發只有一筆；兩次手動加點是不同事件。"""
    system.book("mine", (10, 12))
    system.at(9, 45)
    lib = system.login("lib")
    for _ in range(3):
        look_up(lib)
    reminder, = system.rows(NotificationRecord)
    assert sent == [reminder["id"]]
    for _ in range(2):
        assert lib.post(ADJUST, {"delta": 1, "reason": "喧嘩"}).status_code == 200
    adjusted = system.rows(NotificationRecord, notification_type="PENALTY_ADJUSTED")
    assert len(adjusted) == len({n["business_event_key"] for n in adjusted}) == 2
    assert len(sent) == len(set(sent)) == 3


@pytest.mark.parametrize("case", ["no_show", "completed"])
def test_rec01_rec03_repeated_triggers_change_nothing_more(system, sent, case):
    """REC-01、REC-03（FR-33、FR-34、FR-37、FR-47）：由館員查詢、公開查房及學生查房重複觸發。"""
    no_show = case == "no_show"
    system.book("mine", (10, 12), members=["b"], status=BookingStatus.BOOKED if no_show else BookingStatus.CHECKED_IN)
    turn_on_devices(system)
    now = system.at(10, 10, 1) if no_show else system.at(12)
    lib, student = system.login("lib"), system.login("c")
    look_up(lib)
    booking, = system.rows(Booking)
    assert booking["status"] == (BookingStatus.NO_SHOW if no_show else BookingStatus.COMPLETED)
    assert [p["student_id"] for p in system.rows(PenaltyPointItem)] == (["a"] if no_show else [])
    notices = system.rows(NotificationRecord)
    assert [n["notification_type"] for n in notices] == (["NO_SHOW_PENALTY"] if no_show else [])
    devices = {d["room_id"]: d for d in system.rows(VirtualDevice)}
    assert not devices["r1"]["is_activated"] and devices["r1"]["updated_at"] == now.replace(tzinfo=None)
    assert devices["r2"]["is_activated"]

    before = system.snapshot()
    system.at(10, 40) if no_show else system.at(12, 40)
    search = {"date": "2026-12-24", "start_hour": 10, "end_hour": 12}
    for _ in range(2):
        look_up(lib)
        assert student.get("/api/rooms", query_string=search).status_code == 200
        assert student.get("/student/rooms", query_string={
            "date": "2026-12-24", "start": 10, "end": 12}).status_code == 200
    assert system.snapshot() == before
    assert sent == [n["id"] for n in notices]


@pytest.mark.parametrize("case", ["no_show", "completed", "reminder"])
def test_rec01_rec03_not01_simultaneous_queries_process_once(postgres_system, sent, case):
    """REC-01、REC-03、NOT-01：兩名館員同時查詢同一房間，狀態、點數、通知與寄送都只有一次。"""
    system = postgres_system
    system.book("mine", (10, 12), members=["b"],
                status=BookingStatus.CHECKED_IN if case == "completed" else BookingStatus.BOOKED)
    turn_on_devices(system)
    browsers = [system.login("lib") for _ in range(2)]
    system.at(*{"no_show": (10, 10, 1), "completed": (12,), "reminder": (9, 45)}[case])
    ready = Barrier(2, timeout=30)

    def query(browser):
        ready.wait()
        return look_up(browser)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(query, browsers))
    booking, = system.rows(Booking)
    assert booking["status"].value == {"no_show": "NO_SHOW", "completed": "COMPLETED", "reminder": "BOOKED"}[case]
    assert [p["student_id"] for p in system.rows(PenaltyPointItem)] == (["a"] if case == "no_show" else [])
    notices = system.rows(NotificationRecord)
    assert [(n["notification_type"], n["recipient_id"]) for n in notices] == {
        "no_show": [("NO_SHOW_PENALTY", "a")], "completed": [], "reminder": [("START_REMINDER", "a")],
    }[case]
    assert sent == [n["id"] for n in notices]
    assert {d["room_id"]: d["is_activated"] for d in system.rows(VirtualDevice)} == {
        "r1": case == "reminder", "r2": True,
    }
