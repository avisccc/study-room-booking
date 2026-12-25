from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.extensions import db
from app.models import (
    Booking,
    BookingStatus,
    LibrarianActionType,
    LibrarianAuditLog,
    RoomOpenSchedule,
    StudyRoom,
    VirtualDevice,
)
from app.services.row_locks import lock_rooms
from app.time_utils import CampusTime

_ACTIVE_OCCUPYING_STATUSES = (BookingStatus.BOOKED, BookingStatus.CHECKED_IN)


class RoomError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ScheduleRuleInput:
    open_hour: int
    close_hour: int
    day_of_week: int | None = None
    specific_date: date | None = None


@dataclass(frozen=True)
class RoomFilter:
    include_inactive: bool = False
    min_capacity: int | None = None
    equipment_tags: tuple[str, ...] = ()
    start_time: datetime | None = None
    end_time: datetime | None = None
    only_available: bool = False


@dataclass(frozen=True)
class RoomScheduleView:
    day_of_week: int | None
    specific_date: date | None
    open_hour: int
    close_hour: int


@dataclass(frozen=True)
class RoomView:
    id: str
    name: str
    capacity: int
    equipment_tags: tuple[str, ...]
    is_active: bool
    available: bool | None
    schedules: tuple[RoomScheduleView, ...]


def _resolve_session(session: Session | None) -> Session:
    return session if session is not None else db.session


def _resolve_now(now: datetime | None) -> datetime:
    return CampusTime.ensure_utc(now) if now is not None else datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _lock_room_for_update(sess: Session, room_id: str) -> StudyRoom:
    locked = lock_rooms(sess, (room_id,))
    if not locked:
        raise RoomError(404, "ROOM_NOT_FOUND", "找不到指定的討論室。")
    return locked[0]


def _normalize_tags(tags: Sequence[str] | None) -> list[str]:
    if not tags:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for raw in tags:
        cleaned = (raw or "").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _validate_capacity(capacity: int) -> int:
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity <= 0:
        raise RoomError(400, "INVALID_CAPACITY", "容納人數必須為正整數。")
    return capacity


def _validate_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        raise RoomError(400, "INVALID_NAME", "房間名稱不得為空白。")
    return cleaned


def _validate_schedule_rule(rule: ScheduleRuleInput) -> None:
    has_dow = rule.day_of_week is not None
    has_date = rule.specific_date is not None
    if has_dow == has_date:
        raise RoomError(
            400,
            "INVALID_SCHEDULE_TARGET",
            "每筆開放時間須擇一指定 day_of_week 或 specific_date。",
        )
    if has_dow and (
        isinstance(rule.day_of_week, bool)
        or not isinstance(rule.day_of_week, int)
        or not (0 <= rule.day_of_week <= 6)
    ):
        raise RoomError(400, "INVALID_DAY_OF_WEEK", "day_of_week 必須介於 0（週一）到 6（週日）。")
    if (
        isinstance(rule.open_hour, bool)
        or isinstance(rule.close_hour, bool)
        or not isinstance(rule.open_hour, int)
        or not isinstance(rule.close_hour, int)
        or not (0 <= rule.open_hour <= 23)
        or not (1 <= rule.close_hour <= 24)
        or rule.close_hour <= rule.open_hour
    ):
        raise RoomError(400, "INVALID_SCHEDULE_HOURS", "開放時間須符合 0 <= open_hour < close_hour <= 24。")


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda item: (item[0], item[1]))
    merged: list[tuple[datetime, datetime]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _rules_cover_interval(
    rules: Sequence[ScheduleRuleInput | RoomOpenSchedule],
    start_utc: datetime,
    end_utc: datetime,
) -> bool:
    if end_utc <= start_utc:
        return False
    current_date = CampusTime.local_date(start_utc)
    while True:
        day_start_utc, day_end_utc = CampusTime.taipei_day_bounds(current_date)
        if day_start_utc >= end_utc:
            break
        seg_start = max(start_utc, day_start_utc)
        seg_end = min(end_utc, day_end_utc)

        specific = [r for r in rules if r.specific_date == current_date]
        effective = (
            specific
            if specific
            else [
                r
                for r in rules
                if r.specific_date is None and r.day_of_week == current_date.weekday()
            ]
        )
        raw_intervals = [
            (
                CampusTime.make_taipei_datetime(current_date, r.open_hour, 0),
                CampusTime.make_taipei_datetime(current_date, r.close_hour, 0),
            )
            for r in effective
        ]
        merged = _merge_intervals(raw_intervals)
        if not any(iv_start <= seg_start and iv_end >= seg_end for iv_start, iv_end in merged):
            return False
        current_date += timedelta(days=1)
    return True


def _get_effective_bookings_for_room(
    sess: Session, room_id: str, now_utc: datetime
) -> list[Booking]:
    stmt = (
        select(Booking)
        .options(selectinload(Booking.participants))
        .where(
            Booking.room_id == room_id,
            Booking.status.in_(_ACTIVE_OCCUPYING_STATUSES),
            Booking.end_time > now_utc,
        )
        .execution_options(populate_existing=True)
    )
    return list(sess.execute(stmt).scalars().all())


def _write_audit_log(
    sess: Session,
    *,
    account_id: str | None,
    action_type: LibrarianActionType,
    target_id: str,
    details: dict[str, object],
    now_utc: datetime,
) -> None:
    sess.add(
        LibrarianAuditLog(
            account_id=account_id,
            action_type=action_type,
            target_type="StudyRoom",
            target_id=target_id,
            details=json.dumps(details, ensure_ascii=False, default=str),
            created_at=now_utc,
        )
    )


def get_study_room_by_id(
    room_id: str,
    *,
    session: Session | None = None,
) -> StudyRoom | None:
    sess = _resolve_session(session)
    stmt = (
        select(StudyRoom)
        .options(selectinload(StudyRoom.open_schedules))
        .where(StudyRoom.id == room_id)
    )
    return sess.execute(stmt).scalar_one_or_none()


def is_within_room_open_schedule(
    room_id: str,
    start_time: datetime,
    end_time: datetime,
    *,
    require_active: bool = True,
    session: Session | None = None,
) -> bool:
    """FR-03, FR-17: 檢查 [start_time, end_time) 是否完整落於該房開放時間內（Asia/Taipei）。"""
    start_utc = CampusTime.ensure_utc(start_time)
    end_utc = CampusTime.ensure_utc(end_time)
    if end_utc <= start_utc:
        return False
    room = get_study_room_by_id(room_id, session=session)
    if room is None:
        return False
    if require_active and not room.is_active:
        return False
    return _rules_cover_interval(room.open_schedules, start_utc, end_utc)


def list_study_rooms(
    room_filter: RoomFilter | None = None,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[RoomView]:
    """FR-02, FR-03, FR-04: 查詢房間與指定時段可預約狀態（不揭露任何預約者或參與者個資）。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    rf = room_filter or RoomFilter()

    if (rf.start_time is None) != (rf.end_time is None):
        raise RoomError(400, "INVALID_TIME_RANGE", "查詢時段必須同時提供開始與結束時間。")

    start_utc: datetime | None = None
    end_utc: datetime | None = None
    if rf.start_time is not None and rf.end_time is not None:
        start_utc = CampusTime.ensure_utc(rf.start_time)
        end_utc = CampusTime.ensure_utc(rf.end_time)
        if end_utc <= start_utc:
            raise RoomError(400, "INVALID_TIME_RANGE", "結束時間必須晚於開始時間。")

    stmt = select(StudyRoom).options(selectinload(StudyRoom.open_schedules)).order_by(StudyRoom.name.asc())
    if not rf.include_inactive:
        stmt = stmt.where(StudyRoom.is_active.is_(True))
    if rf.min_capacity is not None:
        stmt = stmt.where(StudyRoom.capacity >= rf.min_capacity)
    rooms = list(sess.execute(stmt).scalars().all())

    required_tags = {t.strip().lower() for t in rf.equipment_tags if t and t.strip()}

    conflicted_room_ids: set[str] = set()
    if start_utc is not None and end_utc is not None and rooms:
        room_ids = [r.id for r in rooms]
        conflict_stmt = select(Booking.room_id).where(
            Booking.room_id.in_(room_ids),
            Booking.status.in_(_ACTIVE_OCCUPYING_STATUSES),
            Booking.end_time > current_now,
            Booking.start_time < end_utc,
            Booking.end_time > start_utc,
        )
        conflicted_room_ids = set(sess.execute(conflict_stmt).scalars().all())

    views: list[RoomView] = []
    for room in rooms:
        room_tags_lower = {str(t).strip().lower() for t in (room.equipment_tags or [])}
        if required_tags and not required_tags.issubset(room_tags_lower):
            continue

        available: bool | None = None
        if start_utc is not None and end_utc is not None:
            is_open = _rules_cover_interval(room.open_schedules, start_utc, end_utc)
            available = room.is_active and is_open and (room.id not in conflicted_room_ids)
            if rf.only_available and not available:
                continue

        ordered_schedules = sorted(
            room.open_schedules,
            key=lambda s: (
                1 if s.specific_date is not None else 0,
                s.specific_date or date.min,
                s.day_of_week if s.day_of_week is not None else -1,
                s.open_hour,
            ),
        )
        views.append(
            RoomView(
                id=room.id,
                name=room.name,
                capacity=room.capacity,
                equipment_tags=tuple(str(t) for t in (room.equipment_tags or [])),
                is_active=room.is_active,
                available=available,
                schedules=tuple(
                    RoomScheduleView(
                        day_of_week=s.day_of_week,
                        specific_date=s.specific_date,
                        open_hour=s.open_hour,
                        close_hour=s.close_hour,
                    )
                    for s in ordered_schedules
                ),
            )
        )
    return views


def create_study_room(
    name: str,
    capacity: int,
    equipment_tags: Sequence[str] = (),
    *,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> StudyRoom:
    """FR-05, FR-49: 新增討論室（同步建立虛擬設備）並寫入館員稽核紀錄。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    cleaned_name = _validate_name(name)
    valid_capacity = _validate_capacity(capacity)
    cleaned_tags = _normalize_tags(equipment_tags)

    exists = sess.execute(select(StudyRoom.id).where(StudyRoom.name == cleaned_name)).scalar_one_or_none()
    if exists is not None:
        raise RoomError(409, "DUPLICATE_ROOM_NAME", f"討論室名稱「{cleaned_name}」已存在。")

    room = StudyRoom(
        name=cleaned_name,
        capacity=valid_capacity,
        equipment_tags=cleaned_tags,
        is_active=True,
    )
    sess.add(room)
    sess.flush()

    sess.add(
        VirtualDevice(
            room_id=room.id,
            name=f"{cleaned_name} 門禁與電源",
            is_activated=False,
            last_control_action="INIT",
            trigger_reason="ROOM_CREATE",
        )
    )
    _write_audit_log(
        sess,
        account_id=librarian_account_id,
        action_type=LibrarianActionType.ROOM_CREATE,
        target_id=room.id,
        details={"name": cleaned_name, "capacity": valid_capacity, "equipment_tags": cleaned_tags},
        now_utc=current_now,
    )
    sess.flush()
    return room


def update_study_room(
    room_id: str,
    *,
    name: str | None = None,
    capacity: int | None = None,
    equipment_tags: Sequence[str] | None = None,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> StudyRoom:
    """FR-05, FR-49: 修改討論室；不得將容量縮減至低於既有有效預約人數。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    room = _lock_room_for_update(sess, room_id)

    changes: dict[str, object] = {}

    if name is not None:
        cleaned_name = _validate_name(name)
        if cleaned_name != room.name:
            dup = sess.execute(
                select(StudyRoom.id).where(StudyRoom.name == cleaned_name, StudyRoom.id != room.id)
            ).scalar_one_or_none()
            if dup is not None:
                raise RoomError(409, "DUPLICATE_ROOM_NAME", f"討論室名稱「{cleaned_name}」已存在。")
            changes["name"] = {"before": room.name, "after": cleaned_name}
            room.name = cleaned_name

    if capacity is not None:
        valid_capacity = _validate_capacity(capacity)
        if valid_capacity < room.capacity:
            active_bookings = _get_effective_bookings_for_room(sess, room.id, current_now)
            for b in active_bookings:
                headcount = 1 + len(b.participants)
                if headcount > valid_capacity:
                    raise RoomError(
                        409,
                        "CAPACITY_BELOW_ACTIVE_BOOKING",
                        f"仍有有效預約需要 {headcount} 人座位，無法將容量調降至 {valid_capacity}。",
                    )
        if valid_capacity != room.capacity:
            changes["capacity"] = {"before": room.capacity, "after": valid_capacity}
            room.capacity = valid_capacity

    if equipment_tags is not None:
        cleaned_tags = _normalize_tags(equipment_tags)
        if cleaned_tags != list(room.equipment_tags or []):
            changes["equipment_tags"] = {"before": list(room.equipment_tags or []), "after": cleaned_tags}
            room.equipment_tags = cleaned_tags

    if changes:
        _write_audit_log(
            sess,
            account_id=librarian_account_id,
            action_type=LibrarianActionType.ROOM_UPDATE,
            target_id=room.id,
            details=changes,
            now_utc=current_now,
        )
        sess.flush()
    return room


def deactivate_study_room(
    room_id: str,
    *,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> StudyRoom:
    """FR-05, FR-49: 停用討論室（保留歷史）；存在有效預約時拒絕停用。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    room = _lock_room_for_update(sess, room_id)

    if not room.is_active:
        return room

    active_bookings = _get_effective_bookings_for_room(sess, room.id, current_now)
    if active_bookings:
        raise RoomError(
            409,
            "ROOM_HAS_ACTIVE_BOOKINGS",
            f"尚有 {len(active_bookings)} 筆有效預約，無法停用此討論室。",
        )

    room.is_active = False
    _write_audit_log(
        sess,
        account_id=librarian_account_id,
        action_type=LibrarianActionType.ROOM_DEACTIVATE,
        target_id=room.id,
        details={"name": room.name, "is_active": {"before": True, "after": False}},
        now_utc=current_now,
    )
    sess.flush()
    return room


def update_room_open_schedules(
    room_id: str,
    schedules: Sequence[ScheduleRuleInput],
    *,
    replace_all_weekly: bool = False,
    clear_specific_dates: Sequence[date] = (),
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> list[RoomOpenSchedule]:
    """
    FR-06, FR-49: 更新討論室開放時間；不得使既有有效預約（BOOKED/CHECKED_IN）不受涵蓋。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    room = _lock_room_for_update(sess, room_id)

    for rule in schedules:
        _validate_schedule_rule(rule)

    existing_rows = list(
        sess.execute(
            select(RoomOpenSchedule)
            .where(RoomOpenSchedule.room_id == room.id)
            .execution_options(populate_existing=True)
        ).scalars().all()
    )

    updated_dows = {r.day_of_week for r in schedules if r.day_of_week is not None}
    updated_dates = {r.specific_date for r in schedules if r.specific_date is not None} | set(
        clear_specific_dates
    )

    rows_to_delete: list[RoomOpenSchedule] = []
    kept_rules: list[ScheduleRuleInput] = []
    for row in existing_rows:
        should_remove = (
            (row.specific_date is None and (replace_all_weekly or row.day_of_week in updated_dows))
            or (row.specific_date is not None and row.specific_date in updated_dates)
        )
        if should_remove:
            rows_to_delete.append(row)
        else:
            kept_rules.append(
                ScheduleRuleInput(
                    day_of_week=row.day_of_week,
                    specific_date=row.specific_date,
                    open_hour=row.open_hour,
                    close_hour=row.close_hour,
                )
            )

    candidate_rules = kept_rules + list(schedules)

    # 先以記憶體模擬新開放時間驗證所有既有有效預約，避免產生髒寫入
    active_bookings = _get_effective_bookings_for_room(sess, room.id, current_now)
    for b in active_bookings:
        if not _rules_cover_interval(candidate_rules, _as_utc(b.start_time), _as_utc(b.end_time)):
            raise RoomError(
                409,
                "SCHEDULE_CONFLICTS_WITH_BOOKING",
                "新的開放時間無法涵蓋既有有效預約，請先調整時段範圍。",
            )

    for row in rows_to_delete:
        sess.delete(row)

    new_rows: list[RoomOpenSchedule] = []
    for rule in schedules:
        row = RoomOpenSchedule(
            room_id=room.id,
            day_of_week=rule.day_of_week,
            specific_date=rule.specific_date,
            open_hour=rule.open_hour,
            close_hour=rule.close_hour,
        )
        sess.add(row)
        new_rows.append(row)

    _write_audit_log(
        sess,
        account_id=librarian_account_id,
        action_type=LibrarianActionType.SCHEDULE_UPDATE,
        target_id=room.id,
        details={
            "replace_all_weekly": replace_all_weekly,
            "clear_specific_dates": [d.isoformat() for d in clear_specific_dates],
            "updated_rules": [
                {
                    "day_of_week": r.day_of_week,
                    "specific_date": r.specific_date.isoformat() if r.specific_date else None,
                    "open_hour": r.open_hour,
                    "close_hour": r.close_hour,
                }
                for r in schedules
            ],
        },
        now_utc=current_now,
    )
    sess.flush()
    return new_rows