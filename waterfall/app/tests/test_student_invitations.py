"""A07 / INV-01～03。web 替代 C 介面，邀請、成立、遞補與 CSRF 走實際程式。"""

import re
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.extensions import db
from app.models import (
    Booking, BookingStatus, InvitationStatus, NotificationRecord, StudyRoom, WaitlistEntry,
)
from app.services import auth_service, invitation_service

CREATE = "/student/api/bookings"
INBOX = "/student/api/invitations"
DATA = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}


def student(web, actor):
    web.auth.side_effect = None
    web.auth.return_value = auth_service.SessionIdentity("login", "STUDENT", actor)


@pytest.fixture
def headers(web):
    def reconcile(scope, *, now, session):
        return invitation_service.expire_overdue_pending_bookings(
            booking_ids=scope.booking_ids, now=now, session=session
        )

    web.reconcile.side_effect = reconcile
    return {"X-CSRFToken": web.client.get(INBOX).json["csrf_token"]}


def invite(web, headers, *keys, consent=False):
    response = web.client.post(
        CREATE, json=dict(DATA, invitees=list(keys), agree_to_waitlist=consent), headers=headers
    )
    assert response.status_code == 201 and response.json["status"] == "PENDING_CONFIRMATION"
    return response.json["id"]


def pending(web, actor):
    student(web, actor)
    row, = web.client.get(INBOX).json["invitations"]
    return f"{INBOX}/{row['pending_invitation_id']}"


def test_form_to_inbox_to_records(web, headers):
    client = web.client
    form = client.get("/student/bookings/new").text
    assert 'name="invitees"' in form and 'name="agree_to_waitlist"' in form
    token = re.search(r'name="csrf_token" value="([^"]+)"', form)[1]
    result = client.post("/student/bookings", data=dict(
        DATA, csrf_token=token, invitees="no-b，\nc@example.test", agree_to_waitlist="1",
    ), follow_redirects=True)
    assert result.history[0].status_code == 303
    assert "尚未占房" in result.text and "已同意" in result.text and "/edit" not in result.text
    assert client.get(INBOX).json["invitations"] == []
    student(web, "b")
    assert "回覆邀請" in client.get("/student/records").text
    page = client.get("/student/invitations").text
    assert "R101" in page and "全組將轉入候補" in page and "example.test" not in page
    accept = re.search(r'action="([^"]+/accept)"', page)[1]
    reply = client.post(accept, data={"csrf_token": token}, follow_redirects=True)
    assert reply.history[0].status_code == 303
    assert "仍待其他受邀者回覆" in reply.text and "已接受" in reply.text
    assert "目前沒有待回覆" in client.get("/student/invitations").text
    student(web, "c")
    page = client.get("/student/invitations").text
    reject = re.search(r'action="([^"]+/reject)"', page)[1]
    reply = client.post(reject, data={"csrf_token": token, "reason": "有課"}, follow_redirects=True)
    assert "已拒絕" in reply.text and "申請已取消" in reply.text


@pytest.mark.parametrize("fields", [
    {"invitees": "no-b"}, {"invitees": [None]}, {"invitees": [" "]},
    {"agree_to_waitlist": True}, {"invitees": ["no-b"], "agree_to_waitlist": "false"},
    {"invitees": ["no-b"], "actor_id": "b"},
])
def test_invalid_input(web, headers, fields):
    assert web.client.post(CREATE, json=dict(DATA, **fields), headers=headers).status_code == 400
    web.deps.enqueue.assert_not_called()


@pytest.mark.parametrize("keys", [["no-a"], ["no-b", "b@example.test"], ["unknown"], ["no-b", "no-c"]])
def test_invalid_roster_or_capacity(app, web, headers, keys):
    with app.app_context():
        db.session.get(StudyRoom, "r1").capacity = 2
        db.session.commit()
    assert web.client.post(CREATE, json=dict(DATA, invitees=keys), headers=headers).status_code == 409
    web.deps.enqueue.assert_not_called()
    with app.app_context():
        assert db.session.scalar(select(Booking)) is None


def test_edit_cannot_add_invitations(web, headers):
    key = web.client.post(CREATE, json=DATA, headers=headers).json["id"]
    assert 'name="invitees"' not in web.client.get(f"/student/bookings/{key}/edit").text
    for fields in ({"invitees": ["no-b"]}, {"agree_to_waitlist": True}):
        assert web.client.post(f"{CREATE}/{key}/edit", json=dict(DATA, **fields), headers=headers).status_code == 400


@pytest.mark.parametrize("outcome", ["booked", "waitlist", "declined", "capacity"])
def test_final_reply_commits_exactly_one_result(app, web, headers, outcome):
    key = invite(web, headers, "no-b", "c@example.test", consent=outcome != "declined")
    if outcome != "booked":
        assert web.client.post(CREATE, json=DATA, headers=headers).status_code == 201
    first = pending(web, "b") + "/accept"
    assert web.client.post(first, json={}, headers=headers).json["status"] == "PENDING_CONFIRMATION"
    assert web.client.post(first, json={}, headers=headers).status_code == 409
    with app.app_context():
        assert db.session.scalar(select(WaitlistEntry)) is None
        if outcome == "capacity":
            db.session.get(StudyRoom, "r1").capacity = 2
            db.session.commit()
    last = pending(web, "c") + "/accept"
    response = web.client.post(last, json={}, headers=headers)
    assert response.status_code == 200
    expected = "BOOKED" if outcome == "booked" else "CANCELLED"
    assert response.json["id"] == key and response.json["status"] == expected
    assert response.json["waitlisted"] == (outcome == "waitlist")
    assert ("轉入候補" in response.json["message"]) == (outcome == "waitlist")
    if outcome == "capacity":
        assert "容量" in response.json["message"]
    assert web.client.post(last, json={}, headers=headers).status_code == 409
    with app.app_context():
        booking = db.session.get(Booking, key)
        assert booking.status.value == expected
        assert all(i.status == InvitationStatus.ACCEPTED for i in booking.invitations)
        waiting = db.session.scalars(select(WaitlistEntry)).one_or_none()
        assert bool(waiting) == (outcome == "waitlist")
        if outcome in ("waitlist", "booked"):
            assert {p.student_id for p in (waiting or booking).participants} == {"b", "c"}
        kind = {"booked": "BOOKING_CONFIRMED", "waitlist": "WAITLIST_JOINED"}.get(outcome, "BOOKING_CANCELLED")
        assert sorted(db.session.scalars(select(NotificationRecord.recipient_id).where(
            NotificationRecord.notification_type == kind
        ))) == ["a", "b", "c"]


def test_reply_requires_owner_csrf_and_valid_input(web, headers):
    invite(web, headers, "no-b")
    path = pending(web, "b")
    web.reconcile.reset_mock()
    for action, data in (("accept", {}), ("reject", {"reason": "有課"})):
        url = f"{path}/{action}"
        assert web.client.get(url).status_code == 405
        assert web.client.post(url, json=data).status_code == 400
        assert web.client.post(url, json=dict(data, actor_id="b"), headers=headers).status_code == 400
    for data in ({}, {"reason": "  "}, {"reason": 123}):
        assert web.client.post(path + "/reject", json=data, headers=headers).status_code == 400
    for actor in ("a", "c"):
        student(web, actor)
        assert web.client.get(INBOX + "?student_db_id=b").json["invitations"] == []
        assert web.client.post(path + "/accept", json={}, headers=headers).status_code == 404
        assert web.client.post(path + "/reject", json={"reason": "拒絕"}, headers=headers).status_code == 404
    web.auth.return_value = auth_service.SessionIdentity("lib", "LIBRARIAN")
    assert web.client.post(path + "/accept", json={}, headers=headers).status_code == 403
    web.auth.side_effect = auth_service.AuthError(401, "INVALID", "登入已失效")
    assert web.client.get(INBOX).status_code == 401
    web.reconcile.assert_not_called()


def test_requester_cancellation_keeps_accepted_reply_and_closes_pending(app, web, headers):
    key = invite(web, headers, "no-b", "no-c", consent=True)
    stale = pending(web, "c")
    assert web.client.post(pending(web, "b") + "/accept", json={}, headers=headers).status_code == 200
    student(web, "a")
    assert web.client.post(f"{CREATE}/{key}/cancel", json={}, headers=headers).status_code == 200
    student(web, "c")
    assert web.client.post(stale + "/accept", json={}, headers=headers).status_code == 409
    with app.app_context():
        booking = db.session.get(Booking, key)
        assert booking.status == BookingStatus.CANCELLED
        assert {i.invitee_id: i.status for i in booking.invitations} == {
            "b": InvitationStatus.ACCEPTED, "c": InvitationStatus.CLOSED,
        }
        assert db.session.scalar(select(WaitlistEntry)) is None


def test_missing_reconciler_never_reports_success(app, web, headers):
    key = invite(web, headers, "no-b")
    path = pending(web, "b")
    web.reconcile.side_effect = NotImplementedError("unavailable")
    assert web.client.get(INBOX).status_code == 503
    assert web.client.post(path + "/accept", json={}, headers=headers).status_code == 503
    with app.app_context():
        assert db.session.get(Booking, key).invitations[0].status == InvitationStatus.PENDING


def test_rejection_closes_other_invitations(app, web, headers):
    key = invite(web, headers, "no-b", "no-c", consent=True)
    other = pending(web, "c")
    reject = pending(web, "b") + "/reject"
    reply = web.client.post(reject, json={"reason": "  有課  "}, headers=headers)
    assert reply.json["status"] == "CANCELLED"
    student(web, "c")
    assert web.client.post(other + "/accept", json={}, headers=headers).status_code == 409
    assert "有課" not in web.client.get("/student/records").text
    with app.app_context():
        invites = {i.invitee_id: i for i in db.session.get(Booking, key).invitations}
        assert invites["b"].status == InvitationStatus.REJECTED
        assert invites["b"].reason == "有課" and invites["b"].responded_at
        assert invites["c"].status == InvitationStatus.CLOSED
        assert db.session.scalar(select(WaitlistEntry)) is None
        assert sorted(db.session.scalars(select(NotificationRecord.recipient_id).where(
            NotificationRecord.notification_type == "INVITATION_REJECTED"
        ))) == ["a", "b", "c"]


@pytest.mark.parametrize("trigger", ["list", "accept", "reject"])
def test_start_time_expires_only_mine_once(app, web, headers, slot, trigger):
    key = invite(web, headers, "no-b")
    other = invite(web, headers, "no-c")
    path = pending(web, "b")
    web.clock.now.return_value = slot(10, 12).start
    web.dispatch.reset_mock()
    web.reconcile.reset_mock()
    for _ in range(2):
        if trigger == "list":
            assert web.client.get(INBOX).json["invitations"] == []
        else:
            data = {} if trigger == "accept" else {"reason": "太遲"}
            reply = web.client.post(f"{path}/{trigger}", json=data, headers=headers)
            assert reply.status_code == 409
    assert web.reconcile.call_count == 1 and web.reconcile.call_args.args[0].booking_ids == (key,)
    assert web.dispatch.call_count == 1 and len(web.dispatch.call_args.args[0]) == 2
    assert "逾期" in web.client.get("/student/records").text
    with app.app_context():
        assert db.session.get(Booking, key).status == BookingStatus.CANCELLED
        assert db.session.get(Booking, other).status == BookingStatus.PENDING_CONFIRMATION
        assert db.session.scalar(select(WaitlistEntry)) is None


@pytest.mark.parametrize("failure", ["enqueue", "dispatch"])
def test_last_second_reply_transaction(app, web, headers, slot, failure):
    key = invite(web, headers, "no-b")
    path = pending(web, "b") + "/accept"
    web.clock.now.return_value = slot(10, 12).start - timedelta(seconds=1)
    web.dispatch.reset_mock()
    if failure == "enqueue":
        web.deps.enqueue.side_effect = OperationalError("", {}, Exception("private"))
    else:
        web.dispatch.side_effect = RuntimeError("private")
    reply = web.client.post(path, json={}, headers=headers)
    assert reply.status_code == (503 if failure == "enqueue" else 200)
    assert "private" not in reply.text
    assert web.dispatch.call_count == int(failure == "dispatch")
    with app.app_context():
        booking = db.session.get(Booking, key)
        assert booking.status == (BookingStatus.PENDING_CONFIRMATION if failure == "enqueue" else BookingStatus.BOOKED)
        assert booking.invitations[0].status == (
            InvitationStatus.PENDING if failure == "enqueue" else InvitationStatus.ACCEPTED
        )
        assert len(booking.participants) == int(failure == "dispatch")
