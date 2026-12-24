"""A08 / PR 4。實際邀請、候補、取消遞補及 CSRF，web 替代尚未整合的共用服務。"""

import re
from dataclasses import dataclass
from datetime import timedelta
from html import unescape
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import (
    Booking, BookingStatus, NotificationRecord, WaitlistEntry, WaitlistParticipant, WaitlistStatus,
)
from app.services import auth_service, booking_lifecycle_service as lifecycle, waitlist_service

QUEUE = "/student/api/waitlist"
BOOK = "/student/api/bookings"
SLOT = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}
JOIN = dict(SLOT, agree_to_waitlist=True)


def student(web, actor):
    web.auth.side_effect = None
    web.auth.return_value = auth_service.SessionIdentity("test", "STUDENT", actor)


@pytest.fixture
def headers(web):
    return {"X-CSRFToken": web.client.get(QUEUE).json["csrf_token"]}


@pytest.fixture
def occupied(app, slot):
    with app.app_context():
        period = slot(10, 14)
        db.session.add(Booking(
            id="busy", room_id="r1", requester_id="b", start_time=period.start, end_time=period.end,
            status=BookingStatus.BOOKED,
        ))
        db.session.commit()


def join(web, headers, **fields):
    result = web.client.post(QUEUE, json=dict(JOIN, **fields), headers=headers)
    assert result.status_code == 201 and result.json["status"] == "WAITING"
    return result.json["id"]


def test_search_preview_join_withdraw_history_and_no_promotion(web, headers, occupied):
    client = web.client
    search = client.get("/student/rooms?date=2026-12-24&start=10&end=12")
    assert "其他預約者" not in search.text
    url = unescape(re.search(r'href="([^"]+)" aria-label="查看 R101 候補條件"', search.text)[1])
    assert {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()} == {k: str(v) for k, v in SLOT.items()}
    page = client.get(url)
    assert page.status_code == 200 and "放棄候補" in page.text and "發起邀請" in page.text
    assert "其他預約者" not in page.text and "busy" not in page.text
    assert client.get(QUEUE).json["waitlist"] == []
    action = re.search(r'<form method="post" action="([^"]+)"', page.text)[1]
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]+)"', page.text))
    result = client.post(action, data=dict(fields, agree_to_waitlist="1"), follow_redirects=True)
    assert result.history[0].status_code == 303 and "尚未取得預約" in result.text
    assert "候補中" in result.text and "加入時間" in result.text
    target = re.search(r'action="([^"]+/withdraw)"', result.text)[1]
    assert target in client.get("/student/records").text
    reply = client.post(target, headers=headers, follow_redirects=True)
    assert "已退出" in reply.text and target not in reply.text
    assert client.post(target, headers=headers).status_code == 409
    student(web, "b")
    assert client.post(BOOK + "/busy/cancel", json={}, headers=headers).status_code == 200
    student(web, "a")
    assert [r["status"] for r in client.get("/student/api/records").json["records"]] == ["WITHDRAWN"]


def test_offer_only_when_room_is_sole_conflict(web, headers, occupied):
    client = web.client
    html = client.post("/student/bookings", data=SLOT, headers=headers)
    assert html.status_code == 409 and "申請單人候補" in html.text
    assert client.post(BOOK, json=SLOT, headers=headers).json["can_waitlist"] is True
    student(web, "c")  # 測試資料中的停權學生
    denied = client.post(BOOK, json=SLOT, headers=headers)
    assert denied.status_code == 409 and "can_waitlist" not in denied.json
    preview = client.get("/student/waitlist/new", query_string=SLOT)
    assert preview.status_code == 409 and "確認加入候補" not in preview.text
    assert client.post(QUEUE, json=JOIN, headers=headers).status_code == 409
    assert client.get(QUEUE).json["waitlist"] == []


@pytest.mark.parametrize("changes", [
    {"agree_to_waitlist": False}, {"agree_to_waitlist": "true"}, {"agree_to_waitlist": 1},
    {"requester_id": "b"}, {"participants": ["b"]}, {"application_id": "busy"},
    {"start": 6}, {"end": 15}, {"start": "10:30"}, {"room_id": None},
])
def test_invalid_or_forged_join_rejected_before_reconcile(web, headers, occupied, changes):
    assert web.client.post(QUEUE, json=dict(JOIN, **changes), headers=headers).status_code == 400
    web.reconcile.assert_not_called()
    assert web.client.get(QUEUE).json["waitlist"] == []


def test_multiple_promotions_recheck_occupancy_and_keep_skip_reason(web, headers, occupied, now):
    first = join(web, headers)
    web.clock.now.return_value = now + timedelta(seconds=1)
    second = join(web, headers, start=11, end=13)
    web.clock.now.return_value = now + timedelta(seconds=2)
    third = join(web, headers, start=12, end=14)
    student(web, "b")
    assert web.client.post(BOOK + "/busy/cancel", json={}, headers=headers).status_code == 200
    student(web, "a")
    rows = {row["id"]: row for row in web.client.get(QUEUE).json["waitlist"]}
    assert rows[first]["status"] == rows[third]["status"] == "PROMOTED"
    assert rows[second]["status"] == "WAITING" and "占用" in rows[second]["reason"]
    assert "上次未遞補原因" in web.client.get("/student/waitlist").text
    assert web.client.post(f"{QUEUE}/{first}/withdraw", json={}, headers=headers).status_code == 409
    records = web.client.get("/student/api/records").json["records"]
    assert sorted((r["start"][11:16], r["end"][11:16]) for r in records if r["status"] == "BOOKED") == [
        ("10:00", "12:00"), ("12:00", "14:00"),
    ]


def test_group_invitation_waitlist_cancel_promote_and_records(app, web, headers, occupied):
    client = web.client
    result = client.post(BOOK, json=dict(SLOT, invitees=["c@example.test"], agree_to_waitlist=True),
                         headers=headers)
    assert result.json["status"] == "PENDING_CONFIRMATION"
    assert client.get(QUEUE).json["waitlist"] == []
    student(web, "c")
    row, = client.get("/student/api/invitations").json["invitations"]
    url = f"/student/api/invitations/{row['pending_invitation_id']}/accept"
    assert client.post(url, json={}, headers=headers).json["waitlisted"]
    assert client.get(QUEUE).json["waitlist"] == []
    student(web, "a")
    waiting, = client.get(QUEUE).json["waitlist"]
    assert waiting["participants"] == ["c"] and waiting["status"] == "WAITING"
    assert "全組" in client.get("/student/waitlist").text
    student(web, "c")
    assert client.post(f"{QUEUE}/{waiting['id']}/withdraw", json={}, headers=headers).status_code == 404
    student(web, "b")
    assert client.post(BOOK + "/busy/cancel", json={}, headers=headers).status_code == 200
    for actor in ("a", "c"):
        student(web, actor)
        records = client.get("/student/api/records").json["records"]
        booked, = [r for r in records if r["status"] == "BOOKED"]
        assert booked["participants"] == ["c"] and booked["requester"] == "a"
        assert any(r["status"] == "PROMOTED" for r in records) == (actor == "a")
    with app.app_context():
        for kind in ("WAITLIST_JOINED", "WAITLIST_PROMOTED"):
            assert sorted(db.session.scalars(select(NotificationRecord.recipient_id).where(
                NotificationRecord.notification_type == kind
            ))) == ["a", "c"]


@pytest.fixture
def scoped_expiry(web, monkeypatch):
    # 共用服務尚未支援精確候補範圍，只在測試提供約定的介面。
    if not hasattr(lifecycle.ReconcileScope, "waitlist_ids"):
        @dataclass(frozen=True)
        class Scope(lifecycle.ReconcileScope):
            waitlist_ids: tuple[str, ...] | None = None

        monkeypatch.setattr(lifecycle, "ReconcileScope", Scope)

    def reconcile(scope, *, now, session):
        assert scope.booking_ids == () and scope.room_ids is None
        return waitlist_service.expire_overdue_waitlist_entries(
            waitlist_ids=scope.waitlist_ids, now=now, session=session
        )

    web.reconcile.side_effect = reconcile


@pytest.mark.parametrize("trigger", ["view", "withdraw"])
def test_expiry_only_for_target_once(app, web, headers, slot, occupied, scoped_expiry, trigger):
    key = join(web, headers)
    with app.app_context():
        db.session.add(WaitlistParticipant(waitlist_entry_id=key, student_id="c"))
        db.session.add(WaitlistEntry(
            id="unrelated", requester_id="b", room_id="r1",
            start_time=slot(10, 11).start, end_time=slot(10, 11).end,
        ))
        db.session.commit()
    web.clock.now.return_value = slot(10, 12).start
    withdraw = f"{QUEUE}/{key}/withdraw"
    if trigger == "withdraw":
        assert web.client.post(withdraw, json={}, headers=headers).status_code == 409
    for _ in range(2):
        row, = web.client.get(QUEUE).json["waitlist"]
        assert row["status"] == "EXPIRED"
    assert web.client.post(withdraw, json={}, headers=headers).status_code == 409
    assert web.reconcile.call_count == 1 and web.reconcile.call_args.args[0].waitlist_ids == (key,)
    assert web.dispatch.call_count == 1 and len(web.dispatch.call_args.args[0]) == 2
    with app.app_context():
        assert db.session.get(WaitlistEntry, "unrelated").status == WaitlistStatus.WAITING
        assert sorted(db.session.scalars(select(NotificationRecord.recipient_id))) == ["a", "c"]


def test_missing_scope_support_never_falls_back_to_entire_room(web, headers, occupied, slot, monkeypatch):
    key = join(web, headers)
    web.clock.now.return_value = slot(10, 12).start
    monkeypatch.setattr(lifecycle, "ReconcileScope", object)
    assert web.client.get(QUEUE).status_code == 503
    assert web.client.post(f"{QUEUE}/{key}/withdraw", json={}, headers=headers).status_code == 503
    web.reconcile.assert_not_called()


@pytest.mark.parametrize("failure", ["enqueue", "dispatch"])
def test_promotion_atomicity_and_delivery_failure(app, web, headers, occupied, failure):
    key = join(web, headers)
    student(web, "b")
    if failure == "enqueue":
        web.deps.enqueue.side_effect = OperationalError("", {}, Exception("private"))
    else:
        web.dispatch.side_effect = RuntimeError("private")
    response = web.client.post(BOOK + "/busy/cancel", json={}, headers=headers)
    assert response.status_code == (503 if failure == "enqueue" else 200)
    assert "private" not in response.text
    with app.app_context():
        booking = db.session.get(Booking, "busy")
        entry = db.session.get(WaitlistEntry, key)
        if failure == "enqueue":
            assert booking.status == BookingStatus.BOOKED and entry.status == WaitlistStatus.WAITING
            assert db.session.scalar(select(Booking).where(Booking.requester_id == "a")) is None
            web.dispatch.assert_not_called()
        else:
            assert booking.status == BookingStatus.CANCELLED and entry.status == WaitlistStatus.PROMOTED
            assert db.session.scalar(select(Booking).where(Booking.requester_id == "a")).status == BookingStatus.BOOKED


def test_paginated_waitlist_only_for_requester(app, web, slot):
    with app.app_context():
        for i in range(12):
            db.session.add(WaitlistEntry(
                id=f"item-{i:02d}", requester_id="a" if i < 11 else "b", room_id="r1",
                start_time=slot(23, 25).start, end_time=slot(23, 25).end, status=WaitlistStatus.WITHDRAWN,
            ))
        db.session.commit()
    first = web.client.get(QUEUE).json
    last = web.client.get(QUEUE + "?page=2").json
    assert first["has_next"] and not last["has_next"]
    assert {r["id"] for r in first["waitlist"] + last["waitlist"]} == {f"item-{i:02d}" for i in range(11)}
    html = web.client.get("/student/waitlist").text
    assert "/student/waitlist?page=2" in html and "隔日 01:00" in html
    assert web.client.get(QUEUE + "?page=0").status_code == 400


def test_recheck_overlap_duplicates_opening_and_stale_preview(web, headers, occupied):
    client = web.client
    assert client.post(QUEUE, json=SLOT, headers=headers).status_code == 400
    assert client.post(QUEUE, json=dict(JOIN, start=8, end=10), headers=headers).status_code == 409
    web.deps.schedule.return_value = False
    assert client.post(QUEUE, json=JOIN, headers=headers).status_code == 409
    assert "查看 R101 候補條件" not in client.get("/student/rooms?date=2026-12-24&start=10&end=12").text
    web.deps.schedule.return_value = True
    join(web, headers, start=9, end=11)
    assert client.post(QUEUE, json=dict(JOIN, start=9, end=11), headers=headers).status_code == 409
    assert client.get("/student/waitlist/new", query_string=SLOT).status_code == 200
    student(web, "b")
    assert client.post(BOOK + "/busy/edit", json=dict(SLOT, room_id="r2"), headers=headers).status_code == 200
    student(web, "a")
    assert client.post(QUEUE, json=JOIN, headers=headers).status_code == 409
    assert [r["status"] for r in client.get(QUEUE).json["waitlist"]] == ["WAITING"]


def test_owner_only_and_csrf(web, headers, occupied):
    assert web.client.post(QUEUE, json=JOIN).status_code == 400
    key = join(web, headers)
    url = f"{QUEUE}/{key}/withdraw"
    assert web.client.get(url).status_code == 405
    assert web.client.post(url, json={}).status_code == 400
    assert web.client.post(url, json={"actor_id": "a"}, headers=headers).status_code == 400
    student(web, "b")
    assert web.client.get(QUEUE + "?requester_id=a").json["waitlist"] == []
    assert web.client.post(url, json={}, headers=headers).status_code == 404
    web.auth.return_value = auth_service.SessionIdentity("lib", "LIBRARIAN")
    assert web.client.get(QUEUE).status_code == 403
    assert web.client.post(url, json={}, headers=headers).status_code == 403
    web.auth.side_effect = auth_service.AuthError(401, "INVALID", "登入已失效")
    assert web.client.post(QUEUE, json=JOIN, headers=headers).status_code == 401
    web.reconcile.assert_not_called()
