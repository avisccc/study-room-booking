from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    Booking,
    BookingInvitation,
    BookingParticipant,
    BookingStatus,
    InvitationStatus,
    LibrarianAccount,
    LibrarianActionType,
    LibrarianAuditLog,
    NotificationRecord,
    PenaltyPointItem,
    Student,
    StudyRoom,
    SuspensionRecord,
    VirtualDevice,
    WaitlistEntry,
    WaitlistStatus,
)
from app.services.booking_lifecycle_service import (
    BookingLifecycleError,
    ReconcileScope,
    check_in_booking,
    complete_booking_early,
    query_bookings_for_librarian,
    reconcile_bookings_in_scope,
)


@pytest.fixture()
def ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "lifecycle-test-secret",
        }
    )
    with app.app_context():
        db.create_all()
        s1 = Student(
            student_id="B11300001",
            email="b1@example.edu.tw",
            name="預約者",
            password_hash=generate_password_hash("pw"),
        )
        s2 = Student(
            student_id="B11300002",
            email="b2@example.edu.tw",
            name="參與者",
            password_hash=generate_password_hash("pw"),
        )
        s3 = Student(
            student_id="B11300003",
            email="b3@example.edu.tw",
            name="無關學生",
            password_hash=generate_password_hash("pw"),
        )
        lib = LibrarianAccount(username="librarian", password_hash=generate_password_hash("pw"))
        r1 = StudyRoom(name="R101", capacity=4, equipment_tags=["whiteboard"], is_active=True)
        r2 = StudyRoom(name="R102", capacity=4, equipment_tags=[], is_active=True)
        db.session.add_all([s1, s2, s3, lib, r1, r2])
        db.session.flush()

        d1 = VirtualDevice(
            room_id=r1.id,
            name="門禁與電源",
            is_activated=True,
            last_control_action="ACTIVATE",
            trigger_reason="學生啟用",
        )
        d2 = VirtualDevice(
            room_id=r2.id,
            name="門禁與電源",
            is_activated=True,
            last_control_action="ACTIVATE",
            trigger_reason="學生啟用",
        )
        db.session.add_all([d1, d2])
        db.session.commit()
        yield s1, s2, s3, lib, r1, r2, d1, d2


def test_empty_scope_does_nothing(ctx) -> None:
    s1, _, _, _, r1, _, _, _ = ctx
    t0 = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)
    db.session.add(
        Booking(
            room_id=r1.id,
            requester_id=s1.id,
            start_time=t0,
            end_time=t0 + timedelta(hours=2),
            status=BookingStatus.BOOKED,
        )
    )
    db.session.commit()

    res = reconcile_bookings_in_scope(ReconcileScope(), now=t0 + timedelta(hours=1), session=db.session)
    assert res.marked_no_show_ids == []
    assert res.expired_pending_ids == []
    assert res.completed_ids == []
    assert res.expired_waitlist_ids == []
    assert res.enqueued_notification_ids == []


def test_check_in_boundaries_and_no_show_idempotency(ctx) -> None:
    s1, s2, s3, lib, r1, r2, d1, d2 = ctx
    start = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)

    b1 = Booking(
        room_id=r1.id,
        requester_id=s1.id,
        start_time=start,
        end_time=start + timedelta(hours=2),
        status=BookingStatus.BOOKED,
    )
    b2 = Booking(
        room_id=r2.id,
        requester_id=s3.id,
        start_time=start,
        end_time=start + timedelta(hours=2),
        status=BookingStatus.BOOKED,
    )
    db.session.add_all([b1, b2])
    db.session.flush()
    db.session.add(BookingParticipant(booking_id=b1.id, student_id=s2.id))
    db.session.commit()

    # 開始前不可報到
    with pytest.raises(BookingLifecycleError) as exc_early:
        check_in_booking(b1.id, librarian_account_id=lib.id, now=start - timedelta(seconds=1), session=db.session)
    assert exc_early.value.code == "CHECK_IN_TOO_EARLY"

    # 滿 +10 分鐘整仍可報到
    checked = check_in_booking(
        b1.id, librarian_account_id=lib.id, now=start + timedelta(minutes=10), session=db.session
    )
    db.session.commit()
    assert checked.status == BookingStatus.CHECKED_IN
    assert (
        db.session.query(LibrarianAuditLog)
        .filter_by(action_type=LibrarianActionType.BOOKING_CHECK_IN, account_id=lib.id)
        .count()
        == 1
    )

    # b2 超過 +10 分鐘 1 秒 -> check_in 拒絕，reconcile r2 標記 NO_SHOW、只記預約者 1 點並關 r2 設備
    with pytest.raises(BookingLifecycleError) as exc_exp:
        check_in_booking(
            b2.id,
            librarian_account_id=lib.id,
            now=start + timedelta(minutes=10, seconds=1),
            session=db.session,
        )
    assert exc_exp.value.code == "CHECK_IN_EXPIRED"

    rec = reconcile_bookings_in_scope(
        ReconcileScope(room_ids=(r2.id,)),
        now=start + timedelta(minutes=10, seconds=1),
        session=db.session,
    )
    db.session.commit()
    assert rec.marked_no_show_ids == [b2.id]
    assert db.session.get(Booking, b2.id).status == BookingStatus.NO_SHOW
    assert db.session.get(VirtualDevice, d2.id).is_activated is False
    assert db.session.get(VirtualDevice, d1.id).is_activated is True  # r1 未受影響
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s3.id, source_booking_id=b2.id).count() == 1
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s2.id).count() == 0

    closed_at = db.session.get(VirtualDevice, d2.id).updated_at
    closed_reason = db.session.get(VirtualDevice, d2.id).trigger_reason

    # 重複補算具備冪等性
    rec_dup = reconcile_bookings_in_scope(
        ReconcileScope(room_ids=(r2.id,)),
        now=start + timedelta(minutes=15),
        session=db.session,
    )
    db.session.commit()
    assert rec_dup.marked_no_show_ids == []
    assert db.session.query(PenaltyPointItem).filter_by(source_booking_id=b2.id).count() == 1
    assert db.session.get(VirtualDevice, d2.id).updated_at == closed_at
    assert db.session.get(VirtualDevice, d2.id).trigger_reason == closed_reason


def test_reconcile_pending_waitlist_decay_and_reminders(ctx) -> None:
    s1, s2, s3, _, r1, r2, _, _ = ctx
    start = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)

    # 舊點數：s1 屬於 r1 範圍會被補算，s3 不在範圍內不得被補算
    old_point_time = start - timedelta(days=8)
    db.session.add_all(
        [
            PenaltyPointItem(student_id=s1.id, occurred_at=old_point_time),
            PenaltyPointItem(student_id=s3.id, occurred_at=old_point_time),
        ]
    )

    pending = Booking(
        room_id=r1.id,
        requester_id=s1.id,
        start_time=start - timedelta(hours=1),
        end_time=start,
        status=BookingStatus.PENDING_CONFIRMATION,
    )
    upcoming = Booking(
        room_id=r1.id,
        requester_id=s1.id,
        start_time=start,
        end_time=start + timedelta(hours=2),
        status=BookingStatus.BOOKED,
    )
    wl = WaitlistEntry(
        room_id=r1.id,
        requester_id=s2.id,
        start_time=start - timedelta(hours=1),
        end_time=start,
        status=WaitlistStatus.WAITING,
    )
    other_wl = WaitlistEntry(
        room_id=r2.id,
        requester_id=s3.id,
        start_time=start - timedelta(hours=1),
        end_time=start,
        status=WaitlistStatus.WAITING,
    )
    db.session.add_all([pending, upcoming, wl, other_wl])
    db.session.flush()
    db.session.add(BookingInvitation(booking_id=pending.id, invitee_id=s2.id, status=InvitationStatus.PENDING))
    db.session.add(BookingParticipant(booking_id=upcoming.id, student_id=s2.id))
    db.session.commit()

    # 開始前 30 分鐘：pending 逾期、wl 失效、s1 舊點數恢復（s3 不動）、開始提醒只給 s1
    t_remind = start - timedelta(minutes=30)
    res = reconcile_bookings_in_scope(
        ReconcileScope(room_ids=(r1.id,)),
        now=t_remind,
        session=db.session,
    )
    db.session.commit()
    assert pending.id in res.expired_pending_ids
    assert wl.id in res.expired_waitlist_ids
    assert db.session.get(WaitlistEntry, other_wl.id).status == WaitlistStatus.WAITING
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s1.id, is_offset=False).count() == 0
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s3.id, is_offset=False).count() == 1
    assert db.session.query(SuspensionRecord).count() == 0

    start_notifs = (
        db.session.query(NotificationRecord)
        .filter_by(business_event_key=f"booking-start-reminder:{upcoming.id}")
        .all()
    )
    assert len(start_notifs) == 1
    assert start_notifs[0].recipient_id == s1.id

    # 重複執行不重複寄提醒
    reconcile_bookings_in_scope(ReconcileScope(room_ids=(r1.id,)), now=t_remind, session=db.session)
    db.session.commit()
    assert (
        db.session.query(NotificationRecord)
        .filter_by(business_event_key=f"booking-start-reminder:{upcoming.id}")
        .count()
        == 1
    )


def test_complete_early_auto_complete_end_reminder_and_cross_midnight_query(ctx) -> None:
    s1, s2, _, lib, r1, _, d1, _ = ctx
    # 台北 2026-12-24 23:00 ~ 2026-12-25 01:00 -> UTC 2026-12-24 15:00 ~ 17:00
    start = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=2)
    b = Booking(
        room_id=r1.id,
        requester_id=s1.id,
        start_time=start,
        end_time=end,
        status=BookingStatus.CHECKED_IN,
        checked_in_at=start,
    )
    db.session.add(b)
    db.session.flush()
    db.session.add(BookingParticipant(booking_id=b.id, student_id=s2.id))
    db.session.commit()

    # 查詢 2026-12-25（台北）00:00–02:00 須能撈出跨午夜預約，且於結束前 10 分鐘只提醒預約者
    items = query_bookings_for_librarian(
        target_date=date(2026, 12, 25),
        room_id=r1.id,
        start_hour=0,
        end_hour=2,
        now=end - timedelta(minutes=10),
        session=db.session,
    )
    db.session.commit()
    assert [x.id for x in items] == [b.id]
    end_notifs = (
        db.session.query(NotificationRecord)
        .filter_by(business_event_key=f"booking-end-reminder:{b.id}")
        .all()
    )
    assert len(end_notifs) == 1
    assert end_notifs[0].recipient_id == s1.id

    # 提前結束並關閉設備、寫入稽核紀錄
    done = complete_booking_early(
        b.id, librarian_account_id=lib.id, now=end - timedelta(minutes=5), session=db.session
    )
    db.session.commit()
    assert done.status == BookingStatus.COMPLETED
    assert db.session.get(VirtualDevice, d1.id).is_activated is False
    assert (
        db.session.query(LibrarianAuditLog)
        .filter_by(action_type=LibrarianActionType.BOOKING_EARLY_COMPLETE, account_id=lib.id)
        .count()
        == 1
    )

    with pytest.raises(BookingLifecycleError):
        complete_booking_early(
            b.id, librarian_account_id=lib.id, now=end - timedelta(minutes=4), session=db.session
        )


def test_auto_complete_at_end_time(ctx) -> None:
    s1, _, _, _, r1, _, d1, _ = ctx
    start = datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    b = Booking(
        room_id=r1.id,
        requester_id=s1.id,
        start_time=start,
        end_time=end,
        status=BookingStatus.CHECKED_IN,
        checked_in_at=start,
    )
    db.session.add(b)
    db.session.commit()

    res = reconcile_bookings_in_scope(ReconcileScope(room_ids=(r1.id,)), now=end, session=db.session)
    db.session.commit()
    assert res.completed_ids == [b.id]
    assert db.session.get(Booking, b.id).status == BookingStatus.COMPLETED
    assert db.session.get(VirtualDevice, d1.id).is_activated is False