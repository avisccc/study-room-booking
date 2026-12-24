"""A06 與 PR 3。使用真實 A01～A05 服務、Flask Session 與 CSRF，C 介面由 web 替代。"""

import re
from dataclasses import dataclass
from datetime import timedelta
from html import unescape
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import (
    Booking, BookingInvitation, BookingParticipant, BookingStatus, InvitationStatus,
    NotificationRecord, WaitlistEntry, WaitlistParticipant, WaitlistStatus,
)
from app.services import auth_service, invitation_service, room_service

RECORDS = "/student/api/records"
CREATE = "/student/api/bookings"
DATA = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}


@pytest.fixture
def headers(web):
    response = web.client.get(RECORDS)
    assert response.status_code == 200
    return {"X-CSRFToken": response.json["csrf_token"]}


def seed(app, period, *, actor="a", room="r1", key="mine", status=BookingStatus.BOOKED,
         participants=(), invitees=()):
    with app.app_context():
        db.session.add(Booking(
            id=key, room_id=room, requester_id=actor, start_time=period.start, end_time=period.end,
            status=status, participants=[BookingParticipant(student_id=i) for i in participants],
            invitations=[BookingInvitation(invitee_id=i) for i in invitees],
        ))
        db.session.commit()


def submit_form(client, path, **data):
    response = client.get(path)
    assert response.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]
    target = re.search(r'<form method="post" action="([^"]+)"', response.text)[1]
    return client.post(target, data=dict(data, csrf_token=token), follow_redirects=True)


def test_student_search_create_view_modify_cancel_history(app, web):
    client = web.client
    search = client.get("/student/rooms?date=2026-12-24&start=10&end=12")
    link = unescape(re.search(r'href="([^"]+)" aria-label="預約 R101"', search.text)[1])
    form = client.get(link).text
    assert 'value="r1" selected' in form and 'value="12" selected' in form
    created = submit_form(client, link, **DATA)
    assert created.status_code == 200 and created.history[0].status_code == 303
    assert "預約已成立" in created.text and "已預約" in created.text and "R101" in created.text
    edit = re.search(r'href="([^"]+/edit)"', created.text)[1]
    updated = submit_form(client, edit, **dict(DATA, room_id="r2", start=23, end=25))
    assert "預約已修改" in updated.text and "R102" in updated.text and "隔日 01:00" in updated.text
    assert 'value="25" selected' in client.get(edit).text
    cancel = re.search(r'href="([^"]+/cancel)"', updated.text)[1]
    cancelled = submit_form(client, cancel)
    assert "預約已取消" in cancelled.text and "已取消" in cancelled.text
    assert "/edit" not in cancelled.text and "/cancel" not in cancelled.text
    with app.app_context():
        assert db.session.scalars(select(Booking)).one().status == BookingStatus.CANCELLED
        assert sorted(db.session.scalars(select(NotificationRecord.notification_type))) == [
            "BOOKING_CANCELLED", "BOOKING_CONFIRMED", "BOOKING_MODIFIED",
        ]
    assert web.dispatch.call_count == 3


def test_room_view_and_boolean_schedule_contract(web, headers, monkeypatch):
    # C 的 c-auth-rooms 使用 RoomFilter、RoomView.schedules 與布林開放結果。
    @dataclass(frozen=True)
    class RoomFilter:
        min_capacity: int | None = None
        equipment_tags: tuple[str, ...] = ()
        include_inactive: bool = False

    monkeypatch.setattr(room_service, "RoomFilter", RoomFilter, raising=False)
    web.rooms.side_effect = None
    web.rooms.return_value = [SimpleNamespace(
        id="r1", name="R101", capacity=4, equipment_tags=("monitor",), is_active=True,
        schedules=(SimpleNamespace(specific_date=None, day_of_week=3, open_hour=8, close_hour=22),),
    )]
    web.deps.schedule.return_value = True
    response = web.client.get("/student/rooms?date=2026-12-24&start=10&end=12&equipment=monitor")
    assert "08:00–22:00" in response.text and "1 / 1 間空閒" in response.text
    assert web.rooms.call_args.args == (RoomFilter(equipment_tags=("monitor",)),)
    web.deps.schedule.return_value = False
    assert web.client.post(CREATE, json=DATA, headers=headers).status_code == 409
    web.deps.schedule.return_value = True
    assert web.client.post(CREATE, json=DATA, headers=headers).status_code == 201


@pytest.mark.parametrize("path", [CREATE, CREATE + "/mine/edit", CREATE + "/mine/cancel"])
@pytest.mark.parametrize("token", [None, "tampered"])
def test_writes_require_csrf(app, web, slot, path, token):
    seed(app, slot(10, 12))
    response = web.client.post(path, json=DATA, headers={"X-CSRFToken": token} if token else {})
    assert response.status_code == 400 and "error" in response.json
    web.reconcile.assert_not_called()
    web.deps.enqueue.assert_not_called()


@pytest.mark.parametrize("role", ["revoked", "librarian"])
def test_revoked_or_wrong_role_even_with_valid_csrf(web, headers, role):
    if role == "revoked":
        web.client.set_cookie("student_test", "revoked")
    else:
        web.auth.side_effect = None
        web.auth.return_value = auth_service.SessionIdentity("id", "LIBRARIAN")
    for response in (web.client.get(RECORDS), web.client.post(CREATE, json=DATA, headers=headers)):
        assert response.status_code == (401 if role == "revoked" else 403)
        assert "error" in response.json
    web.deps.enqueue.assert_not_called()


@pytest.mark.parametrize("data", [
    {}, [], dict(DATA, end=10), dict(DATA, end=15), dict(DATA, start="10:30"),
    dict(DATA, room_id=None), dict(DATA, requester_id="b"), dict(DATA, participants=["b"]),
])
def test_bad_input_or_forged_identity_never_writes(app, web, headers, data):
    assert web.client.post(CREATE, json=data, headers=headers).status_code == 400
    with app.app_context():
        assert db.session.scalar(select(Booking)) is None
    web.reconcile.assert_not_called()


@pytest.mark.parametrize("relation", ["unrelated", "invited", "participant"])
def test_other_students_cannot_operate_even_as_members(app, web, headers, slot, relation):
    seed(app, slot(10, 11), actor="b", participants=["a"] if relation == "participant" else (),
         invitees=["a"] if relation == "invited" else ())
    for action in ("edit", "cancel"):
        assert web.client.get(f"/student/bookings/mine/{action}").status_code == 404
        response = web.client.post(f"{CREATE}/mine/{action}", json=DATA, headers=headers)
        assert response.status_code == 404 and "其他預約者" not in response.text
    html = web.client.get("/student/records").text
    assert "/mine/edit" not in html and "/mine/cancel" not in html
    rows = web.client.get(RECORDS + "?student_db_id=b").json["records"]
    if relation == "unrelated":
        assert not rows and "其他預約者" not in html
    else:
        assert rows[0]["roles"] == (["受邀者"] if relation == "invited" else ["參與者"])
    web.reconcile.assert_not_called()
    web.deps.enqueue.assert_not_called()


def test_records_merge_roles_and_show_only_own_waitlist(app, web, slot):
    seed(app, slot(10, 12), actor="b", invitees=["a"], participants=["a"])
    with app.app_context():
        db.session.scalars(select(BookingInvitation)).one().status = InvitationStatus.ACCEPTED
        for actor, member in (("a", "c"), ("c", "a")):
            db.session.add(WaitlistEntry(
                id="queue-" + actor, room_id="r3", requester_id=actor,
                start_time=slot(11, 12).start, end_time=slot(11, 12).end,
                participants=[WaitlistParticipant(student_id=member)],
            ))
        db.session.commit()
    response = web.client.get(RECORDS)
    rows = {r["id"]: r for r in response.json["records"]}
    assert set(rows) == {"mine", "queue-a"} and len(response.json["records"]) == 2
    assert rows["mine"]["roles"] == ["受邀者", "參與者"]
    assert rows["mine"]["invitations"] == [{"name": "a", "status": "ACCEPTED"}]
    assert rows["queue-a"]["participants"] == ["c"] and rows["queue-a"]["status"] == "WAITING"
    assert "example.test" not in response.text and "no-b" not in response.text
    html = web.client.get("/student/records").text
    assert "受邀者、參與者" in html and "已接受" in html and "候補中" in html


def test_records_stable_pagination_and_invalid_pages(app, web, slot):
    for n in range(11):
        seed(app, slot(9, 10), key=str(n), status=BookingStatus.COMPLETED)
    first = web.client.get(RECORDS).json
    second = web.client.get(RECORDS + "?page=2").json
    assert first["has_next"] and not second["has_next"]
    assert len(first["records"]) == 10 and len(second["records"]) == 1
    assert len({r["id"] for r in first["records"] + second["records"]}) == 11
    assert "上一頁" in web.client.get("/student/records?page=2").text
    for page in ("0", "-1", "bad"):
        assert web.client.get(RECORDS + "?page=" + page).status_code == 400


def test_api_resubmissions_do_not_create_extra_notifications(app, web, headers):
    def post(suffix, data):
        return web.client.post(CREATE + suffix, json=data, headers=headers)

    created = post("", DATA)
    assert created.status_code == 201 and created.json["status"] == "BOOKED"
    assert post("", DATA).status_code == 409
    key = created.json["id"]
    changed = dict(DATA, room_id="r2")
    for action, payload in (("edit", changed), ("cancel", {})):
        assert post(f"/{key}/{action}", payload).status_code == 200
        assert post(f"/{key}/{action}", payload).status_code == 409
    assert web.dispatch.call_count == 3
    with app.app_context():
        assert len(db.session.scalars(select(NotificationRecord)).all()) == 3
        assert db.session.scalars(select(Booking)).one().status == BookingStatus.CANCELLED


@pytest.mark.parametrize("action", ["edit", "cancel"])
@pytest.mark.parametrize("seconds", [0, 1])
def test_three_hour_boundary_and_members_preserved(app, web, slot, headers, now, action, seconds):
    seed(app, slot(9, 11), participants=["c"])
    web.clock.now.return_value = now + timedelta(seconds=seconds)
    data = dict(DATA, room_id="r2") if action == "edit" else {}
    response = web.client.post(f"{CREATE}/mine/{action}", json=data, headers=headers)
    assert response.status_code == (409 if seconds else 200)
    with app.app_context():
        booking = db.session.get(Booking, "mine")
        assert booking.room_id == ("r2" if action == "edit" and not seconds else "r1")
        assert booking.status == (BookingStatus.CANCELLED if action == "cancel" and not seconds else BookingStatus.BOOKED)
        assert [p.student_id for p in booking.participants] == ["c"]
        recipients = set(db.session.scalars(select(NotificationRecord.recipient_id)))
        assert recipients == (set() if seconds else {"a", "c"})


@pytest.mark.parametrize("failure", ["deadline", "conflict", "quota"])
def test_failed_edit_leaves_original_intact(app, web, slot, headers, failure):
    seed(app, slot(10, 11))
    data = dict(DATA, room_id="r2")
    if failure == "deadline":
        data.update(start=8, end=10)
    elif failure == "conflict":
        seed(app, slot(11, 13), actor="b", key="busy", room="r2")
    else:
        seed(app, slot(13, 17), key="first")
        seed(app, slot(17, 20), key="second")
    response = web.client.post(CREATE + "/mine/edit", json=data, headers=headers)
    assert response.status_code == 409
    with app.app_context():
        booking = db.session.get(Booking, "mine")
        assert booking.room_id == "r1" and booking.end_time == slot(10, 11).end.replace(tzinfo=None)
        assert booking.status == BookingStatus.BOOKED
    web.deps.enqueue.assert_not_called()


@pytest.mark.parametrize("at_start", [False, True])
def test_pending_cancel_and_preserve_expiry_on_denial(app, web, headers, slot, at_start):
    period = slot(10, 11)
    seed(app, period, status=BookingStatus.PENDING_CONFIRMATION, invitees=["b", "c"])
    assert web.client.get("/student/bookings/mine/edit").status_code == 409
    assert web.client.post(CREATE + "/mine/edit", json=DATA, headers=headers).status_code == 409
    assert "取消後重新建立" in web.client.get("/student/records").text
    web.clock.now.return_value = period.start - timedelta(seconds=0 if at_start else 1)

    def reconcile(scope, *, now, session):
        assert scope.booking_ids == ("mine",)
        return invitation_service.expire_overdue_pending_bookings(
            booking_ids=scope.booking_ids, now=now, session=session
        )

    web.reconcile.side_effect = reconcile
    response = web.client.post(CREATE + "/mine/cancel", json={}, headers=headers)
    assert response.status_code == (409 if at_start else 200)
    assert web.reconcile.call_count == int(at_start)
    with app.app_context():
        booking = db.session.get(Booking, "mine")
        assert booking.status == BookingStatus.CANCELLED and ("逾期" in booking.status_reason) == at_start
        assert all(i.status == InvitationStatus.CLOSED for i in booking.invitations)
    web.dispatch.assert_called_once()
    assert len(web.dispatch.call_args.args[0]) == 3


def test_quota_and_overlap_scoped_before_rejected_write_still_commit(app, web, slot, headers):
    seed(app, slot(5, 9), actor="b", key="overlap")
    seed(app, slot(4, 8), room="r3", key="quota")
    seed(app, slot(5, 9), actor="b", room="r2", key="other")
    seed(app, slot(8, 9), actor="b", key="busy")

    def reconcile(scope, *, now, session):
        assert set(scope.booking_ids) == {"overlap", "quota"} and scope.room_ids is None
        for key in scope.booking_ids:
            session.get(Booking, key).status = BookingStatus.NO_SHOW
        return SimpleNamespace(enqueued_notification_ids=["notice"])

    web.reconcile.side_effect = reconcile
    response = web.client.post(CREATE, json=dict(DATA, start=7, end=9), headers=headers)
    assert response.status_code == 409 and "占用" in response.json["error"]
    with app.app_context():
        assert db.session.get(Booking, "overlap").status == BookingStatus.NO_SHOW
        assert db.session.get(Booking, "quota").status == BookingStatus.NO_SHOW
        assert db.session.get(Booking, "other").status == BookingStatus.BOOKED
    assert web.dispatch.call_args.args[0] == ("notice",)


@pytest.mark.parametrize("failure", ["enqueue", "dispatch"])
def test_only_delivery_failure_preserves_booking(app, web, headers, failure):
    if failure == "enqueue":
        web.deps.enqueue.side_effect = OperationalError("", {}, Exception("sensitive"))
    else:
        web.dispatch.side_effect = RuntimeError("sensitive")
    response = web.client.post(CREATE, json=DATA, headers=headers)
    assert response.status_code == (503 if failure == "enqueue" else 201)
    assert "sensitive" not in response.text
    with app.app_context():
        assert (db.session.scalar(select(Booking)) is not None) == (failure == "dispatch")
        assert (db.session.scalar(select(NotificationRecord)) is not None) == (failure == "dispatch")
    assert web.dispatch.call_count == int(failure == "dispatch")


def test_formal_cancel_promotes_whole_group_and_keeps_personal_history(app, web, headers, slot):
    period = slot(10, 12)
    seed(app, period)
    with app.app_context():
        db.session.add(WaitlistEntry(
            id="queue", requester_id="b", room_id="r1", start_time=period.start, end_time=period.end,
            participants=[WaitlistParticipant(student_id="c")],
        ))
        db.session.commit()
    response = web.client.post(CREATE + "/mine/cancel", json={}, headers=headers)
    assert response.status_code == 200 and response.json["status"] == "CANCELLED"
    assert len(web.dispatch.call_args.args[0]) == 3
    assert [r["id"] for r in web.client.get(RECORDS).json["records"]] == ["mine"]
    web.auth.side_effect = None
    web.auth.return_value = auth_service.SessionIdentity("new-session", "STUDENT", "b")
    rows = web.client.get(RECORDS).json["records"]
    assert {r["status"] for r in rows} == {"PROMOTED", "BOOKED"}
    assert all(r["participants"] == ["c"] for r in rows)
    assert "mine" not in {r["id"] for r in rows}


def test_records_expire_only_visible_invitations_once(app, web, slot):
    period = slot(10, 12)
    for key, invited in (("mine", "a"), ("other", "c")):
        seed(app, period, key=key, actor="b", status=BookingStatus.PENDING_CONFIRMATION, invitees=[invited])
    web.clock.now.return_value = period.start

    def reconcile(scope, *, now, session):
        assert scope.booking_ids == ("mine",)
        return invitation_service.expire_overdue_pending_bookings(
            booking_ids=scope.booking_ids, now=now, session=session
        )

    web.reconcile.side_effect = reconcile
    for _ in range(2):
        record, = web.client.get(RECORDS).json["records"]
        assert record["status"] == "CANCELLED" and record["invitations"][0]["status"] == "CLOSED"
    web.reconcile.assert_called_once()
    web.dispatch.assert_called_once()
    with app.app_context():
        assert db.session.get(Booking, "other").status == BookingStatus.PENDING_CONFIRMATION
