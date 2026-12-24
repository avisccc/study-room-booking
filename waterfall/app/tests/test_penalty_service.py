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
    # P1: Day 0, P2: Day 1, P3: Day 2
    p1 = PenaltyPointItem(student_id=s1.id, occurred_at=t0)
    p2 = PenaltyPointItem(student_id=s1.id, occurred_at=t0 + timedelta(days=1))
    p3 = PenaltyPointItem(student_id=s1.id, occurred_at=t0 + timedelta(days=2))
    db.session.add_all([p1, p2, p3])
    db.session.commit()

    # Day 16: 應依序在 Day 7 恢復 P1、在 max(Day 8, Day 14)=Day 14 恢復 P2；P3 下次為 Day 21
    res = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=16), session=db.session)
    db.session.commit()
    assert res.decayed_count == 2
    assert res.current_points == 1
    assert res.last_auto_decay_at == t0 + timedelta(days=14)
    assert res.next_auto_decay_at == t0 + timedelta(days=21)
    assert res.active_suspension_end_at is None  # 純查詢/補算不得啟動停權
    assert db.session.query(SuspensionRecord).count() == 0
    assert db.session.query(NotificationRecord).filter_by(notification_type="AUTO_DECAY").count() == 2

    # 再次補算具冪等性
    res_dup = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=16), session=db.session)
    assert res_dup.decayed_count == 0
    assert res_dup.enqueued_notification_ids == []

    # Day 21: 恢復最後一點 P3 並重設 last_auto_decay_at 為 None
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

    # 停權中加點：取既有期限與加點後 +7d 較晚者
    r4 = add_no_show_penalty_point(s1.id, b4.id, occurred_at=t0 + timedelta(days=4), session=db.session)
    db.session.commit()
    assert r4.current_points == 4
    assert r4.active_suspension_end_at == t0 + timedelta(days=11)

    # Day 7 自動恢復抵銷 P1 後點數剩 3（或再往後抵銷至 <3），皆不得提前解除停權
    sync_r = sync_student_penalties_and_suspension(s1.id, now=t0 + timedelta(days=7), session=db.session)
    assert sync_r.active_suspension_end_at == t0 + timedelta(days=11)


def test_auto_decay_does_not_lift_suspension_early_but_manual_deduct_does(app_ctx) -> None:
    s1, lib, _ = app_ctx
    t0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    # 先加 3 點觸發停權至 Day 7
    res_add = adjust_student_points_by_librarian(
        s1.id, 3, "測試停權", librarian_account_id=lib.id, now=t0, session=db.session
    )
    db.session.commit()
    assert res_add.current_points == 3
    assert res_add.active_suspension_end_at == t0 + timedelta(days=7)

    # 人為把停權延長到 Day 12，驗證 Day 7 自動恢復 1 點（變 2 點）仍不得提前解除停權
    susp = db.session.query(SuspensionRecord).filter_by(student_id=s1.id).one()
    susp.end_at = t0 + timedelta(days=12)
    db.session.commit()

    elig = check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=7), session=db.session)
    db.session.commit()
    assert elig.current_points == 2
    assert elig.eligible is False

    # 自然到期標記 NATURAL_EXPIRY
    elig_end = check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=12), session=db.session)
    db.session.commit()
    assert elig_end.eligible is True
    assert db.session.get(SuspensionRecord, susp.id).end_reason == SuspensionEndReason.NATURAL_EXPIRY

    # 等 Day 14（抵銷 P2）與 Day 21（抵銷 P3）全部自然歸零後，於 Day 22 重新加 3 點並手動減 1 點至 2 點 -> 立即以 MANUAL_POINT_REDUCTION 解除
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

    # 2-5 夾到 0；0 再減點回 400
    adjust_student_points_by_librarian(s1.id, -5, "超額扣抵測試", librarian_account_id=lib.id, now=t0 + timedelta(days=24), session=db.session)
    db.session.commit()
    assert check_student_booking_eligibility(s1.id, now=t0 + timedelta(days=24), session=db.session).current_points == 0
    with pytest.raises(PenaltyError) as exc:
        adjust_student_points_by_librarian(s1.id, -1, "歸零再扣", librarian_account_id=lib.id, now=t0 + timedelta(days=24), session=db.session)
    assert exc.value.status_code == 400