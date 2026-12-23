from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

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
class SendNotificationResult:
    record: NotificationRecord
    deduplicated: bool


def create_and_send_notification(
    payload: SendNotificationInput,
    *,
    session: Session | None = None,
) -> SendNotificationResult:
    """
    FR-41, FR-43, FR-44, NFR-06:
    核心交易提交後呼叫；以 (business_event_key, notification_type, recipient_id) 去重。
    Mock Mail 失敗僅記錄 FAILED 與原因，不拋錯回退核心交易。
    """
    raise NotImplementedError("TODO(PR3): implement create_and_send_notification")


def create_and_send_batch_notifications(
    payloads: Sequence[SendNotificationInput],
    *,
    session: Session | None = None,
) -> list[SendNotificationResult]:
    """批次建立並嘗試模擬寄送通知。"""
    raise NotImplementedError("TODO(PR3): implement create_and_send_batch_notifications")


def retry_failed_notifications(
    notification_ids: Sequence[str],
    *,
    session: Session | None = None,
) -> list[NotificationRecord]:
    """FR-43, FR-49: 館員主動重試待寄送或失敗通知（成功者不重送）並寫入稽核紀錄。"""
    raise NotImplementedError("TODO(PR3): implement retry_failed_notifications")


def list_notifications(
    *,
    status: NotificationStatus | None = None,
    recipient_id: str | None = None,
    session: Session | None = None,
) -> list[NotificationRecord]:
    """查詢通知紀錄供館員檢視與重試。"""
    raise NotImplementedError("TODO(PR3): implement list_notifications")