"""NFR-03：SQLite 與 PostgreSQL 自動測試，50 名學生、10 間房、1,000 筆不同狀態預約的正確性抽查。"""

from collections import Counter

import pytest

from app.models import (
    Booking, BookingParticipant, BookingStatus, RoomOpenSchedule, Student, StudyRoom,
)

BOOK = "/student/api/bookings"
QUERY = "/api/librarian/bookings"
ACTIVE = {BookingStatus.BOOKED, BookingStatus.CHECKED_IN}
PAST = (BookingStatus.COMPLETED, BookingStatus.NO_SHOW, BookingStatus.CANCELLED)
FUTURE = (BookingStatus.BOOKED, BookingStatus.PENDING_CONFIRMATION, BookingStatus.CANCELLED)


@pytest.fixture(params=["sqlite", "postgresql"])
def dataset(request):
    """每日 10 間房 × 7 個兩小時時段，自 11 天前起。現在為 12/24 09:00。"""
    system = request.getfixturevalue("system" if request.param == "sqlite" else "postgres_system")
    students = ["a", "b", "c", "d", "e"] + [f"s{i:02}" for i in range(6, 51)]
    rooms = [f"r{i}" for i in range(1, 11)]
    system.add(
        *[Student(id=k, student_id=f"no-{k}", name=k, email=f"{k}@example.test", password_hash="unused")
          for k in students[5:]],
        *[StudyRoom(id=k, name=f"房 {k}", capacity=4) for k in rooms[3:]],
    )
    system.add(*[
        RoomOpenSchedule(room_id=room, day_of_week=day, open_hour=8, close_hour=22)
        for room in rooms for day in range(7) if not (day == 3 and room in rooms[:3])
    ])
    records = []
    for n in range(1000):
        day, rest = divmod(n, 70)
        day -= 11
        hour, room = 8 + 2 * (rest // 10), rooms[rest % 10]
        if day == 0 and hour == 8:
            status = BookingStatus.CHECKED_IN
        else:
            status = (PAST if day < 0 else FUTURE)[n % 3]
        records.append(dict(
            id=f"n{n:04}", room_id=room, requester_id=students[n % 50], status=status,
            start=24 * day + hour, member=students[(n + 7) % 50],
        ))
    system.add(*[
        Booking(
            id=r["id"], room_id=r["room_id"], requester_id=r["requester_id"], status=r["status"],
            start_time=system.slot(r["start"], r["start"] + 2).start,
            end_time=system.slot(r["start"], r["start"] + 2).end,
            participants=[BookingParticipant(student_id=r["member"])],
        ) for r in records
    ])
    system.at(9)
    return system, records


def test_nfr03_queries_rules_and_management_stay_correct(dataset):
    """NFR-03：空房、個人紀錄、合法／衝突預約、館員查詢與報到。"""
    system, records = dataset
    assert len(system.rows(Student)) == 50 and len(system.rows(StudyRoom, is_active=True)) == 10
    stored = system.rows(Booking)
    assert len(stored) == 1000 and {b["status"] for b in stored} == set(BookingStatus)
    student, lib = system.login("a"), system.login("lib")

    # 空房查詢：每個時段都與原始資料推算結果相同。
    for hour in range(10, 22, 2):
        busy = {r["room_id"] for r in records if r["start"] == hour and r["status"] in ACTIVE}
        assert 0 < len(busy) < 10
        result = student.get("/api/rooms", query_string={
            "date": "2026-12-24", "start_hour": hour, "end_hour": hour + 2,
        }).json["rooms"]
        assert {r["id"] for r in result if not r["available"]} == busy and len(result) == 10
        page = student.get(f"/student/rooms?date=2026-12-24&start={hour}&end={hour + 2}").text
        assert f"{10 - len(busy)} / 10 間空閒" in page

    # 個人紀錄：逐頁讀完，不遺漏、不重複，也不含他人紀錄。
    mine, page, more = [], 1, True
    while more:
        data = student.get(f"/student/api/records?page={page}").json
        mine += data["records"]
        page, more = page + 1, data["has_next"]
    expected = {r["id"]: r["status"].value for r in records if "a" in (r["requester_id"], r["member"])}
    assert len(mine) == len(expected) == 40 and {r["id"]: r["status"] for r in mine} == expected

    # 館員查詢：日期與房間條件，預約者與狀態正確。
    for room in ("r1", "r10"):
        found = lib.get(QUERY, query_string={"date": "2026-12-26", "room_id": room}).json["bookings"]
        assert {(b["id"], b["requester_id"], b["status"]) for b in found} == {
            (r["id"], r["requester_id"], r["status"].value)
            for r in records if r["room_id"] == room and 48 <= r["start"] < 72
        }

    # 合法與衝突預約：選擇明日的空房與已占用房間。
    slots = [r for r in records if r["start"] == 34]
    busy = next(r["room_id"] for r in slots if r["status"] == BookingStatus.BOOKED)
    free = next(r["room_id"] for r in slots if r["status"] == BookingStatus.CANCELLED)
    data = {"date": "2026-12-25", "start": 10, "end": 12}
    conflict = student.post(BOOK, dict(data, room_id=busy))
    assert conflict.status_code == 409 and "占用" in conflict.json["error"]
    created = student.post(BOOK, dict(data, room_id=free))
    assert created.status_code == 201
    assert student.post(BOOK, dict(data, room_id=free)).status_code == 409
    assert len(system.rows(Booking)) == 1001

    # 管理操作只影響指定的那一筆。
    target = next(r["id"] for r in records if r["start"] == 10 and r["status"] == BookingStatus.BOOKED)
    system.at(10)
    assert lib.post(f"{QUERY}/{target}/check-in").status_code == 200
    changes = Counter(
        b["id"] for b in system.rows(Booking)
        if b["id"] != created.json["id"] and b["status"] != next(r["status"] for r in records if r["id"] == b["id"])
    )
    assert changes == {target: 1}
