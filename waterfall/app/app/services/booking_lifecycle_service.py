from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence

from sqlalchemy.orm import Session

from app.models import Booking


@dataclass(frozen=True)
class ReconcileScope:
    room_ids: tuple[str, ...] | None = None
    student_db_id: str | None = None
    booking_ids: tuple[str, ...] | None = None
    start_from: datetime | None = None
    start_to: datetime | None = None


@dataclass(frozen=True)
class ReconcileResult:
    expired_pending_ids: list[str]
    marked_no_show_ids: list[str]
    completed_ids: list[str]
    expired_waitlist_ids: list[str]


def reconcile_bookings_in_scope(
    scope: ReconcileScope,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> ReconcileResult:
    """
    FR-33, FR-34, FR-37, FR-47, FR-48, NFR-13, SDS 5.7 固定順序（條件更新確保冪等）：
    1. 待確認申請逾期（PENDING_CONFIRMATION 且 now >= start_time）-> CANCELLED、結束未回覆邀請、enqueue 通知
    2. 其他到期預約狀態與設備同步（BOOKED 逾 +10 分鐘 -> NO_SHOW 關設備；CHECKED_IN 達 end_time -> COMPLETED 關設備）
    3. 未到場記點與停權評估（透過 penalty_service 並 enqueue 通知）
    4. 範圍內候補失效（now >= start_time 之 WAITING -> EXPIRED、更新 status_changed_at、enqueue 通知）
    5. 點數自動恢復與停權自然到期（不因既有 >=3 點重啟停權）
    6. 必要提醒（開始 <=30 分鐘、結束 <=10 分鐘，僅預約者且去重）
    """
    raise NotImplementedError("TODO(PR4): implement reconcile_bookings_in_scope")


def check_in_booking(
    booking_id: str,
    *,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> Booking:
    """FR-32, FR-49: 館員於 [start_time, start_time + 10min] 內辦理報到並寫入稽核紀錄（含 account_id）。"""
    raise NotImplementedError("TODO(PR4): implement check_in_booking")


def complete_booking_early(
    booking_id: str,
    *,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> Booking:
    """FR-34, FR-47, FR-49: 館員提前結束已報到預約、關閉設備並寫入稽核紀錄（含 account_id）。"""
    raise NotImplementedError("TODO(PR4): implement complete_booking_early")


def query_bookings_for_librarian(
    *,
    target_date: date | None = None,
    room_id: str | None = None,
    start_hour: int | None = None,
    end_hour: int | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> Sequence[Booking]:
    """
    FR-07, FR-42, FR-48:
    館員查詢預約並觸發範圍內到期更新與提醒（僅通知預約者且去重）：
    - 開始提醒：已預約、尚未開始且距開始 <= 30 分鐘
    - 結束提醒：已預約或已報到、尚未結束且距結束 <= 10 分鐘
    """
    raise NotImplementedError("TODO(PR4): implement query_bookings_for_librarian")