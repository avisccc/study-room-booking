"""SDS §5.2：外層先補算相關狀態，寫入前在同一交易鎖定後重驗。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Sequence

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.models import Booking, BookingStatus, Student
from app.services import penalty_service, room_service
from app.services.time_slot import TimeSlot


class Violation(str, Enum):
    START_NOT_FUTURE = "開始時間須晚於現在"
    ROOM_UNAVAILABLE = "房間不存在或已停用"
    OUTSIDE_SCHEDULE = "時段未完整落在開放時間內"
    ROOM_CONFLICT = "房間時段已被占用"
    INVALID_PARTICIPANTS = "參與者不存在、重複或包含預約者"
    OVER_CAPACITY = "人數超過房間容量"
    REQUESTER_INELIGIBLE = "預約者目前無法成立預約"
    DAILY_LIMIT = "每日有效預約不得超過 8 小時"
    BOOKING_LIMIT = "有效預約不得超過 10 筆"
    INVALID_ORIGINAL = "找不到本人可修改的已預約紀錄"
    CHANGE_DEADLINE = "原、新開始時間皆須距現在至少 3 小時"


@dataclass(frozen=True)
class AvailabilityResult:
    violations: frozenset[Violation]
    # 資格補算可能建立通知，即使本次預約被拒絕也要交給外層交易。
    enqueued_notification_ids: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return not self.violations

    @property
    def only_room_conflict(self) -> bool:
        return self.violations == {Violation.ROOM_CONFLICT}


def _active_bookings(now: datetime, exclude_booking_id: str | None = None) -> Select:
    """FR-19：占房、每日時數、有效筆數共用同一篩選條件。"""
    if now.utcoffset() != timedelta(0):
        raise ValueError("now 須為帶時區的 UTC 時間")
    query = select(Booking.start_time, Booking.end_time).where(
        Booking.status.in_((BookingStatus.BOOKED, BookingStatus.CHECKED_IN)),
        Booking.end_time > now,
    )
    if exclude_booking_id is not None:
        query = query.where(Booking.id != exclude_booking_id)
    return query


def _room_violations(
    room_id: str,
    slot: TimeSlot,
    party_size: int,
    active: Select,
    now: datetime,
    session: Session,
) -> set[Violation]:
    issues = set()
    if slot.start <= now:
        issues.add(Violation.START_NOT_FUTURE)

    room = room_service.get_study_room_by_id(room_id, session=session)
    if room is None or not room.is_active:
        issues.add(Violation.ROOM_UNAVAILABLE)
    else:
        if party_size > room.capacity:
            issues.add(Violation.OVER_CAPACITY)
        schedule = room_service.is_within_room_open_schedule(
            room_id, slot.start, slot.end, session=session
        )
        # main 骨架回傳 (bool, reason)，C 的房間服務直接回傳 bool。
        covered = schedule[0] if isinstance(schedule, tuple) else schedule
        if not covered:
            issues.add(Violation.OUTSIDE_SCHEDULE)

    # 與 TimeSlot.overlaps 相同的半開區間，僅查是否占用，不取他人資料。
    overlap = active.where(
        Booking.room_id == room_id,
        Booking.start_time < slot.end,
        Booking.end_time > slot.start,
    )
    if session.scalar(select(overlap.exists())):
        issues.add(Violation.ROOM_CONFLICT)
    return issues


def _booking_time(value: datetime, *, sqlite: bool) -> datetime:
    # 僅 SQLite 的 UTC 欄位讀回時會遺失 tzinfo，不推測外部輸入的時區。
    if value.utcoffset() is None:
        if not sqlite:
            raise ValueError("預約紀錄缺少時區")
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _quota_violations(
    requester_id: str, slot: TimeSlot, active: Select, session: Session
) -> set[Violation]:
    issues = set()
    bookings = session.execute(active.where(Booking.requester_id == requester_id)).all()
    if len(bookings) >= 10:
        issues.add(Violation.BOOKING_LIMIT)

    requested = slot.hours_by_date()
    total = requested.copy()
    sqlite = session.get_bind(mapper=Booking).dialect.name == "sqlite"
    for start, end in bookings:
        existing = TimeSlot.create(
            _booking_time(start, sqlite=sqlite),
            _booking_time(end, sqlite=sqlite),
            campus_tz=slot.campus_tz,
        )
        total.update(existing.hours_by_date())
    if any(total[day] > 8 for day in requested):
        issues.add(Violation.DAILY_LIMIT)
    return issues


class AvailabilityPolicy:
    @staticmethod
    def check_room(
        room_id: str, slot: TimeSlot, *, now: datetime, session: Session
    ) -> AvailabilityResult:
        """FR-03、04：查詢房間使用狀況，不檢查個人額度及停權。"""
        issues = _room_violations(room_id, slot, 1, _active_bookings(now), now, session)
        return AvailabilityResult(frozenset(issues))

    @staticmethod
    def check(
        room_id: str,
        slot: TimeSlot,
        requester_id: str,
        participant_ids: Sequence[str] = (),
        exclude_booking_id: str | None = None,
        *,
        now: datetime,
        session: Session,
    ) -> AvailabilityResult:
        """傳入 Student.id。只有修改既有 BOOKED 時才指定 exclude_booking_id。"""
        active = _active_bookings(now, exclude_booking_id)
        participants = set(participant_ids)
        issues = _room_violations(room_id, slot, 1 + len(participants), active, now, session)
        if participants:
            known = set(session.scalars(select(Student.id).where(Student.id.in_(participants))))
            if (
                requester_id in participants
                or len(participants) != len(participant_ids)
                or participants != known
            ):
                issues.add(Violation.INVALID_PARTICIPANTS)

        notification_ids = ()
        if exclude_booking_id is None:
            # FR-16 僅限制新成立／遞補的預約者，參與者與既有預約修改不適用。
            eligibility = penalty_service.check_student_booking_eligibility(
                requester_id, now=now, session=session
            )
            notification_ids = tuple(eligibility.enqueued_notification_ids)
            if not eligibility.eligible:
                issues.add(Violation.REQUESTER_INELIGIBLE)
        else:
            earliest = now + timedelta(hours=3)
            original_in_time = session.scalar(
                select(Booking.start_time >= earliest).where(
                    Booking.id == exclude_booking_id,
                    Booking.requester_id == requester_id,
                    Booking.status == BookingStatus.BOOKED,
                )
            )
            if original_in_time is None:
                issues.add(Violation.INVALID_ORIGINAL)
            elif not original_in_time or slot.start < earliest:
                issues.add(Violation.CHANGE_DEADLINE)

        # FR-23：即使房間衝突也要檢查其餘限制，才能分辨是否僅房間衝突。
        issues.update(_quota_violations(requester_id, slot, active, session))
        return AvailabilityResult(frozenset(issues), notification_ids)
