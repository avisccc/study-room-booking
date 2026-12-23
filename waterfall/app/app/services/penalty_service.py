from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.models import PointAdjustmentLog, SuspensionRecord


@dataclass(frozen=True)
class StudentPenaltyStatus:
    student_db_id: str
    current_points: int
    is_suspended: bool
    active_suspension: SuspensionRecord | None
    auto_decayed_count: int


def sync_student_penalties_and_suspension(
    student_db_id: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> StudentPenaltyStatus:
    """
    FR-35, FR-39, FR-40, FR-48:
    無背景排程被動補算：
    - 下次恢復時間 = max(最早未抵銷記點 + 7 天, 前次自動恢復 + 7 天)（無前次則取第一項）
    - 清零後新記點重新起算；自動恢復不提前解除現有停權
    - 已過期停權標記 is_active=False；純查詢不因既有 >=3 點重新啟動停權
    - 全部抵銷清零時須將 Student.last_auto_decay_at 重設為 None，停權解除須填入 ended_at 與 end_reason
    """
    raise NotImplementedError("TODO(PR3): implement sync_student_penalties_and_suspension")


def check_student_booking_eligibility(
    student_db_id: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> tuple[bool, str | None, StudentPenaltyStatus]:
    """FR-16: 檢查學生目前是否可成立／遞補自身預約（內部先呼叫補算）。"""
    raise NotImplementedError("TODO(PR3): implement check_student_booking_eligibility")


def add_no_show_penalty_point(
    student_db_id: str,
    source_booking_id: str,
    *,
    occurred_at: datetime | None = None,
    session: Session | None = None,
) -> StudentPenaltyStatus:
    """FR-37, FR-38, FR-39: 未到場記 1 點並評估啟動或延長 7 天停權。"""
    raise NotImplementedError("TODO(PR3): implement add_no_show_penalty_point")


def adjust_student_points_by_librarian(
    student_db_id: str,
    delta: int,
    reason: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
    librarian_account_id: str | None = None,
) -> tuple[PointAdjustmentLog, StudentPenaltyStatus]:
    """FR-36, FR-38, FR-39, FR-49: 手動加減點（FIFO 減點；減至 <3 立即解除停權）。"""
    raise NotImplementedError("TODO(PR3): implement adjust_student_points_by_librarian")