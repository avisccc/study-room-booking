from __future__ import annotations

from datetime import datetime, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import (
    LibrarianAccount,
    LibrarianActionType,
    LibrarianAuditLog,
    NotificationRecord,
    NotificationStatus,
    Student,
)
from app.services.notification_service import (
    MockMailTransport,
    SendNotificationInput,
    dispatch_notification,
    enqueue_notification,
    retry_failed_notifications,
)


@pytest.fixture()
def app_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "notify-test-secret",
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
        db.session.add_all([s1, lib])
        db.session.commit()
        yield s1, lib


def test_dedup_fail_without_rollback_and_retry_audit(app_ctx) -> None:
    s1, lib = app_ctx
    now = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)

    payload = SendNotificationInput(
        recipient_id=s1.id,
        business_event_key="booking-123:confirmed",
        notification_type="BOOKING_CONFIRMED",
        content="您的預約已成立。",
    )
    r1 = enqueue_notification(payload, now=now, session=db.session)
    r2 = enqueue_notification(payload, now=now, session=db.session)
    db.session.commit()

    assert r1.deduplicated is False
    assert r2.deduplicated is True
    assert r1.record.id == r2.record.id
    assert db.session.query(NotificationRecord).count() == 1

    # 模擬寄送失敗：狀態為 FAILED 且保留 failure_reason，不回退核心交易
    fail_res = dispatch_notification(
        r1.record.id,
        transport=MockMailTransport(force_fail=True, failure_reason="SMTP timeout"),
        now=now,
        session=db.session,
    )
    db.session.commit()
    assert fail_res.success is False
    assert fail_res.status == NotificationStatus.FAILED
    assert db.session.get(NotificationRecord, r1.record.id).failure_reason == "SMTP timeout"

    # 館員重試成功：寫入 NOTIFICATION_RETRY 稽核紀錄，更新同一筆紀錄
    retried = retry_failed_notifications(
        [r1.record.id],
        librarian_account_id=lib.id,
        transport=MockMailTransport(force_fail=False),
        now=now,
        session=db.session,
    )
    db.session.commit()
    assert len(retried) == 1
    assert retried[0].status == NotificationStatus.SENT
    assert retried[0].failure_reason is None
    assert db.session.query(NotificationRecord).count() == 1
    audit = db.session.query(LibrarianAuditLog).one()
    assert audit.action_type == LibrarianActionType.NOTIFICATION_RETRY
    assert audit.account_id == lib.id

    # 已 SENT 之通知不得重複寄送或再寫稽核
    skipped = retry_failed_notifications(
        [r1.record.id],
        librarian_account_id=lib.id,
        transport=MockMailTransport(force_fail=True),
        now=now,
        session=db.session,
    )
    assert skipped == []
    assert db.session.get(NotificationRecord, r1.record.id).status == NotificationStatus.SENT