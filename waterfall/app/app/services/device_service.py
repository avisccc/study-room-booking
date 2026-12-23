from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.models import VirtualDevice


def list_virtual_devices(*, session: Session | None = None) -> list[VirtualDevice]:
    """FR-45: 取得所有討論室之虛擬設備目前狀態。"""
    raise NotImplementedError("TODO(PR3): implement list_virtual_devices")


def activate_device_by_requester(
    booking_id: str,
    requester_student_db_id: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[VirtualDevice]:
    """FR-46: 僅已報到預約之預約者本人於有效使用期間可啟用對應房間設備。"""
    raise NotImplementedError("TODO(PR3): implement activate_device_by_requester")


def deactivate_room_devices_on_end_or_no_show(
    room_id: str,
    reason: str,
    *,
    session: Session | None = None,
) -> list[VirtualDevice]:
    """FR-47: 預約完成或未到場時關閉設備並保留觸發原因與時間。"""
    raise NotImplementedError("TODO(PR3): implement deactivate_room_devices_on_end_or_no_show")