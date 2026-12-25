"""點數、房間、開放時間與通知的並發測試（PEN-01～04、PEN-06、NOT-01、NOT-04、RM-03、RM-04、REC-01、REC-03）。

兩個請求經真實登入與路由同時送出，每種情境重複 20 次，並記錄 PostgreSQL 回報的死結。
須設定 WATERFALL_TEST_POSTGRES_URL，規則同 test_booking_concurrency.py。
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone

import pytest
from sqlalchemy import event

from app.models import (
    Booking, BookingInvitation, BookingStatus, InvitationStatus, LibrarianAccount, LibrarianAuditLog,
    NotificationRecord, NotificationStatus, PenaltyPointItem, PointAdjustmentLog, RoomOpenSchedule, Student,
    StudyRoom, SuspensionRecord, VirtualDevice, WaitlistEntry,
)
from app.services import penalty_service
from app.services.notification_service import MockMailTransport

ROUNDS = 20
DAY = timedelta(days=1)
BOOK = "/student/api/bookings"
RETRY = "/api/librarian/notifications/retry"
DATE = "2026-12-24"


def utc(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


class Arena:
    """每回合使用新的學生、房間與通知，避免前一回合影響結果。"""

    def __init__(self, system, sent):
        self.system, self.sent, self.count = system, sent, 0
        self.now = system.at(10, 30)
        self.librarians = [system.login("lib") for _ in range(2)]
        self.password_hash = system.rows(LibrarianAccount)[0]["password_hash"]

    def student(self, days_ago=(), *, suspended_for=None):
        self.count += 1
        key = f"s{self.count}"
        self.system.add(Student(
            id=key, student_id=f"no-{key}", name=key, email=f"{key}@example.test", password_hash=self.password_hash,
        ))
        self.system.add(*[
            PenaltyPointItem(id=f"{key}-{i}", student_id=key, occurred_at=self.now - days * DAY)
            for i, days in enumerate(days_ago)
        ])
        if suspended_for is not None:
            self.system.add(SuspensionRecord(
                student_id=key, start_at=self.now - 4 * DAY, end_at=self.now + suspended_for * DAY, reason="測試停權",
            ))
        return key

    def room(self, **fields):
        self.count += 1
        key = f"room{self.count}"
        self.system.add(StudyRoom(id=key, name=key, **{"capacity": 4, **fields}))
        self.system.add(
            RoomOpenSchedule(room_id=key, day_of_week=3, open_hour=0, close_hour=24),
            VirtualDevice(id=f"dev-{key}", room_id=key, name="燈", is_activated=True),
        )
        return key

    def notice(self, status):
        self.count += 1
        key = f"notice{self.count}"
        self.system.add(NotificationRecord(
            id=key, recipient_id="a", business_event_key=key, notification_type="TEST", content="測試", status=status,
        ))
        return key

    def adjust(self, key, delta):
        return "POST", f"/api/librarian/penalties/{key}/adjust", {"delta": delta, "reason": "測試"}

    def view(self, key):
        return "GET", f"/api/librarian/penalties/{key}", None

    def query(self, room=None):
        return "GET", f"/api/librarian/bookings?date={DATE}" + (f"&room_id={room}" if room else ""), None

    def points(self, key):
        return len(self.system.rows(PenaltyPointItem, student_id=key, is_offset=False))

    def suspensions(self, key):
        """（是否有效、期限、解除原因）"""
        return [
            (s["is_active"], utc(s["end_at"]), s["end_reason"] and s["end_reason"].value)
            for s in self.system.rows(SuspensionRecord, student_id=key)
        ]

    def notices(self, key):
        return self.system.rows(NotificationRecord, recipient_id=key)

    def sends(self, key):
        return [self.sent.count(n["id"]) for n in self.notices(key)]


@pytest.fixture
def deadlocks(postgres):
    """路由可能攔截資料庫例外，直接由連線記錄死結。"""
    found = []

    @event.listens_for(postgres, "handle_error")
    def record(context):
        if getattr(context.original_exception, "sqlstate", None) == "40P01":
            found.append(str(context.original_exception))

    return found


@pytest.fixture
def arena(postgres_system, deadlocks, monkeypatch):
    sent, send = [], MockMailTransport.send

    def track(self, record):
        result = send(self, record)
        if result.success:
            sent.append(record.id)
        return result

    monkeypatch.setattr(MockMailTransport, "send", track)
    return Arena(postgres_system, sent)


def send_request(browser, request):
    method, path, data = request
    try:
        response = browser.get(path) if method == "GET" else browser.call(method, path, data)
    except Exception as exc:  # 測試模式會直接拋出未處理的伺服器錯誤
        return type(exc).__name__
    return response.status_code


def together(browsers, requests):
    ready = threading.Barrier(len(requests), timeout=30)

    def submit(item):
        ready.wait()
        return send_request(*item)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(submit, zip(browsers, requests)))


def repeat(arena, deadlocks, scenario):
    """scenario 建立資料並回傳（瀏覽器、請求、檢查）；檢查回傳（實際、預期）。"""
    wrong = []
    for _ in range(ROUNDS):
        browsers, requests, check = scenario(arena)
        codes = together(browsers, requests)
        actual, expected = check(codes)
        if actual != expected or any(not isinstance(c, int) or c >= 500 for c in codes):
            wrong.append((codes, actual))
    assert not wrong, f"{len(wrong)}/{ROUNDS} 次出錯，例如 {wrong[0]}"
    assert not deadlocks, f"{len(deadlocks)} 次死結"


# ==================== 點數與停權 ====================


def add_reaches_threshold(arena):
    """PEN-02：1 點時同時各加 1 點，應為 3 點並停權。"""
    key = arena.student([1])
    return arena.librarians, [arena.adjust(key, 1)] * 2, lambda codes: (
        (arena.points(key), arena.suspensions(key)), (3, [(True, arena.now + 7 * DAY, None)]))


def add_starts_one_suspension(arena):
    """PEN-02、PEN-03：2 點時同時各加 1 點，只能有一筆停權。"""
    key = arena.student([1, 1])
    return arena.librarians, [arena.adjust(key, 1)] * 2, lambda codes: (
        (arena.points(key), arena.suspensions(key)), (4, [(True, arena.now + 7 * DAY, None)]))


def two_no_shows(arena):
    """PEN-02、REC-01：同一預約者在兩間房的未到場同時被判定。"""
    key, rooms = arena.student([1]), [arena.room(), arena.room()]
    for room in rooms:
        arena.system.book(f"b-{room}", (10, 12), actor=key, room=room)
    return arena.librarians, [arena.query(room) for room in rooms], lambda codes: (
        (arena.points(key), arena.suspensions(key)), (3, [(True, arena.now + 7 * DAY, None)]))


def expired_suspension_viewed(arena):
    """PEN-02、PEN-04：已自然到期且仍有 3 點，同時查詢不得重新停權。"""
    key = arena.student([1, 1, 1], suspended_for=0)
    return arena.librarians, [arena.view(key)] * 2, lambda codes: (
        (arena.suspensions(key), arena.sends(key)), ([(False, arena.now, "NATURAL_EXPIRY")], [1]))


def extend(days_left, expected_days):
    def scenario(arena):
        """PEN-03：停權中同時各加 1 點，期限取較晚者且不重疊。"""
        key = arena.student([1, 1, 1], suspended_for=days_left)
        return arena.librarians, [arena.adjust(key, 1)] * 2, lambda codes: (
            (arena.points(key), arena.suspensions(key)), (5, [(True, arena.now + expected_days * DAY, None)]))
    return scenario


def add_and_deduct(arena):
    """PEN-03、PEN-04：3 點停權中同時加 1、減 1，不論先後都應為 3 點且停權。"""
    key = arena.student([1, 1, 1], suspended_for=3)
    return arena.librarians, [arena.adjust(key, 1), arena.adjust(key, -1)], lambda codes: (
        (arena.points(key), sum(active for active, *_ in arena.suspensions(key))), (3, 1))


def deduct_below_threshold(arena):
    """PEN-04：4 點停權中同時各減 1 點，應剩 2 點並記手動解禁。"""
    key = arena.student([1, 1, 1, 1], suspended_for=3)
    return arena.librarians, [arena.adjust(key, -1)] * 2, lambda codes: (
        (arena.points(key), arena.suspensions(key)), (2, [(False, arena.now + 3 * DAY, "MANUAL_POINT_REDUCTION")]))


def decay_and_deduct(arena):
    """PEN-01、PEN-04：查詢觸發自動恢復，同時手動減點，兩者不得抵銷同一點。"""
    key = arena.student([8, 1, 1], suspended_for=3)

    def check(codes):
        used = sorted(i["offset_type"].value for i in arena.system.rows(PenaltyPointItem, student_id=key, is_offset=True))
        return (arena.points(key), used), (1, ["AUTO_DECAY", "MANUAL_DEDUCT"])

    return arena.librarians, [arena.view(key), arena.adjust(key, -1)], check


def deduct_last_point(arena):
    """PEN-06：只有 1 點時同時各減 1 點，只能成功一次並留下一筆異動。"""
    key = arena.student([1])
    return arena.librarians, [arena.adjust(key, -1)] * 2, lambda codes: (
        (sorted(codes), arena.points(key), len(arena.system.rows(PointAdjustmentLog, student_id=key))),
        ([200, 400], 0, 1))


@pytest.mark.parametrize("scenario", [
    add_reaches_threshold, add_starts_one_suspension, two_no_shows, expired_suspension_viewed,
    pytest.param(extend(2, 7), id="extend_earlier_deadline"), pytest.param(extend(10, 10), id="keep_later_deadline"),
    add_and_deduct, deduct_below_threshold, decay_and_deduct, deduct_last_point,
])
def test_points_and_suspension(arena, deadlocks, scenario):
    repeat(arena, deadlocks, scenario)


@pytest.mark.parametrize("second", ["view", "deduct"])
def test_pen01_recovery_uses_state_read_after_lock(arena, deadlocks, monkeypatch, second):
    """PEN-01：固定先後順序。甲讀完學生資料、尚未讀點數時，乙送出請求。

    修正前乙會先完成，甲再以舊的恢復基準多抵銷一點。修正後乙須等甲提交。
    """
    current = threading.local()
    read = penalty_service._get_active_point_items

    def paused(session, student_db_id):
        gate, current.gate = getattr(current, "gate", None), None
        if gate is not None:
            reached, resume = gate
            reached.set()
            resume.wait(1)
        return read(session, student_db_id)

    monkeypatch.setattr(penalty_service, "_get_active_point_items", paused)
    wrong = []
    for _ in range(ROUNDS):
        key = arena.student([16, 15, 14, 1])
        reached, resume = threading.Event(), threading.Event()

        def first_request():
            current.gate = (reached, resume)
            return send_request(arena.librarians[0], arena.view(key))

        def second_request():
            code = send_request(arena.librarians[1], arena.view(key) if second == "view" else arena.adjust(key, -1))
            resume.set()
            return code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(first_request)
            assert reached.wait(10)
            codes = [pool.submit(second_request).result(), first.result()]
        items = {i["id"][-1]: i for i in arena.system.rows(PenaltyPointItem, student_id=key)}
        offsets = [utc(items[i]["offset_at"]) for i in "0123"]
        expected = [arena.now - 9 * DAY, arena.now - 2 * DAY, arena.now if second == "deduct" else None, None]
        decays = sum(n["notification_type"] == "AUTO_DECAY" for n in arena.notices(key))
        if codes != [200, 200] or offsets != expected or decays != 2:
            wrong.append((codes, arena.points(key), decays))
    assert not wrong, f"{len(wrong)}/{ROUNDS} 次出錯，例如 {wrong[0]}"
    assert not deadlocks


# ==================== 到期判定與提醒 ====================


def same_overdue_booking(arena):
    """REC-01"""
    key, room = arena.student(), arena.room()
    arena.system.book(f"b-{room}", (10, 12), actor=key, room=room, members=["b"])
    return arena.librarians, [arena.query(room)] * 2, lambda codes: (
        (arena.system.rows(Booking, id=f"b-{room}")[0]["status"].value, arena.points(key), arena.points("b"),
         arena.sends(key), arena.system.rows(VirtualDevice, room_id=room)[0]["is_activated"]),
        ("NO_SHOW", 1, 0, [1], False))


def same_finished_booking(arena):
    """REC-03"""
    key, room = arena.student(), arena.room()
    arena.system.book(f"b-{room}", (8, 10), actor=key, room=room, status=BookingStatus.CHECKED_IN)
    return arena.librarians, [arena.query(room)] * 2, lambda codes: (
        (arena.system.rows(Booking, id=f"b-{room}")[0]["status"].value,
         arena.system.rows(VirtualDevice, room_id=room)[0]["is_activated"], arena.points(key)),
        ("COMPLETED", False, 0))


def same_reminder(arena):
    """NOT-01"""
    key, room = arena.student(), arena.room()
    arena.system.book(f"b-{room}", (11, 12), actor=key, room=room)
    return arena.librarians, [arena.query(room)] * 2, lambda codes: (arena.sends(key), [1])


@pytest.mark.parametrize("scenario", [same_overdue_booking, same_finished_booking, same_reminder])
def test_reconcile(arena, deadlocks, scenario):
    repeat(arena, deadlocks, scenario)


# ==================== 通知寄送與重試 ====================


@pytest.mark.parametrize("status, action", [
    (NotificationStatus.PENDING, "NOTIFICATION_SEND"), (NotificationStatus.FAILED, "NOTIFICATION_RETRY"),
])
def test_same_notice_is_sent_once(arena, deadlocks, status, action):
    """NOT-01、NOT-04：同一筆待寄送或失敗通知由兩人同時處理，只寄一次、只留一筆稽核。"""

    def scenario(arena):
        key = arena.notice(status)
        return arena.librarians, [("POST", RETRY, {"notification_ids": [key]})] * 2, lambda codes: (
            (arena.sent.count(key), [g["action_type"].value for g in arena.system.rows(LibrarianAuditLog, target_id=key)]),
            (1, [action]))

    repeat(arena, deadlocks, scenario)


def test_batches_in_opposite_order_do_not_deadlock(arena, deadlocks):
    """NOT-04：兩人以相反順序處理同一批通知。"""

    def scenario(arena):
        keys = [arena.notice(NotificationStatus.FAILED) for _ in range(6)]
        return arena.librarians, [
            ("POST", RETRY, {"notification_ids": ids}) for ids in (keys, keys[::-1])
        ], lambda codes: ([arena.sent.count(key) for key in keys], [1] * 6)

    repeat(arena, deadlocks, scenario)


# ==================== 房間與開放時間 ====================


@pytest.mark.parametrize("change", ["deactivate", "schedule", "capacity"])
def test_room_change_never_breaks_a_new_booking(arena, deadlocks, change):
    """RM-03、RM-04：館員變更房間時，同時有預約成立。兩者只能有一方成功。"""
    system = arena.system
    system.at(6)
    student, invitee = system.login("a"), system.login("b")

    def scenario(arena):
        room = arena.room()
        path = f"/api/librarian/rooms/{room}"
        booking = {"room_id": room, "date": DATE, "start": 14, "end": 15}
        browser, reserve = student, ("POST", BOOK, booking)
        if change == "deactivate":
            update = ("POST", path + "/deactivate", {})
        elif change == "schedule":
            update = ("PUT", path + "/schedules", {"schedules": [{"day_of_week": 3, "open_hour": 16, "close_hour": 24}]})
        else:
            update = ("PATCH", path, {"capacity": 1})
            key = student.post(BOOK, dict(booking, invitees=["no-b"])).json["id"]
            invitation, = system.rows(BookingInvitation, booking_id=key)
            browser, reserve = invitee, ("POST", f"/student/api/invitations/{invitation['id']}/accept", {})

        def check(codes):
            booked = system.rows(Booking, room_id=room, status=BookingStatus.BOOKED)
            row, = system.rows(StudyRoom, id=room)
            hours, = system.rows(RoomOpenSchedule, room_id=room)
            changed = not row["is_active"] or row["capacity"] == 1 or hours["open_hour"] == 16
            for b in booked:  # 釋出額度供下一回合使用
                assert student.post(f"{BOOK}/{b['id']}/cancel").status_code == 200
            return (changed, len(booked)) in {(True, 0), (False, 1)}, True

        return [arena.librarians[0], browser], [update, reserve], check

    repeat(arena, deadlocks, scenario)


# ==================== 取得鎖的順序 ====================


def test_students_inviting_each_other_do_not_deadlock(arena, deadlocks):
    """兩人同時互相邀請。各自持有自己的學生鎖時，仍須能寫入對方的邀請與通知。"""
    arena.system.at(6)
    browsers = [arena.system.login(actor) for actor in ("a", "b")]

    def scenario(arena):
        rooms = [arena.room(), arena.room()]
        requests = [
            ("POST", BOOK, {"room_id": room, "date": DATE, "start": 14, "end": 15, "invitees": [f"no-{invitee}"]})
            for room, invitee in zip(rooms, "ba")
        ]
        return browsers, requests, lambda codes: (codes, [201, 201])

    repeat(arena, deadlocks, scenario)


def test_reconcile_before_booking_and_waitlist_promotion(arena, deadlocks):
    """學生的逾時預約須先補算再預約同一房；同時該房有人取消並遞補這名學生。"""
    system = arena.system
    holder = system.login("d")

    def scenario(arena):
        key, room, other = arena.student(), arena.room(), arena.room()
        system.book(f"b-{other}", (10, 12), actor=key, room=other)
        system.book(f"b-{room}", (18, 19), actor="d", room=room)
        period = system.slot(18, 19)
        system.add(WaitlistEntry(
            id=f"w-{room}", requester_id=key, room_id=room, start_time=period.start, end_time=period.end,
        ))
        return [system.login(key), holder], [
            ("POST", BOOK, {"room_id": room, "date": DATE, "start": 14, "end": 15}),
            ("POST", f"{BOOK}/b-{room}/cancel", {}),
        ], lambda codes: (
            (codes, arena.points(key), system.rows(WaitlistEntry, id=f"w-{room}")[0]["status"].value,
             len(system.rows(Booking, requester_id=key, status=BookingStatus.BOOKED))),
            ([201, 200], 1, "PROMOTED", 2))

    repeat(arena, deadlocks, scenario)


def test_overlapping_scopes_do_not_deadlock(arena, deadlocks):
    """全日查詢、單房查詢、提前結束、調點與學生預約同時進行，範圍互相重疊。"""
    system = arena.system
    checker = system.login("lib")
    adjuster = system.login("lib")

    def scenario(arena):
        students = [arena.student([8]) for _ in range(3)]
        rooms = [arena.room() for _ in range(3)]
        # 房間與預約 ID 的排序相反，且每人跨兩間房，容易暴露不一致的鎖定順序。
        for i, room in enumerate(rooms):
            system.book(f"x{9 - i}-{room}", (10, 12), actor=students[i], room=room)
            system.book(f"x{i}-{room}", (8, 10), actor=students[i - 1], room=room, status=BookingStatus.CHECKED_IN)
        rooms.append(arena.room())
        using = f"a-{rooms[3]}"
        system.book(using, (10, 12), actor=students[0], room=rooms[3], status=BookingStatus.CHECKED_IN)
        return [*arena.librarians, checker, adjuster, system.login(students[2])], [
            arena.query(), arena.query(rooms[0]),
            ("POST", f"/api/librarian/bookings/{using}/complete-early", {}),
            arena.adjust(students[1], 1),
            ("POST", BOOK, {"room_id": rooms[0], "date": DATE, "start": 14, "end": 15}),
        ], lambda codes: (
            (codes, [arena.points(key) for key in students],
             [system.rows(VirtualDevice, room_id=room)[0]["is_activated"] for room in rooms]),
            ([200, 200, 200, 200, 201], [1, 2, 1], [False] * 4))

    repeat(arena, deadlocks, scenario)
