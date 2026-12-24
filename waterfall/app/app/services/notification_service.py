from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, Sequence

from sqlalchemy.orm import Session

from app.models import NotificationRecord, NotificationStatus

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


def enqueue_notification(
    payload: SendNotificationInput,
    *,
    session: Session | None = None,
) -> EnqueueNotificationResult:
    """
    FR-41, FR-44, SDS 4.3/5.5:
    於核心業務交易內建立 PENDING 通知紀錄；以 (business_event_key, notification_type, recipient_id) 去重。
    """
    raise NotImplementedError("TODO(PR3): implement enqueue_notification")


def enqueue_batch_notifications(
    payloads: Sequence[SendNotificationInput],
    *,
    session: Session | None = None,
) -> list[EnqueueNotificationResult]:
    """於核心業務交易內批次建立去重通知紀錄。"""
    raise NotImplementedError("TODO(PR3): implement enqueue_batch_notifications")


def dispatch_notification(
    notification_id: str,
    *,
    transport: MailTransport | None = None,
    session: Session | None = None,
) -> SendResult:
    """
    FR-43, NFR-06, SDS D2:
    核心交易提交後執行模擬寄送；失敗僅更新 FAILED 與 failure_reason 並回傳 SendResult，不拋錯回退核心交易。
    """
    raise NotImplementedError("TODO(PR3): implement dispatch_notification")


def dispatch_notifications(
    notification_ids: Sequence[str],
    *,
    transport: MailTransport | None = None,
    session: Session | None = None,
) -> list[SendResult]:
    """核心交易提交後批次模擬寄送通知。"""
    raise NotImplementedError("TODO(PR3): implement dispatch_notifications")


def retry_failed_notifications(
    notification_ids: Sequence[str],
    *,
    librarian_account_id: str | None = None,
    transport: MailTransport | None = None,
    session: Session | None = None,
) -> list[NotificationRecord]:
    """FR-43, FR-49: 館員主動重試 PENDING/FAILED 通知（SENT 不重送）並寫入稽核紀錄（含 account_id）。"""
    raise NotImplementedError("TODO(PR3): implement retry_failed_notifications")


def list_notifications(
    *,
    status: NotificationStatus | None = None,
    recipient_id: str | None = None,
    session: Session | None = None,
) -> list[NotificationRecord]:
    """查詢通知紀錄供館員檢視與重試。"""
    raise NotImplementedError("TODO(PR3): implement list_notifications")