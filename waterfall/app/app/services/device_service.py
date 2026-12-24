from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.extensions import db
from app.models import VirtualDevice
from app.time_utils import CampusTime


class DeviceGateway(Protocol):
    """對應 SDS D2 Port：只執行設備狀態切換，不反查 Booking。"""

    def set_power(
        self,
        room_id: str,
        on: bool,
        reason: str,
        *,
        action: str | None = None,
        now: datetime | None = None,
        session: Session | None = None,
    ) -> list[VirtualDevice]: ...


def _resolve_session(session: Session | None) -> Session:
    return session if session is not None else db.session


def _resolve_now(now: datetime | None) -> datetime:
    return CampusTime.ensure_utc(now) if now is not None else datetime.now(timezone.utc)


class VirtualDeviceGateway:
    """獨立虛擬設備介面（FR-45, FR-47），狀態持久化於 virtual_devices 表。"""

    def set_power(
        self,
        room_id: str,
        on: bool,
        reason: str,
        *,
        action: str | None = None,
        now: datetime | None = None,
        session: Session | None = None,
    ) -> list[VirtualDevice]:
        sess = _resolve_session(session)
        current_now = _resolve_now(now)
        cleaned_reason = (reason or "").strip() or ("ACTIVATE" if on else "DEACTIVATE")
        action_label = (action or ("ACTIVATE" if on else "DEACTIVATE")).strip()

        stmt = (
            select(VirtualDevice)
            .where(VirtualDevice.room_id == room_id)
            .order_by(VirtualDevice.name.asc(), VirtualDevice.id.asc())
        )
        if sess.get_bind(mapper=VirtualDevice).dialect.name == "postgresql":
            # 等待列鎖期間其他交易可能已切換設備，須更新 Session 中的舊狀態。
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        devices = list(sess.execute(stmt).scalars().all())

        changed: list[VirtualDevice] = []
        for device in devices:
            # 狀態未改變時略過，避免重複關閉／開啟覆寫原始時間與原因 (FR-47)
            if device.is_activated == on:
                continue
            device.is_activated = on
            device.last_control_action = action_label
            device.trigger_reason = cleaned_reason
            device.updated_at = current_now
            changed.append(device)

        if changed:
            sess.flush()
        return changed


def list_virtual_devices(
    *,
    room_id: str | None = None,
    session: Session | None = None,
) -> list[VirtualDevice]:
    """FR-45: 查詢所有（或指定房間之）虛擬設備狀態（不含學生個資）。"""
    sess = _resolve_session(session)
    stmt = (
        select(VirtualDevice)
        .options(selectinload(VirtualDevice.room))
        .order_by(VirtualDevice.room_id.asc(), VirtualDevice.name.asc())
    )
    if room_id is not None:
        stmt = stmt.where(VirtualDevice.room_id == room_id)
    return list(sess.execute(stmt).scalars().all())


def set_room_device_power(
    room_id: str,
    *,
    on: bool,
    reason: str,
    action: str | None = None,
    gateway: DeviceGateway | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[VirtualDevice]:
    """
    純狀態切換介面（供 A 的 booking_service.activate_devices 於完成 FR-46 權限檢查後呼叫）。
    回傳實際發生狀態變更的設備清單。
    """
    gw = gateway if gateway is not None else VirtualDeviceGateway()
    return gw.set_power(room_id, on, reason, action=action, now=now, session=session)


def deactivate_room_devices_on_end_or_no_show(
    room_id: str,
    reason: str,
    *,
    gateway: DeviceGateway | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[VirtualDevice]:
    """
    FR-34, FR-47: 完成、提前結束或未到場時關閉該房間所有已啟用設備並記錄原因；
    若設備已關閉則不重複更新紀錄，回傳實際被關閉之設備清單。
    """
    return set_room_device_power(
        room_id,
        on=False,
        reason=reason,
        action="DEACTIVATE",
        gateway=gateway,
        now=now,
        session=session,
    )