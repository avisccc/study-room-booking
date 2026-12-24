from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    Booking,
    BookingStatus,
    LibrarianAccount,
    LibrarianActionType,
    LibrarianAuditLog,
    NotificationRecord,
    OffsetType,
    PenaltyPointItem,
    PointAdjustmentLog,
    Student,
    StudyRoom,
    SuspensionEndReason,
    SuspensionRecord,
)
from app.services.penalty_service import (
    PenaltyError,
    add_no_show_penalty_point,
    adjust_student_points_by_librarian,
    check_student_booking_eligibility,
    list_all_students_penalty_overviews,
    sync_student_penalties_and_suspension,
)


@pytest.fixture()
def app_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "penalty-test-secret",
        }
    )
    with app.app_context():
        db.create_all()
        s1 = Student(
            student_id="B11300001",
            email="b1@example.edu.tw",
            name="學生一",
            password_hash=generate_password_hash("pw"),
        )
        lib = LibrarianAccount(username="librarian", password_hash=generate_password_hash("pw"))
        room = StudyRoom(name="R101", capacity=4, equipment_tags=["whiteboard"], is_active=True)
        db.session.add_all([s1, lib, room])
        db.session.commit()
        yield s1, lib, room


def _make_booking(room_id: str, student_id: str, start: datetime) -> Booking:
    b = Booking(
        room_id=room_id,
        requester_id=student_id,
        start_time=start,
        end_time=start + timedelta(hours=2),
        status=BookingStatus.NO_SHOW,
    )
    db.session.add(b)
    db.session.flush()
    return b


def test_multi_cycle_auto_decay_and_baseline_reset(app_ctx) -> None:
    s1, _, _ = app_ctx
    t0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    p1 = PenaltyPointItem(student_id=s1.id, occurred_at=t0)
    p2 = PenaltyPointItem(student_id=s1.id, occurred_at=t0 + timedelta(days=1))
    p3 = PenaltyPointItem(student_id=s1.id, occurred_at=t0 + timedelta(days=2))
    db.session.add_all([p1, p2, p3])
    db.session.commit()

    res = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=16), session=db.session)
    db.session.commit()
    assert res.decayed_count == 2
    assert res.current_points == 1
    assert res.last_auto_decay_at == t0 + timedelta(days=14)
    assert res.next_auto_decay_at == t0 + timedelta(days=21)
    assert res.active_suspension_end_at is None
    assert db.session.query(SuspensionRecord).count() == 0
    assert db.session.query(NotificationRecord).filter_by(notification_type="AUTO_DECAY").count() == 2

    res_dup = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=16), session=db.session)
    assert res_dup.decayed_count == 0
    assert res_dup.enqueued_notification_ids == []

    res_clear = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=21), session=db.session)
    db.session.commit()
    assert res_clear.decayed_count == 1
    assert res_clear.current_points == 0
    assert res_clear.last_auto_decay_at is None
    assert db.session.get(Student, s1.id).last_auto_decay_at is None
    assert db.session.get(PenaltyPointItem, p1.id).offset_type == OffsetType.AUTO_DECAY


def test_no_show_idempotency_and_suspension_start_extend(app_ctx) -> None:
    s1, _, room = app_ctx
    t0 = datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc)
    b1 = _make_booking(room.id, s1.id, t0)
    b2 = _make_booking(room.id, s1.id, t0 + timedelta(days=1))
    b3 = _make_booking(room.id, s1.id, t0 + timedelta(days=2))
    b4 = _make_booking(room.id, s1.id, t0 + timedelta(days=4))
    db.session.commit()

    r1 = add_no_show_penalty_point(s1.id, b1.id, occurred_at=t0, session=db.session)
    r1_dup = add_no_show_penalty_point(s1.id, b1.id, occurred_at=t0, session=db.session)
    assert r1.added is True
    assert r1_dup.added is False
    assert r1_dup.current_points == 1

    add_no_show_penalty_point(s1.id, b2.id, occurred_at=t0 + timedelta(days=1), session=db.session)
    r3 = add_no_show_penalty_point(s1.id, b3.id, occurred_at=t0 + timedelta(days=2), session=db.session)
    db.session.commit()
    assert r3.current_points == 3
    assert r3.suspension_updated is True
    assert r3.active_suspension_end_at == t0 + timedelta(days=9)

    r4 = add_no_show_penalty_point(s1.id, b4.id, occurred_at=t0 + timedelta(days=4), session=db.session)
    db.session.commit()
    assert r4.current_points == 4
    assert r4.active_suspension_end_at == t0 + timedelta(days=11)

    sync_r = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=7), session=db.session)
    assert sync_r.active_suspension_end_at == t0 + timedelta(days=11)


def test_auto_decay_does_not_lift_suspension_early_but_manual_deduct_does(app_ctx) -> None:
    s1, lib, _ = app_ctx
    t0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    res_add = adjust_student_points_by_librarian(
        s1.id, 3, "測試停權", librarian_account_id=lib.id, now=t0, session=db.session
    )
    db.session.commit()
    assert res_add.current_points == 3
    assert res_add.active_suspension_end_at == t0 + timedelta(days=7)

    susp = db.session.query(SuspensionRecord).filter_by(student_id=s1.id).one()
    susp.end_at = t0 + timedelta(days=12)
    db.session.commit()

    elig = check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=7), session=db.session)
    db.session.commit()
    assert elig.current_points == 2
    assert elig.eligible is False

    # 自然到期標記 NATURAL_EXPIRY 並建立去重通知
    elig_end = check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=12), session=db.session)
    db.session.commit()
    assert elig_end.eligible is True
    assert db.session.get(SuspensionRecord, susp.id).end_reason == SuspensionEndReason.NATURAL_EXPIRY
    exp_notifs = (
        db.session.query(NotificationRecord)
        .filter_by(business_event_key=f"suspension-expired:{susp.id}")
        .all()
    )
    assert len(exp_notifs) == 1
    assert exp_notifs[0].id in elig_end.enqueued_notification_ids

    # 重複檢查不得再新增自然到期通知
    elig_end_dup = check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=12), session=db.session)
    assert (
        db.session.query(NotificationRecord)
        .filter_by(business_event_key=f"suspension-expired:{susp.id}")
        .count()
        == 1
    )
    assert elig_end_dup.enqueued_notification_ids == []

    # 等 Day 14（抵銷 P2）與 Day 21（抵銷 P3）全部歸零後，Day 22 加 3 點、Day 23 減 1 點立即解禁
    adjust_student_points_by_librarian(
        s1.id, 3, "再次違規", librarian_account_id=lib.id, now=t0 + timedelta(days=22), session=db.session
    )
    res_ded = adjust_student_points_by_librarian(
        s1.id, -1, "館員減點解除", librarian_account_id=lib.id, now=t0 + timedelta(days=23), session=db.session
    )
    db.session.commit()
    assert res_ded.current_points == 2
    assert res_ded.active_suspension_end_at is None
    latest_susp = (
        db.session.query(SuspensionRecord)
        .filter_by(student_id=s1.id)
        .order_by(SuspensionRecord.created_at.desc())
        .first()
    )
    assert latest_susp.end_reason == SuspensionEndReason.MANUAL_POINT_REDUCTION
    assert db.session.query(PointAdjustmentLog).count() == 3
    assert db.session.query(LibrarianAuditLog).filter_by(action_type=LibrarianActionType.PENALTY_ADJUST).count() == 3

    # FR-36：現有 2 點時扣 5 點必須直接拒絕並保留原點數與異動筆數
    with pytest.raises(PenaltyError) as exc_over:
        adjust_student_points_by_librarian(
            s1.id, -5, "超額扣抵測試", librarian_account_id=lib.id, now=t0 + timedelta(days=24), session=db.session
        )
    db.session.rollback()
    assert exc_over.value.status_code == 400
    assert exc_over.value.code == "EXCEEDS_CURRENT_POINTS"
    assert db.session.query(PointAdjustmentLog).count() == 3
    assert db.session.query(PenaltyPointItem).filter_by(student_id=s1.id, is_offset=False).count() == 2

    # 合法減 2 點歸零後，再減 1 點回 400
    adjust_student_points_by_librarian(
        s1.id, -2, "合法歸零", librarian_account_id=lib.id, now=t0 + timedelta(days=24), session=db.session
    )
    db.session.commit()
    assert check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=24), session=db.session).current_points == 0
    with pytest.raises(PenaltyError) as exc_zero:
        adjust_student_points_by_librarian(
            s1.id, -1, "歸零再扣", librarian_account_id=lib.id, now=t0 + timedelta(days=24), session=db.session
        )
    db.session.rollback()
    assert exc_zero.value.status_code == 400
    assert exc_zero.value.code == "POINTS_ALREADY_ZERO"


def test_list_all_students_overviews_is_read_only(app_ctx) -> None:
    s1, _, _ = app_ctx
    s2 = Student(
        student_id="B11300002",
        email="b2@example.edu.tw",
        name="學生二",
        password_hash=generate_password_hash("pw"),
    )
    db.session.add(s2)
    db.session.flush()

    t0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    p1 = PenaltyPointItem(student_id=s1.id, occurred_at=t0)
    p2 = PenaltyPointItem(student_id=s2.id, occurred_at=t0)
    db.session.add_all([p1, p2])
    db.session.commit()

    # 即使已逾 7 天，清單查詢仍不得觸發全校補算或建立通知
    overviews = list_all_students_penalty_overviews(now=t0 + timedelta(days=10), session=db.session)
    assert len(overviews) == 2
    assert all(ov.current_points == 1 for ov in overviews)
    assert all(ov.enqueued_notification_ids == [] for ov in overviews)
    assert db.session.query(PenaltyPointItem).filter_by(is_offset=True).count() == 0
    assert db.session.query(NotificationRecord).count() == 0