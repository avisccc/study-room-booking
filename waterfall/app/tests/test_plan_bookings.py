"""test-plan.md 房間、預約、邀請與補算範圍的補充測試。預期結果以 SRS v1.1 為準。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from app.models import (
    Booking, BookingInvitation, BookingParticipant, BookingStatus, InvitationStatus, NotificationRecord,
    PenaltyPointItem, RoomOpenSchedule, StudyRoom, SuspensionRecord, WaitlistEntry, WaitlistParticipant,
)

BOOK = "/student/api/bookings"
WAIT = "/student/api/waitlist"
ROOMS = "/api/librarian/rooms"
QUERY = "/api/librarian/bookings"
DATA = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}


def free_rooms(browser, start, end, **filters):
    """公開查詢 API 的房間與指定時段可否預約。"""
    response = browser.get("/api/rooms", query_string={
        "date": "2026-12-24", "start_hour": start, "end_hour": end, **filters,
    })
    assert response.status_code == 200
    return {r["id"]: r["available"] for r in response.json["rooms"]}


def student_search(browser, start, end, **filters):
    response = browser.get("/student/rooms", query_string={
        "date": "2026-12-24", "start": start, "end": end, **filters,
    })
    assert response.status_code == 200
    return response.text


def accept(system, actor):
    browser = system.login(actor)
    invitation, = browser.get("/student/api/invitations").json["invitations"]
    return browser.post(f"/student/api/invitations/{invitation['pending_invitation_id']}/accept")


# ==================== 6.1 房間與館員查詢 ====================


def test_rm01_booked_adjacent_and_disabled_rooms(system):
    """RM-01（FR-03）"""
    student = system.login("a")
    assert student.post(BOOK, DATA).status_code == 201
    assert free_rooms(student, 10, 12) == {"r1": False, "r2": True, "r3": True}
    assert free_rooms(student, 8, 10)["r1"] and free_rooms(student, 12, 14)["r1"]
    assert "2 / 3 間空閒" in student_search(student, 10, 12)
    assert "3 / 3 間空閒" in student_search(student, 12, 14)

    assert system.login("lib").post(ROOMS + "/r3/deactivate").status_code == 200
    assert "r3" not in free_rooms(student, 12, 14)
    page = student_search(student, 12, 14)
    assert "R103" not in page and "2 / 2 間空閒" in page
    before = system.snapshot()
    denied = student.post(BOOK, dict(DATA, room_id="r3"))
    assert denied.status_code == 409 and "停用" in denied.json["error"]
    assert system.snapshot() == before


def test_rm02_combined_search_uses_every_condition(system):
    """RM-02（FR-04）：r1 容量 4、r2 容量 6 有投影機與白板、r3 容量 8 只有螢幕。"""
    student = system.login("a")
    both = {"min_capacity": 6, "equipment": ["projector", "whiteboard"]}
    assert free_rooms(student, 10, 12, **both) == {"r2": True}
    assert set(free_rooms(student, 10, 12, min_capacity=5)) == {"r2", "r3"}
    assert set(free_rooms(student, 10, 12, equipment="monitor")) == {"r1", "r3"}
    assert free_rooms(student, 10, 12, min_capacity=7, equipment="projector") == {}
    page = student_search(student, 10, 12, **both)
    assert "R102" in page and "R101" not in page and "R103" not in page and "1 / 1 間空閒" in page

    system.book("busy", (11, 13), actor="b", room="r2")
    assert free_rooms(student, 10, 12, **both) == {"r2": False}
    assert free_rooms(student, 10, 12, only_available=1, **both) == {}
    assert "0 / 1 間空閒" in student_search(student, 10, 12, **both)
    assert free_rooms(student, 21, 23, **both) == {"r2": False}  # 部分超出開放時間


def test_rm03_create_update_and_protect_active_booking(system):
    """RM-03（FR-05）"""
    lib = system.login("lib")
    created = lib.post(ROOMS, {"name": "新房", "capacity": 4, "equipment_tags": ["whiteboard"]})
    assert created.status_code == 201
    key = created.json["room"]["id"]
    changed = lib.call("PATCH", f"{ROOMS}/{key}", {"name": "改名房", "capacity": 6, "equipment_tags": ["monitor"]})
    assert changed.status_code == 200
    room, = system.rows(StudyRoom, id=key)
    assert (room["name"], room["capacity"], room["equipment_tags"]) == ("改名房", 6, ["monitor"])

    system.book("active", (10, 12), members=["b"])
    before = system.snapshot()
    assert lib.post(ROOMS, {"name": "壞房", "capacity": 0}).status_code == 400
    assert lib.call("PATCH", ROOMS + "/r1", {"capacity": 0}).status_code == 400
    assert lib.call("PATCH", ROOMS + "/r1", {"capacity": 1}).status_code == 409
    assert lib.post(ROOMS + "/r1/deactivate").status_code == 409
    assert system.snapshot() == before
    # 恰好等於預約總人數時仍容納得下。
    assert lib.call("PATCH", ROOMS + "/r1", {"capacity": 2}).status_code == 200


def test_rm04_schedule_change_updates_search_and_protects_booking(system):
    """RM-04（FR-06）"""
    lib, student = system.login("lib"), system.login("a")

    def change(room, start, end):
        return lib.call("PUT", f"{ROOMS}/{room}/schedules", {
            "schedules": [{"day_of_week": 3, "open_hour": start, "close_hour": end}],
        })

    assert free_rooms(student, 8, 10)["r3"]
    assert change("r3", 12, 24).status_code == 200
    assert not free_rooms(student, 8, 10)["r3"] and free_rooms(student, 22, 24)["r3"]
    assert "12:00–24:00" in student_search(student, 22, 24, min_capacity=8)
    assert student.post(BOOK, dict(DATA, room_id="r3", start=8, end=10)).status_code == 409

    system.book("active", (10, 12))
    before = system.snapshot()
    for hours in ((11, 22), (8, 11), (12, 22)):
        assert change("r1", *hours).status_code == 409
    assert system.snapshot() == before
    rule, = system.rows(RoomOpenSchedule, room_id="r1")
    assert (rule["open_hour"], rule["close_hour"]) == (8, 22)
    assert change("r1", 10, 12).status_code == 200


@pytest.fixture
def librarian_query(system):
    system.book("target", (10, 12), members=["d"])
    system.book("afternoon", (14, 16), actor="b")
    system.book("other-room", (10, 12), actor="c", room="r2")
    system.book("other-day", (34, 36), actor="c")
    return system


def test_rm05_filters_by_date_room_and_hours_within_scope(librarian_query):
    """RM-05（FR-07）：三種條件、預約者與狀態正確，範圍外不變。"""
    system = librarian_query
    lib = system.login("lib")

    def query(**params):
        response = lib.get(QUERY, query_string=params)
        assert response.status_code == 200
        return {b["id"]: b for b in response.json["bookings"]}

    day = {"date": "2026-12-24"}
    assert set(query(**day)) == {"target", "afternoon", "other-room"}
    assert set(query(room_id="r1")) == {"target", "afternoon", "other-day"}
    assert set(query(**day, start_hour=11, end_hour=14)) == {"target", "other-room"}
    found = query(**day, room_id="r1", start_hour=10, end_hour=12)
    assert set(found) == {"target"}
    assert found["target"]["requester_student_id"] == "no-a" and found["target"]["status"] == "BOOKED"
    page = lib.get("/librarian/bookings", query_string=dict(day, room_id="r1", start_hour=10, end_hour=12)).text
    assert "no-a" in page and "BOOKED" in page and "no-b" not in page and "no-c" not in page

    # 10:11 三筆同日預約中兩筆已逾時，只有查詢範圍內的那筆可被處理。
    system.at(10, 11)
    assert query(**day, room_id="r1")["target"]["status"] == "NO_SHOW"
    assert {b["id"]: b["status"] for b in system.rows(Booking)} == {
        "target": BookingStatus.NO_SHOW, "afternoon": BookingStatus.BOOKED,
        "other-room": BookingStatus.BOOKED, "other-day": BookingStatus.BOOKED,
    }
    assert [p["student_id"] for p in system.rows(PenaltyPointItem)] == ["a"]


@pytest.mark.parametrize("path", [QUERY, "/librarian/bookings"])
def test_rm05_shows_who_the_participants_are(librarian_query, path):
    """RM-05（FR-07）：館員可查看參與者，而不只是人數。"""
    response = librarian_query.login("lib").get(path, query_string={"date": "2026-12-24", "room_id": "r1"})
    assert response.status_code == 200
    content = str(response.json) if response.is_json else response.text
    assert "no-d" in content or "d同學" in content


# ==================== 3、6.2 預約、邀請與候補 ====================


def test_bk05_participation_does_not_use_count_or_hours(system):
    """BK-05（FR-13、FR-14）：參與 10 筆且當日滿 8 小時，仍可用自己的額度。"""
    for i in range(8):
        system.book(f"d{i}", (24 * i + 34, 24 * i + 35), actor="b", members=["a"])
    system.book("x", (8, 12), actor="c", room="r2", members=["a"])
    system.book("y", (12, 16), actor="c", room="r2", members=["a"])
    student = system.login("a")
    assert student.post(BOOK, dict(DATA, start=10, end=14)).status_code == 201
    assert student.post(BOOK, dict(DATA, start=14, end=18)).status_code == 201
    before = system.snapshot()
    denied = student.post(BOOK, dict(DATA, start=18, end=19))
    assert denied.status_code == 409 and "8 小時" in denied.json["error"]
    assert system.snapshot() == before


def test_bk05_suspended_student_can_join_but_not_book(system):
    """BK-05（FR-16）：真實停權紀錄，不使用資格替身。"""
    now = system.at(6)
    system.add(
        *[PenaltyPointItem(student_id="c", occurred_at=now) for _ in range(3)],
        SuspensionRecord(student_id="c", start_at=now, end_at=now + timedelta(days=7), reason="測試停權"),
    )
    suspended = system.login("c")
    denied = suspended.post(BOOK, DATA)
    assert denied.status_code == 409 and system.rows(Booking) == []
    created = system.login("a").post(BOOK, dict(DATA, invitees=["no-c"]))
    assert created.status_code == 201
    assert accept(system, "c").json["status"] == "BOOKED"
    record, = suspended.get("/student/api/records").json["records"]
    assert record["status"] == "BOOKED" and "參與者" in record["roles"]


def test_bk01_only_booked_uses_room_and_quota(system):
    """BK-01（FR-08、FR-19）：待確認 2 小時與候補 2 小時都不占房，也不占預約者的 8 小時。"""
    student = system.login("a")
    assert system.login("b").post(BOOK, dict(DATA, room_id="r2", start=14, end=16)).status_code == 201
    pending = student.post(BOOK, dict(DATA, invitees=["no-b"]))
    assert pending.status_code == 201 and pending.json["status"] == "PENDING_CONFIRMATION"
    waiting = student.post("/student/api/waitlist", dict(DATA, room_id="r2", start=14, end=16, agree_to_waitlist=True))
    assert waiting.status_code == 201 and waiting.json["status"] == "WAITING"
    assert free_rooms(student, 10, 12)["r1"]

    booked = student.post(BOOK, DATA)
    assert booked.status_code == 201 and booked.json["status"] == "BOOKED"
    assert not free_rooms(student, 10, 12)["r1"]
    assert student.post(BOOK, dict(DATA, room_id="r3", start=12, end=16)).status_code == 201
    assert student.post(BOOK, dict(DATA, room_id="r3", start=16, end=18)).status_code == 201
    before = system.snapshot()
    denied = student.post(BOOK, dict(DATA, room_id="r3", start=18, end=19))
    assert denied.status_code == 409 and "8 小時" in denied.json["error"]
    assert system.snapshot() == before


def test_bk02_move_room_and_time_releases_original_slot(system):
    """BK-02（FR-10、FR-18）"""
    system.book("mine", (10, 12), members=["c", "d"])
    members = system.rows(BookingParticipant)
    student = system.login("a")
    assert student.post(f"{BOOK}/mine/edit", dict(DATA, room_id="r2", start=14, end=16)).status_code == 200
    period = system.slot(14, 16)
    booking, = system.rows(Booking)
    assert booking["room_id"] == "r2" and booking["status"] == BookingStatus.BOOKED
    assert booking["start_time"] == period.start.replace(tzinfo=None)
    assert booking["end_time"] == period.end.replace(tzinfo=None)
    assert system.rows(BookingParticipant) == members
    assert free_rooms(student, 10, 12)["r1"] and not free_rooms(student, 14, 16)["r2"]
    assert system.login("b").post(BOOK, DATA).status_code == 201


def test_bk03_edit_at_both_limits_excludes_original(system):
    """BK-03（FR-13～15）：已滿 10 筆且當日 8 小時，仍可改到與原時段重疊的時間。"""
    system.book("mine", (10, 12), members=["c"])
    system.book("x", (14, 18), room="r2")
    system.book("y", (8, 10), room="r3")
    for day in range(1, 8):
        system.book(f"d{day}", (24 * day + 10, 24 * day + 11))
    student = system.login("a")
    before = system.snapshot()
    longer = student.post(f"{BOOK}/mine/edit", dict(DATA, start=10, end=13))
    assert longer.status_code == 409 and "8 小時" in longer.json["error"]
    assert system.snapshot() == before
    assert student.post(f"{BOOK}/mine/edit", dict(DATA, start=11, end=13)).status_code == 200
    booking, = system.rows(Booking, id="mine")
    assert booking["start_time"] == system.slot(11, 13).start.replace(tzinfo=None)
    assert len(system.rows(Booking)) == 10


@pytest.mark.parametrize("change, reason", [
    ({"room_id": "r2"}, "占用"), ({"room_id": "r3"}, "容量"), ({"start": 21, "end": 23}, "開放時間"),
    ({"start": 8, "end": 9}, "3 小時"), ({"room_id": "off"}, "停用"),
])
def test_bk03_rejected_edit_changes_nothing(system, change, reason):
    """BK-03（FR-15、FR-17、FR-18）：違反規則的修改被拒，預約、名單與通知完全不變。"""
    system.book("mine", (10, 12), members=["c"])
    system.book("busy", (11, 13), actor="b", room="r2")
    system.add(StudyRoom(id="off", name="停用", capacity=9, is_active=False))
    assert system.login("lib").call("PATCH", ROOMS + "/r3", {"capacity": 1}).status_code == 200
    student = system.login("a")
    before = system.snapshot()
    denied = student.post(f"{BOOK}/mine/edit", dict(DATA, **change))
    assert denied.status_code == 409 and reason in denied.json["error"]
    assert system.snapshot() == before


def test_bk05_tenth_booking_allowed_eleventh_rejected(system):
    """BK-05（FR-14）：以預約者身分建立第 10 筆成功，第 11 筆被拒。"""
    for day in range(1, 10):
        system.book(f"d{day}", (24 * day + 10, 24 * day + 11))
    student = system.login("a")
    assert student.post(BOOK, DATA).status_code == 201
    before = system.snapshot()
    denied = student.post(BOOK, dict(DATA, start=14, end=15))
    assert denied.status_code == 409 and "10 筆" in denied.json["error"]
    assert system.snapshot() == before


@pytest.mark.parametrize("status", list(BookingStatus))
def test_bk07_search_and_quota_for_every_status(system, status):
    """BK-07（FR-19、FR-22）：每種狀態加上候補，經兩個查詢頁面與實際預約確認占用。"""
    system.book("target", (10, 14), status=status)
    system.book("other", (14, 18), room="r2")
    waiting = system.slot(14, 16)
    system.add(WaitlistEntry(room_id="r2", requester_id="a", start_time=waiting.start, end_time=waiting.end))
    active = status in (BookingStatus.BOOKED, BookingStatus.CHECKED_IN)
    student = system.login("a")
    assert free_rooms(student, 10, 12) == {"r1": not active, "r2": True, "r3": True}
    assert f"{2 if active else 3} / 3 間空閒" in student_search(student, 10, 12)
    result = student.post(BOOK, dict(DATA, room_id="r3", start=18, end=19))
    assert result.status_code == (409 if active else 201)
    if active:
        assert "8 小時" in result.json["error"]


@pytest.mark.parametrize("case, consent, reason", [
    ("free", True, None), ("free", False, None), ("conflict", True, "候補"), ("conflict", False, "占用"),
    ("conflict+quota", True, "8 小時"), ("suspended", True, "預約者目前無法成立預約"),
])
def test_inv01_final_acceptance_has_exactly_one_outcome(system, case, consent, reason):
    """INV-01（FR-21、FR-23、FR-27）：保存候補意願，全員接受後只產生一種結果並保留原因。"""
    student = system.login("a")
    created = student.post(BOOK, dict(DATA, invitees=["no-b", "no-c"], agree_to_waitlist=consent))
    assert created.status_code == 201
    key = created.json["id"]
    assert system.rows(Booking, id=key)[0]["agree_to_waitlist"] is consent
    if "conflict" in case:
        assert system.login("d").post(BOOK, DATA).status_code == 201
    if "quota" in case:
        for start in (12, 16):
            assert student.post(BOOK, dict(DATA, room_id="r2", start=start, end=start + 4)).status_code == 201
    if case == "suspended":
        now = system.at(6)
        system.add(
            *[PenaltyPointItem(student_id="a", occurred_at=now) for _ in range(3)],
            SuspensionRecord(student_id="a", start_at=now, end_at=now + timedelta(days=7), reason="測試停權"),
        )
    assert accept(system, "b").json["status"] == "PENDING_CONFIRMATION"
    assert system.rows(WaitlistEntry) == []
    last = accept(system, "c").json

    booking, = system.rows(Booking, id=key)
    entries = system.rows(WaitlistEntry)
    waitlisted = case == "conflict" and consent
    assert last["status"] == booking["status"].value == ("BOOKED" if case == "free" else "CANCELLED")
    assert last["waitlisted"] is waitlisted and len(entries) == waitlisted
    if reason:
        assert reason in booking["status_reason"]
    if waitlisted:
        assert entries[0]["requester_id"] == "a" and entries[0]["room_id"] == "r1"
        assert {m["student_id"] for m in system.rows(WaitlistParticipant)} == {"b", "c"}
    assert {m["student_id"] for m in system.rows(BookingParticipant)} == ({"b", "c"} if case == "free" else set())


@pytest.mark.parametrize("trigger", ["view", "accept"])
def test_inv02_expiry_at_start_is_processed_once(system, trigger):
    """INV-02（FR-22、FR-23、FR-48）：同意候補且房間已被占用，逾期後仍不得成立或轉候補。"""
    student = system.login("a")
    key = student.post(BOOK, dict(DATA, invitees=["no-b", "no-c"], agree_to_waitlist=True)).json["id"]
    assert system.login("d").post(BOOK, DATA).status_code == 201
    assert accept(system, "b").json["status"] == "PENDING_CONFIRMATION"
    invitee = system.login("c")
    row, = invitee.get("/student/api/invitations").json["invitations"]
    path = f"/student/api/invitations/{row['pending_invitation_id']}/accept"

    system.at(10)
    states = []
    for _ in range(2):
        if trigger == "view":
            assert invitee.get("/student/api/invitations").json["invitations"] == []
        else:
            assert invitee.post(path).status_code == 409
        states.append(system.snapshot())
    assert invitee.post(path).status_code == 409
    assert states[0] == states[1] == system.snapshot()

    booking, = system.rows(Booking, id=key)
    assert booking["status"] == BookingStatus.CANCELLED and "逾期" in booking["status_reason"]
    assert {i["invitee_id"]: i["status"] for i in system.rows(BookingInvitation)} == {
        "b": InvitationStatus.ACCEPTED, "c": InvitationStatus.CLOSED,
    }
    notices = system.rows(NotificationRecord, notification_type="BOOKING_CANCELLED")
    assert sorted(n["recipient_id"] for n in notices) == ["a", "b", "c"]
    assert system.rows(WaitlistEntry) == [] and system.rows(BookingParticipant) == []


@pytest.mark.parametrize("start, end, code", [
    (10, 11, 201), (10, 14, 201), ("10:30", "11:30", 400), (10, "11:30", 400), (10, 15, 400),
])
def test_bk08_whole_hours_and_duration(system, start, end, code):
    """BK-08（FR-12）"""
    assert system.login("a").post(BOOK, dict(DATA, start=start, end=end)).status_code == code
    assert len(system.rows(Booking)) == (code == 201)


@pytest.mark.parametrize("start, end, reason", [
    (10, 11, "開始時間須晚於現在"), (12, 13, "開始時間須晚於現在"),
    (22, 24, "開放時間"), (21, 23, "開放時間"), (20, 22, None),
])
def test_bk09_future_and_fully_within_opening_hours(system, start, end, reason):
    """BK-09（FR-17）：現在 12:00，開放 08:00–22:00。"""
    system.at(12)
    response = system.login("a").post(BOOK, dict(DATA, start=start, end=end))
    if reason:
        assert response.status_code == 409 and reason in response.json["error"]
        assert system.rows(Booking) == []
    else:
        assert response.status_code == 201 and system.rows(Booking)[0]["status"] == BookingStatus.BOOKED


def test_bk10_invalid_transitions_keep_status_time_and_reason(system):
    """BK-10（FR-20）"""
    student, lib = system.login("a"), system.login("lib")
    cancelled = student.post(BOOK, DATA).json["id"]
    cancelled_at = system.at(6, 30)
    assert student.post(f"{BOOK}/{cancelled}/cancel").status_code == 200
    used = student.post(BOOK, DATA).json["id"]
    checked_at = system.at(10, 3)
    assert lib.post(f"{QUERY}/{used}/check-in").status_code == 200
    before = system.snapshot()

    system.at(10, 6)
    assert student.post(f"{BOOK}/{cancelled}/edit", dict(DATA, room_id="r2")).status_code == 409
    assert student.post(f"{BOOK}/{cancelled}/cancel").status_code == 409
    assert lib.post(f"{QUERY}/{cancelled}/check-in").status_code == 409
    assert lib.post(f"{QUERY}/{used}/check-in").status_code == 409
    assert student.post(f"{BOOK}/{used}/cancel").status_code == 409
    assert system.snapshot() == before

    records = {r["id"]: r for r in student.get("/student/api/records").json["records"]}
    assert records[cancelled]["status"] == "CANCELLED" and records[used]["status"] == "CHECKED_IN"
    assert records[cancelled]["reason"] and records[used]["reason"]
    changed = {b["id"]: b["status_updated_at"] for b in system.rows(Booking)}
    assert changed == {cancelled: cancelled_at.replace(tzinfo=None), used: checked_at.replace(tzinfo=None)}


def test_inv04_capacity_checked_on_invite_and_on_final_acceptance(system):
    """INV-04（FR-25）：r1 容量 4。"""
    student = system.login("a")
    before = system.snapshot()
    too_many = student.post(BOOK, dict(DATA, invitees=["no-b", "no-c", "no-d", "no-e"]))
    assert too_many.status_code == 409 and "容量" in too_many.json["error"]
    assert system.snapshot() == before
    created = student.post(BOOK, dict(DATA, invitees=["no-b", "no-c", "no-d"], agree_to_waitlist=True))
    assert created.status_code == 201 and created.json["status"] == "PENDING_CONFIRMATION"

    # 待確認申請不阻止館員縮小容量（FR-05）。
    assert system.login("lib").call("PATCH", ROOMS + "/r1", {"capacity": 3}).status_code == 200
    assert accept(system, "b").json["status"] == accept(system, "c").json["status"] == "PENDING_CONFIRMATION"
    last = accept(system, "d")
    assert last.json["status"] == "CANCELLED" and last.json["waitlisted"] is False
    booking, = system.rows(Booking)
    assert booking["status"] == BookingStatus.CANCELLED and "容量" in booking["status_reason"]
    assert {i["status"] for i in system.rows(BookingInvitation)} == {InvitationStatus.ACCEPTED}
    assert system.rows(WaitlistEntry) == []


def test_wl01_wl02_queue_is_processed_in_join_order(system):
    """WL-01、WL-02（FR-28、FR-30、FR-31）：過期、停權、超額、可成功及重疊項目，經真實取消觸發。"""
    system.book("busy", (10, 14), actor="d")
    system.book("a1", (10, 14), room="r2")
    system.book("a2", (14, 18), room="r2")
    now = system.at(6)
    queue = [
        ("expired", "b", 7, 8, "r1"), ("suspended", "c", 10, 11, "r1"), ("quota", "a", 10, 11, "r1"),
        ("first", "b", 10, 12, "r1"), ("overlap", "e", 11, 13, "r1"), ("second", "e", 13, 14, "r1"),
        ("outside", "b", 18, 20, "r1"), ("other-room", "e", 18, 20, "r2"),
    ]
    entries = []
    for i, (key, actor, start, end, room) in enumerate(queue):
        period = system.slot(start, end)
        entries.append(WaitlistEntry(
            id=key, requester_id=actor, room_id=room, start_time=period.start, end_time=period.end,
            created_at=now + timedelta(seconds=i),
        ))
    system.add(
        *reversed(entries),  # 寫入順序與加入時間相反
        *[PenaltyPointItem(student_id="c", occurred_at=now) for _ in range(3)],
        SuspensionRecord(student_id="c", start_at=now, end_at=now + timedelta(days=7), reason="測試停權"),
    )

    def booked():
        return sorted((b["requester_id"], b["start_time"], b["end_time"]) for b in system.rows(
            Booking, room_id="r1", status=BookingStatus.BOOKED))

    def expected(*items):
        periods = [(actor, system.slot(start, end)) for actor, start, end in items]
        return sorted((a, p.start.replace(tzinfo=None), p.end.replace(tzinfo=None)) for a, p in periods)

    system.at(7)
    assert system.login("d").post(f"{BOOK}/busy/cancel").status_code == 200
    result = {w["id"]: w for w in system.rows(WaitlistEntry)}
    assert {key: w["status"].value for key, w in result.items()} == {
        "expired": "EXPIRED", "suspended": "WAITING", "quota": "WAITING", "first": "PROMOTED",
        "overlap": "WAITING", "second": "PROMOTED", "outside": "PROMOTED", "other-room": "WAITING",
    }
    for key, reason in {"suspended": "預約者目前無法成立預約", "quota": "8 小時", "overlap": "占用"}.items():
        assert reason in result[key]["last_skip_reason"]
    assert result["other-room"]["last_skip_reason"] is None
    assert booked() == expected(("b", 10, 12), ("e", 13, 14), ("b", 18, 20))

    # 保留候補中的項目在下次取消時重試。
    first, = [b["id"] for b in system.rows(Booking, room_id="r1", requester_id="b", status=BookingStatus.BOOKED)
              if b["start_time"] == system.slot(10, 12).start.replace(tzinfo=None)]
    assert system.login("b").post(f"{BOOK}/{first}/cancel").status_code == 200
    assert system.rows(WaitlistEntry, id="overlap")[0]["status"].value == "PROMOTED"
    assert booked() == expected(("e", 11, 13), ("e", 13, 14), ("b", 18, 20))


def test_wl03_join_only_on_real_overlap_and_uses_no_quota(system):
    """WL-03（FR-26）"""
    system.book("busy", (10, 12), actor="b")
    student = system.login("a")
    before = system.snapshot()
    # 僅前端點相鄰、僅後端點相鄰、完全無衝突、其他房間。
    for changes in ({"start": 8, "end": 10}, {"start": 12, "end": 14}, {"start": 14, "end": 16}, {"room_id": "r2"}):
        denied = student.post(WAIT, dict(DATA, agree_to_waitlist=True, **changes))
        assert denied.status_code == 409, changes
    assert system.snapshot() == before
    joined = student.post(WAIT, dict(DATA, start=11, end=13, agree_to_waitlist=True))
    assert joined.status_code == 201 and joined.json["status"] == "WAITING"

    # 不占房間：候補涵蓋的 12–13 仍可由他人預約。
    assert free_rooms(student, 12, 13)["r1"]
    assert system.login("c").post(BOOK, dict(DATA, start=12, end=13)).status_code == 201
    # 不占時數：同日仍可預約滿 8 小時。
    for start in (14, 18):
        assert student.post(BOOK, dict(DATA, room_id="r2", start=start, end=start + 4)).status_code == 201
    # 不占筆數：仍可達到 10 筆。
    for day in range(1, 8):
        system.book(f"day{day}", (24 * day + 10, 24 * day + 11), room="r3")
    later = dict(DATA, date="2026-12-31", start=12, end=14, room_id="r3")
    assert student.post(BOOK, later).status_code == 201
    eleventh = student.post(BOOK, dict(later, start=14, end=16))
    assert eleventh.status_code == 409 and "10 筆" in eleventh.json["error"]


def test_wl04_withdraw_own_only_and_never_promoted(system):
    """WL-04（FR-29）"""
    system.book("busy", (10, 12), actor="b")
    student = system.login("a")
    key = student.post(WAIT, dict(DATA, agree_to_waitlist=True)).json["id"]
    before = system.snapshot()
    for actor in ("b", "c"):
        assert system.login(actor).post(f"{WAIT}/{key}/withdraw").status_code == 404
    assert system.snapshot() == before

    assert student.post(f"{WAIT}/{key}/withdraw").status_code == 200
    assert student.post(f"{WAIT}/{key}/withdraw").status_code == 409
    assert system.login("b").post(f"{BOOK}/busy/cancel").status_code == 200
    entry, = system.rows(WaitlistEntry)
    assert entry["id"] == key and entry["status"].value == "WITHDRAWN"
    assert system.rows(Booking, requester_id="a") == []
    assert [(r["id"], r["status"]) for r in student.get("/student/api/records").json["records"]] == [(key, "WITHDRAWN")]


# ==================== 4 補算範圍 ====================


def test_rec02_unrelated_pages_never_reconcile_or_remind(system):
    """REC-02（FR-42、FR-48）：b、c 有逾時、待提醒、應恢復點數，與 a 及館員開啟的頁面無關。"""
    system.book("overdue", (9, 11), actor="b")
    system.book("starting", (11, 12), actor="c", room="r2")
    system.book("ending", (9, 11), actor="c", room="r3", status=BookingStatus.CHECKED_IN)
    now = system.at(10, 55)
    waiting = system.slot(10, 11)
    system.add(
        PenaltyPointItem(student_id="b", occurred_at=now - timedelta(days=8)),
        WaitlistEntry(room_id="r1", requester_id="c", start_time=waiting.start, end_time=waiting.end),
    )
    student, lib = system.login("a"), system.login("lib")
    before = system.snapshot()
    for browser, paths in [
        (student, ["/rooms", "/devices", "/student/notifications", "/student/penalties", "/student/records",
                   "/student/waitlist", "/student/invitations", "/student/bookings/new"]),
        (lib, ["/rooms", "/devices", "/librarian/rooms", "/librarian/notifications", "/librarian/penalties"]),
    ]:
        for path in paths:
            assert browser.get(path).status_code == 200, path
            assert system.snapshot() == before, path

    # 對照組：館員查 r2 只提醒該房預約，其他房間仍不處理。
    assert lib.get(QUERY, query_string={"date": "2026-12-24", "room_id": "r2"}).status_code == 200
    notice, = system.rows(NotificationRecord)
    assert notice["notification_type"] == "START_REMINDER" and notice["recipient_id"] == "c"
    assert {b["id"]: b["status"] for b in system.rows(Booking)} == {
        "overdue": BookingStatus.BOOKED, "starting": BookingStatus.BOOKED, "ending": BookingStatus.CHECKED_IN,
    }


@pytest.mark.parametrize("path, params", [
    ("/student/rooms", {"start": 11, "end": 12}),
    ("/rooms", {"start_hour": 11, "end_hour": 12}),
    ("/api/rooms", {"start_hour": 11, "end_hour": 12}),
])
def test_rec02_room_slot_search_releases_overdue_booking(system, path, params):
    """REC-02（FR-19、FR-48）：查詢特定房間時段會先處理該範圍的逾時未到場，不殘留占用。"""
    system.book("overdue", (10, 12), actor="b")
    system.book("elsewhere", (14, 16), actor="c", room="r2")
    system.at(10, 30)
    student = system.login("a")
    assert student.get(path, query_string={"date": "2026-12-24", **params}).status_code == 200
    assert {b["id"]: b["status"] for b in system.rows(Booking)} == {
        "overdue": BookingStatus.NO_SHOW, "elsewhere": BookingStatus.BOOKED,
    }
    assert free_rooms(student, 11, 12)["r1"]


def _submit_together(browsers, requests):
    """各自使用已登入的瀏覽器，同時送出預約。"""
    ready = Barrier(len(requests), timeout=30)

    def submit(item):
        browser, data = item
        ready.wait()
        return browser.post("/student/api/bookings", data)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(submit, zip(browsers, requests)))


def test_bk06_five_students_compete_for_the_same_slot(postgres_system):
    """BK-06、NFR-08：五人同時搶同房同時段，只有一筆成立，其餘得到明確拒絕且沒有殘留資料。"""
    system = postgres_system
    actors = ["a", "b", "c", "d", "e"]
    browsers = [system.login(actor) for actor in actors]
    for count, hour in enumerate((8, 12, 16), 1):
        data = {"room_id": "r1", "date": "2026-12-24", "start": hour, "end": hour + 2}
        replies = _submit_together(browsers, [data] * 5)
        assert sorted(r.status_code for r in replies) == [201, 409, 409, 409, 409]
        assert all("占用" in r.json["error"] for r in replies if r.status_code == 409)
        winner = next(i for i, r in enumerate(replies) if r.status_code == 201)
        bookings = {b["id"]: b for b in system.rows(Booking)}
        assert len(bookings) == count
        booking = bookings[replies[winner].json["id"]]
        assert booking["requester_id"] == actors[winner] and booking["status"] == BookingStatus.BOOKED
        notices = system.rows(NotificationRecord)
        assert len(notices) == count
        assert [n["recipient_id"] for n in notices if booking["id"] in n["business_event_key"]] == [actors[winner]]


def test_bk06_adjacent_slots_submitted_together_both_succeed(postgres_system):
    """BK-06：前筆結束等於後筆開始，同時送出時兩筆都成立。"""
    browsers = [postgres_system.login(actor) for actor in ("a", "b")]
    base = {"room_id": "r1", "date": "2026-12-24"}
    replies = _submit_together(browsers, [dict(base, start=10, end=12), dict(base, start=12, end=14)])
    assert [r.status_code for r in replies] == [201, 201]
    assert [b["status"] for b in postgres_system.rows(Booking)] == [BookingStatus.BOOKED] * 2
