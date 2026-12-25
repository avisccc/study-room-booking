from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Protocol, Sequence

from flask import current_app, has_app_context
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.extensions import db
from app.models import (
    LibrarianActionType,
    LibrarianAuditLog,
    NotificationRecord,
    NotificationStatus,
)
from app.time_utils import CampusTime

NotificationType = Literal[
    "BOOKING_CONFIRMED",
    "BOOKING_MODIFIED",
    "BOOKING_CANCELLED",
    "INVITATION_SENT",
    "INVITATION_REJECTED",
    "WAITLIST_JOINED",
    "WAITLIST_PROMOTED",
    "WAITLIST_EXPIRED",
    "START_REMINDER",
    "END_REMINDER",
    "NO_SHOW_PENALTY",
    "PENALTY_ADJUSTED",
    "AUTO_DECAY",
    "SUSPENSION_UPDATED",
]


@dataclass(frozen=True)
class SendNotificationInput:
    recipient_id: str
    business_event_key: str
    notification_type: NotificationType
    content: str


@dataclass(frozen=True)
class EnqueueNotificationResult:
    record: NotificationRecord
    deduplicated: bool


@dataclass(frozen=True)
class SendResult:
    notification_id: str
    success: bool
    status: NotificationStatus
    failure_reason: str | None = None


class MailTransport(Protocol):
    """對應 SDS D2 Port：由 MockMailTransport 實作模擬寄送。"""

    def send(self, record: NotificationRecord) -> SendResult: ...


class MockMailTransport:
    """模擬寄信 Adapter：不對外寄出真實 Email，支援透過設定或參數模擬失敗。"""

    def __init__(
        self,
        *,
        force_fail: bool | None = None,
        failure_reason: str = "模擬寄送失敗（Mock Mail）",
    ) -> None:
        self._force_fail = force_fail
        self._failure_reason = failure_reason

    def _should_fail(self) -> bool:
        if self._force_fail is not None:
            return self._force_fail
        if has_app_context():
            return bool(current_app.config.get("MOCK_MAIL_FORCE_FAIL", False))
        return False

    def send(self, record: NotificationRecord) -> SendResult:
        if self._should_fail():
            return SendResult(
                notification_id=record.id,
                success=False,
                status=NotificationStatus.FAILED,
                failure_reason=self._failure_reason,
            )
        return SendResult(
            notification_id=record.id,
            success=True,
            status=NotificationStatus.SENT,
            failure_reason=None,
        )


def _resolve_session(session: Session | None) -> Session:
    return session if session is not None else db.session


def _resolve_now(now: datetime | None) -> datetime:
    return CampusTime.ensure_utc(now) if now is not None else datetime.now(timezone.utc)


def _find_by_dedup_key(
    sess: Session,
    business_event_key: str,
    notification_type: str,
    recipient_id: str,
) -> NotificationRecord | None:
    stmt = select(NotificationRecord).where(
        NotificationRecord.business_event_key == business_event_key,
        NotificationRecord.notification_type == notification_type,
        NotificationRecord.recipient_id == recipient_id,
    )
    return sess.execute(stmt).scalar_one_or_none()


def enqueue_notification(
    payload: SendNotificationInput,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> EnqueueNotificationResult:
    """
    FR-41, FR-44, SDS 4.3/5.6:
    於核心業務交易內建立 PENDING 通知紀錄（不 commit、不寄送）。
    以 (business_event_key, notification_type, recipient_id) 去重，
    並透過 SAVEPOINT 保護 PostgreSQL 外層交易不被 IntegrityError 中斷。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)

    existing = _find_by_dedup_key(
        sess, payload.business_event_key, payload.notification_type, payload.recipient_id
    )
    if existing is not None:
        return EnqueueNotificationResult(record=existing, deduplicated=True)

    record = NotificationRecord(
        recipient_id=payload.recipient_id,
        business_event_key=payload.business_event_key,
        notification_type=payload.notification_type,
        status=NotificationStatus.PENDING,
        content=payload.content,
        created_at=current_now,
    )
    try:
        with sess.begin_nested():
            sess.add(record)
            sess.flush()
        return EnqueueNotificationResult(record=record, deduplicated=False)
    except IntegrityError:
        existing_after_race = _find_by_dedup_key(
            sess, payload.business_event_key, payload.notification_type, payload.recipient_id
        )
        if existing_after_race is not None:
            return EnqueueNotificationResult(record=existing_after_race, deduplicated=True)
        raise


def enqueue_batch_notifications(
    payloads: Sequence[SendNotificationInput],
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[EnqueueNotificationResult]:
    """於核心業務交易內批次建立去重通知紀錄。"""
    current_now = _resolve_now(now)
    return [enqueue_notification(p, now=current_now, session=session) for p in payloads]


def _lock_notifications(sess: Session, notification_ids: Sequence[str]) -> dict[str, NotificationRecord]:
    """依 ID 順序鎖定並重讀整批通知，避免重複寄送，以及兩批順序相反時互相等待。"""
    records = sess.scalars(
        select(NotificationRecord)
        .where(NotificationRecord.id.in_(notification_ids))
        .order_by(NotificationRecord.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {record.id: record for record in records}


def dispatch_notification(
    notification_id: str,
    *,
    transport: MailTransport | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> SendResult:
    """
    FR-43, NFR-06, SDS D2:
    核心交易提交後執行模擬寄送；失敗僅更新 FAILED 與 failure_reason 並回傳 SendResult，
    不拋錯回退核心交易。已 SENT 者不重複寄送。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    mailer = transport if transport is not None else MockMailTransport()

    record = _lock_notifications(sess, (notification_id,)).get(notification_id)
    if record is None:
        return SendResult(
            notification_id=notification_id,
            success=False,
            status=NotificationStatus.FAILED,
            failure_reason="找不到指定的通知紀錄。",
        )

    if record.status == NotificationStatus.SENT:
        return SendResult(
            notification_id=record.id,
            success=True,
            status=NotificationStatus.SENT,
            failure_reason=None,
        )

    try:
        send_result = mailer.send(record)
    except Exception as exc:
        send_result = SendResult(
            notification_id=record.id,
            success=False,
            status=NotificationStatus.FAILED,
            failure_reason=str(exc) or "模擬寄送時發生未預期錯誤。",
        )

    record.last_attempt_at = current_now
    if send_result.success:
        record.status = NotificationStatus.SENT
        record.failure_reason = None
    else:
        record.status = NotificationStatus.FAILED
        record.failure_reason = send_result.failure_reason or "模擬寄送失敗。"
    sess.flush()

    return SendResult(
        notification_id=record.id,
        success=send_result.success,
        status=record.status,
        failure_reason=record.failure_reason,
    )


def dispatch_notifications(
    notification_ids: Sequence[str],
    *,
    transport: MailTransport | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[SendResult]:
    """核心交易提交後批次模擬寄送通知（依 ID 去重保持順序）。"""
    mailer = transport if transport is not None else MockMailTransport()
    _lock_notifications(_resolve_session(session), notification_ids)
    seen: set[str] = set()
    results: list[SendResult] = []
    for nid in notification_ids:
        if not nid or nid in seen:
            continue
        seen.add(nid)
        results.append(dispatch_notification(nid, transport=mailer, now=now, session=session))
    return results


def retry_failed_notifications(
    notification_ids: Sequence[str],
    *,
    librarian_account_id: str | None = None,
    transport: MailTransport | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[NotificationRecord]:
    """
    FR-43, FR-49, NFR-12:
    館員主動寄送/重試 PENDING 或 FAILED 通知（跳過 SENT），更新原紀錄並寫入稽核紀錄。
    不觸發全站 StateReconciler。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    mailer = transport if transport is not None else MockMailTransport()

    unique_ids: list[str] = []
    seen: set[str] = set()
    for nid in notification_ids:
        cleaned = (nid or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique_ids.append(cleaned)

    locked = _lock_notifications(sess, unique_ids)
    processed: list[NotificationRecord] = []
    for nid in unique_ids:
        record = locked.get(nid)
        if record is None or record.status == NotificationStatus.SENT:
            continue

        previous_status = record.status
        action_type = (
            LibrarianActionType.NOTIFICATION_SEND
            if previous_status == NotificationStatus.PENDING
            else LibrarianActionType.NOTIFICATION_RETRY
        )
        send_result = dispatch_notification(record.id, transport=mailer, now=current_now, session=sess)

        sess.add(
            LibrarianAuditLog(
                account_id=librarian_account_id,
                action_type=action_type,
                target_type="NotificationRecord",
                target_id=record.id,
                details=json.dumps(
                    {
                        "business_event_key": record.business_event_key,
                        "notification_type": record.notification_type,
                        "recipient_id": record.recipient_id,
                        "before_status": previous_status.value,
                        "after_status": send_result.status.value,
                        "failure_reason": send_result.failure_reason,
                    },
                    ensure_ascii=False,
                ),
                created_at=current_now,
            )
        )
        sess.flush()
        processed.append(record)

    return processed


def list_notifications(
    *,
    status: NotificationStatus | None = None,
    recipient_id: str | None = None,
    session: Session | None = None,
) -> list[NotificationRecord]:
    """查詢通知紀錄供學生檢視個人通知或館員管理重試。"""
    sess = _resolve_session(session)
    stmt = (
        select(NotificationRecord)
        .options(selectinload(NotificationRecord.recipient))
        .order_by(NotificationRecord.created_at.desc(), NotificationRecord.id.desc())
    )
    if status is not None:
        stmt = stmt.where(NotificationRecord.status == status)
    if recipient_id is not None:
        stmt = stmt.where(NotificationRecord.recipient_id == recipient_id)
    return list(sess.execute(stmt).scalars().all())