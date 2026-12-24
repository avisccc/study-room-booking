from dataclasses import dataclass


@dataclass(frozen=True)
class ExpiryResult:
    """本次補算實際結案的紀錄與新增的待寄通知，交由外層彙整。"""

    expired_ids: list[str]
    enqueued_notification_ids: list[str]
