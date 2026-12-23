from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence

from sqlalchemy.orm import Session

from app.models import RoomOpenSchedule, StudyRoom


@dataclass(frozen=True)
class RoomSearchFilter:
    active_only: bool = True
    min_capacity: int | None = None
    equipment_tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenScheduleInput:
    open_hour: int
    close_hour: int
    day_of_week: int | None = None
    specific_date: date | None = None


def list_study_rooms(
    room_filter: RoomSearchFilter | None = None,
    *,
    session: Session | None = None,
) -> list[StudyRoom]:
    """FR-03, FR-04: 查詢符合容量與固定設備標籤條件之討論室。"""
    raise NotImplementedError("TODO(PR2): implement list_study_rooms")


def get_study_room_by_id(
    room_id: str,
    *,
    session: Session | None = None,
) -> StudyRoom | None:
    """依主鍵取得討論室與其開放時間。"""
    raise NotImplementedError("TODO(PR2): implement get_study_room_by_id")


def is_within_room_open_schedule(
    room_id: str,
    start_time: datetime,
    end_time: datetime,
    *,
    session: Session | None = None,
) -> tuple[bool, str | None]:
    """FR-17: 檢查 [start_time, end_time) 是否完整落於 Asia/Taipei 對應開放時間內。"""
    raise NotImplementedError("TODO(PR2): implement is_within_room_open_schedule")


def create_study_room(
    name: str,
    capacity: int,
    equipment_tags: Sequence[str],
    *,
    session: Session | None = None,
    librarian_account_id: str | None = None,
) -> StudyRoom:
    """FR-05, FR-49: 新增討論室（同步建立初始虛擬設備與稽核紀錄）。"""
    raise NotImplementedError("TODO(PR2): implement create_study_room")


def update_study_room(
    room_id: str,
    *,
    name: str | None = None,
    capacity: int | None = None,
    librarian_account_id: str | None = None,
    equipment_tags: Sequence[str] | None = None,
    session: Session | None = None,
) -> StudyRoom:
    """FR-05, FR-49: 修改討論室（不得縮小容量至無法容納既有有效預約）。"""
    raise NotImplementedError("TODO(PR2): implement update_study_room")


def deactivate_study_room(
    room_id: str,
    *,
    librarian_account_id: str | None = None,
    session: Session | None = None,
) -> StudyRoom:
    """FR-05, FR-49: 停用討論室（有未結束有效預約時拒絕；不刪除歷史資料）。"""
    raise NotImplementedError("TODO(PR2): implement deactivate_study_room")


def update_room_open_schedules(
    room_id: str,
    schedules: Sequence[OpenScheduleInput],
    *,
    librarian_account_id: str | None = None,
    session: Session | None = None,
) -> list[RoomOpenSchedule]:
    """FR-06, FR-49: 更新開放時間（若會破壞既有有效預約則拒絕）。"""
    raise NotImplementedError("TODO(PR2): implement update_room_open_schedules")