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
    marked_no_show_ids: list[str]
    completed_ids: list[str]
    expired_pending_ids: list[str]


def reconcile_bookings_in_scope(
    scope: ReconcileScope,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> ReconcileResult:
    """
    FR-33, FR-34, FR-37, FR-47, FR-48, NFR-13:
    被動關聯更新（以條件更新確保冪等）：
    1. 已預約且逾 start_time + 10 分鐘 -> NO_SHOW、記 1 點、檢查停權、關閉設備
    2. 已報到且到達 end_time -> COMPLETED、關閉設備
    3. 待確認且到達 start_time -> CANCELLED、關閉未回覆邀請
    """
    raise NotImplementedError("TODO(PR4): implement reconcile_bookings_in_scope")


def check_in_booking(
    booking_id: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> Booking:
    """FR-32, FR-49: 館員於 [start_time, start_time + 10min] 內辦理報到並寫入稽核紀錄。"""
    raise NotImplementedError("TODO(PR4): implement check_in_booking")


def complete_booking_early(
    booking_id: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> Booking:
    """FR-34, FR-47, FR-49: 館員提前結束已報到預約、關閉設備並寫入稽核紀錄。"""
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