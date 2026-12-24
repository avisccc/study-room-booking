"""#58 × #59：使用實際資格、通知及 Mock Mail 服務。僅使用記憶體資料庫。"""

import re
from datetime import timedelta

import pytest
from sqlalchemy import select
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import (
    Booking, BookingStatus, NotificationRecord, NotificationStatus, PenaltyPointItem, Student,
    SuspensionRecord, WaitlistEntry, WaitlistStatus,
)
from app.services import booking_service, invitation_service, waitlist_service
from app.time_utils import FixedClock


def due_point(now):
    return PenaltyPointItem(student_id="a", occurred_at=now - timedelta(days=7))


def occupied(period):
    return Booking(
        room_id="r1", requester_id="b", start_time=period.start, end_time=period.end,
        status=BookingStatus.BOOKED,
    )


def login_student(app):
    with app.app_context():
        db.session.get(Student, "a").password_hash = generate_password_hash("test-pw")
        db.session.commit()
    client = app.test_client()
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
    login = client.post("/login", data={
        "csrf_token": token, "role": "STUDENT", "account": "no-a", "password": "test-pw",
    })
    assert login.status_code == 302 and login.location.endswith("/student/rooms")
    assert client.get(login.location).status_code == 200
    return client, {"X-CSRFToken": token}


@pytest.mark.parametrize("case", ["available", "conflict", "suspended", "mail_failure"])
def test_student_booking_dispatches_only_current_notifications(app, now, slot, case):
    app.config.update(CLOCK=FixedClock(now), MOCK_MAIL_FORCE_FAIL=case == "mail_failure")
    with app.app_context():
        db.session.add(due_point(now))
        db.session.add(SuspensionRecord(
            student_id="a", start_at=now - timedelta(days=7),
            end_at=now + timedelta(hours=1) if case == "suspended" else now,
            reason="測試停權到期", is_active=True,
        ))
        db.session.add(NotificationRecord(
            recipient_id="a", business_event_key="unrelated", notification_type="START_REMINDER",
            content="其他操作的待寄通知",
        ))
        if case == "conflict":
            db.session.add(occupied(slot(10, 12)))
        db.session.commit()

    client, headers = login_student(app)
    data = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}
    response = client.post("/student/api/bookings", json=data, headers=headers)
    accepted = case in ("available", "mail_failure")
    assert response.status_code == (201 if accepted else 409)
    assert client.post("/student/api/bookings", json=data, headers=headers).status_code == 409

    with app.app_context():
        assert db.session.scalar(select(PenaltyPointItem)).is_offset
        assert db.session.scalar(select(SuspensionRecord)).is_active == (case == "suspended")
        assert len(db.session.scalars(select(Booking).where(Booking.requester_id == "a")).all()) == int(accepted)
        notices = db.session.scalars(select(NotificationRecord)).all()
        previous, = [n for n in notices if n.business_event_key == "unrelated"]
        assert previous.status == NotificationStatus.PENDING and previous.last_attempt_at is None
        current = [n for n in notices if n is not previous]
        expected = ["AUTO_DECAY"]
        if case != "suspended":
            expected.append("SUSPENSION_UPDATED")
        if accepted:
            expected.append("BOOKING_CONFIRMED")
        assert sorted(n.notification_type for n in current) == sorted(expected)
        status = NotificationStatus.FAILED if case == "mail_failure" else NotificationStatus.SENT
        assert all(n.status == status and n.last_attempt_at for n in current)


@pytest.mark.parametrize("action, busy, code", [
    ("invite", False, 201),
    ("preview", True, 200),
    ("preview", False, 409),
    ("join", True, 201),
    ("join", False, 409),
])
def test_invitation_and_waitlist_dispatch_eligibility_notices(app, now, slot, action, busy, code):
    app.config.update(CLOCK=FixedClock(now))
    client, headers = login_student(app)
    with app.app_context():
        db.session.add(due_point(now))
        if busy:
            db.session.add(occupied(slot(10, 12)))
        db.session.commit()

    data = {"room_id": "r1", "date": "2026-12-24", "start": 10, "end": 12}
    expected = [("AUTO_DECAY", "a")]
    if action == "preview":
        response = client.get("/student/waitlist/new", query_string=data)
    elif action == "join":
        response = client.post("/student/api/waitlist", headers=headers, json={**data, "agree_to_waitlist": True})
    else:
        response = client.post("/student/api/bookings", headers=headers, json={
            **data, "invitees": ["no-c"], "agree_to_waitlist": True,
        })
        expected.append(("INVITATION_SENT", "c"))
    assert response.status_code == code
    with app.app_context():
        assert db.session.scalar(select(PenaltyPointItem)).is_offset
        notices = db.session.scalars(select(NotificationRecord)).all()
        assert sorted((n.notification_type, n.recipient_id) for n in notices) == expected
        assert all(n.status == NotificationStatus.SENT and n.last_attempt_at for n in notices)
        assert (db.session.scalar(select(WaitlistEntry)) is not None) == (action == "join" and busy)


@pytest.mark.parametrize("outcome", ["booked", "cancelled", "waitlisted"])
def test_qualification_notices_survive_last_invitation_reply(app, now, slot, outcome):
    period = slot(10, 12)
    with app.app_context():
        session = db.session()
        # 第一筆點數在邀請時到期，第二筆在最後一人回覆時到期。
        session.add(due_point(now))
        created = invitation_service.create_pending_booking(
            "r1", period, "a", ["no-c"], agree_to_waitlist=outcome == "waitlisted", now=now, session=session
        )
        assert sorted(session.get(NotificationRecord, key).notification_type
                      for key in created.enqueued_notification_ids) == ["AUTO_DECAY", "INVITATION_SENT"]
        invitation_id = created.booking.invitations[0].id
        later = now + timedelta(minutes=1)
        session.add(due_point(later))
        if outcome != "booked":
            session.add(occupied(period))
        session.commit()

        result = invitation_service.accept_invitation(
            invitation_id, "c", campus_tz=period.campus_tz, now=later, session=session
        )
        assert (result.booking.status == BookingStatus.BOOKED) == (outcome == "booked")
        assert (result.waitlist_entry is not None) == (outcome == "waitlisted")
        kind = {"booked": "BOOKING_CONFIRMED", "cancelled": "BOOKING_CANCELLED",
                "waitlisted": "WAITLIST_JOINED"}[outcome]
        assert sorted(session.get(NotificationRecord, key).notification_type
                      for key in result.enqueued_notification_ids) == ["AUTO_DECAY", kind, kind]
        assert not set(created.enqueued_notification_ids).intersection(result.enqueued_notification_ids)


@pytest.mark.parametrize("skip", [False, True])
def test_cancellation_collects_notices_even_from_skipped_waitlist(app, now, slot, skip):
    period = slot(10, 12)
    with app.app_context():
        session = db.session()
        original = occupied(period)
        session.add_all([original, due_point(now)])
        session.flush()
        joined = waitlist_service.join_waitlist(
            "r1", period, "a", agree_to_waitlist=True, now=now, session=session
        )
        notice_id, = joined.enqueued_notification_ids
        assert session.get(NotificationRecord, notice_id).notification_type == "AUTO_DECAY"
        later = now + timedelta(minutes=1)
        session.add(due_point(later))
        if skip:
            session.add(SuspensionRecord(student_id="a", start_at=now, end_at=now + timedelta(days=7),
                                         is_active=True, reason="候補後停權"))
        session.commit()
        result = booking_service.cancel_booking(
            original.id, "b", campus_tz=period.campus_tz, now=later, session=session
        )
        expected = ["AUTO_DECAY", "BOOKING_CANCELLED"]
        if not skip:
            expected.append("WAITLIST_PROMOTED")
        assert sorted(session.get(NotificationRecord, key).notification_type
                      for key in result.enqueued_notification_ids) == expected
        assert notice_id not in result.enqueued_notification_ids
        entry = session.scalar(select(WaitlistEntry))
        assert entry.status == (WaitlistStatus.WAITING if skip else WaitlistStatus.PROMOTED)
