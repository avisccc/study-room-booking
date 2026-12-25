"""FR-26～31：候補名單及到期處理。外層負責補算、交易及提交後寄送。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Sequence

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    Booking,
    BookingInvitation,
    BookingStatus,
    InvitationStatus,
    Student,
    WaitlistEntry,
    WaitlistParticipant,
    WaitlistStatus,
)
from app.services import notification_service
from app.services.availability_policy import AvailabilityPolicy
from app.services.expiry_result import ExpiryResult
from app.services.row_locks import lock_rooms, lock_students
from app.services.time_slot import TimeSlot


class WaitlistError(Exception):
    """候補申請或退出的業務拒絕。"""

    def __init__(self, message: str, *, notification_ids: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.enqueued_notification_ids = notification_ids


@dataclass(frozen=True)
class WaitlistResult:
    entry: WaitlistEntry
    enqueued_notification_ids: tuple[str, ...] = ()


def _require_utc(value: datetime) -> None:
    if value.utcoffset() != timedelta(0):
        raise ValueError("時間須為帶時區的 UTC 時間")


def _notify(
    entry: WaitlistEntry, kind: notification_service.NotificationType, content: str, session: Session
) -> tuple[str, ...]:
    recipients = [entry.requester_id, *(p.student_id for p in entry.participants)]
    records = []
    for student_id in recipients:
        result = notification_service.enqueue_notification(
            notification_service.SendNotificationInput(
                recipient_id=student_id,
                business_event_key=f"waitlist:{entry.id}:{kind}",
                notification_type=kind,
                content=content,
            ),
            session=session,
        )
        if not result.deduplicated:
            records.append(result.record)
    session.flush()
    return tuple(record.id for record in records)


def _accepted_members(
    application_id: str, room_id: str, slot: TimeSlot, requester_id: str, session: Session
) -> list[str]:
    # 多人名單只能從同一筆、同一時段且已同意候補的申請取得。
    source = session.scalar(
        select(Booking.id).where(
            Booking.id == application_id,
            Booking.requester_id == requester_id,
            Booking.room_id == room_id,
            Booking.start_time == slot.start,
            Booking.end_time == slot.end,
            Booking.status == BookingStatus.PENDING_CONFIRMATION,
            Booking.agree_to_waitlist.is_(True),
        ).with_for_update()
    )
    if source is None:
        raise WaitlistError("找不到符合候補條件的原申請")
    replies = session.execute(
        select(BookingInvitation.invitee_id, BookingInvitation.status)
        .where(BookingInvitation.booking_id == source)
        .order_by(BookingInvitation.id)
        .with_for_update()
    ).all()
    if not replies or any(reply.status != InvitationStatus.ACCEPTED for reply in replies):
        raise WaitlistError("須全員接受後才能轉入多人候補")
    return [reply.invitee_id for reply in replies]


def join_waitlist(
    room_id: str,
    slot: TimeSlot,
    requester_id: str,
    *,
    agree_to_waitlist: bool,
    application_id: str | None = None,
    now: datetime,
    session: Session,
) -> WaitlistResult:
    """單人明確選擇候補，或由邀請流程在同一交易轉入並負責原申請結案。"""
    _require_utc(now)
    if agree_to_waitlist is not True:
        raise WaitlistError("預約者未同意候補")
    # 鎖住一定存在的房間列，讓兩個首次加入的請求也能依序檢查重複。
    rooms = lock_rooms(session, (room_id,))
    if not rooms:
        raise WaitlistError("找不到討論室")
    room = rooms[0]
    if not lock_students(session, Student.id == requester_id):
        raise WaitlistError("找不到預約者")
    members = [] if application_id is None else _accepted_members(
        application_id, room_id, slot, requester_id, session
    )
    result = AvailabilityPolicy.check(room_id, slot, requester_id, members, now=now, session=session)
    ids = result.enqueued_notification_ids
    if not result.only_room_conflict:
        reason = "時段未與有效預約重疊" if result.available else "、".join(sorted(v.value for v in result.violations))
        raise WaitlistError(reason, notification_ids=ids)
    duplicate = session.scalar(select(WaitlistEntry.id).where(
        WaitlistEntry.room_id == room_id,
        WaitlistEntry.requester_id == requester_id,
        WaitlistEntry.start_time == slot.start,
        WaitlistEntry.end_time == slot.end,
        WaitlistEntry.status == WaitlistStatus.WAITING,
    ).limit(1))
    if duplicate is not None:
        raise WaitlistError("已加入同房間、相同時段的候補", notification_ids=ids)
    entry = WaitlistEntry(
        room_id=room_id, requester_id=requester_id, start_time=slot.start, end_time=slot.end,
        status=WaitlistStatus.WAITING, created_at=now, status_changed_at=now, updated_at=now,
        participants=[WaitlistParticipant(student_id=key, created_at=now) for key in members],
    )
    session.add(entry)
    session.flush()
    # SRS §5.6 只有全員同意後轉候補才有加入通知。
    if members:
        ids += _notify(entry, "WAITLIST_JOINED", f"{room.name} 尚未預約成功，已轉為多人候補", session)
    return WaitlistResult(entry, ids)


def overdue_conditions(
    *,
    room_ids: Sequence[str] | None = None,
    student_db_id: str | None = None,
    waitlist_ids: Sequence[str] | None = None,
    start_from: datetime | None = None,
    start_to: datetime | None = None,
    now: datetime,
) -> list | None:
    """範圍內已到開始時間的候補。未限定對象時回傳 None。"""
    # now 已限定上界，只有上界而無下界或指定對象時不掃描整站歷史。
    if room_ids is None and waitlist_ids is None and student_db_id is None and start_from is None:
        return None
    conditions = [WaitlistEntry.status == WaitlistStatus.WAITING, WaitlistEntry.start_time <= now]
    if room_ids is not None:
        conditions.append(WaitlistEntry.room_id.in_(room_ids))
    if waitlist_ids is not None:
        conditions.append(WaitlistEntry.id.in_(waitlist_ids))
    if student_db_id is not None:
        conditions.append(or_(
            WaitlistEntry.requester_id == student_db_id,
            WaitlistEntry.participants.any(WaitlistParticipant.student_id == student_db_id),
        ))
    if start_from is not None:
        conditions.append(WaitlistEntry.start_time >= start_from)
    if start_to is not None:
        conditions.append(WaitlistEntry.start_time < start_to)
    return conditions


def expire_overdue_waitlist_entries(
    *,
    room_ids: Sequence[str] | None = None,
    student_db_id: str | None = None,
    waitlist_ids: Sequence[str] | None = None,
    start_from: datetime | None = None,
    start_to: datetime | None = None,
    now: datetime,
    session: Session,
) -> ExpiryResult:
    """只處理指定範圍的交集，起始時間採 [start_from, start_to)。"""
    _require_utc(now)
    for bound in (start_from, start_to):
        if bound is not None:
            _require_utc(bound)
    conditions = overdue_conditions(
        room_ids=room_ids, student_db_id=student_db_id, waitlist_ids=waitlist_ids,
        start_from=start_from, start_to=start_to, now=now,
    )
    if conditions is None:
        return ExpiryResult([], [])
    entries = session.scalars(
        select(WaitlistEntry).where(*conditions).order_by(WaitlistEntry.id)
        .with_for_update().execution_options(populate_existing=True)
    ).all()
    expired, notifications = [], []
    for entry in entries:
        changed = session.execute(
            update(WaitlistEntry)
            .where(WaitlistEntry.id == entry.id, WaitlistEntry.status == WaitlistStatus.WAITING)
            .values(status=WaitlistStatus.EXPIRED, status_changed_at=now, updated_at=now)
        )
        if changed.rowcount == 1:
            expired.append(entry.id)
            notifications.extend(_notify(
                entry, "WAITLIST_EXPIRED", f"{entry.room.name} 候補已到開始時間，候補失效", session
            ))
    return ExpiryResult(expired, notifications)


def withdraw_waitlist(
    waitlist_id: str, actor_id: str, *, now: datetime, session: Session
) -> WaitlistResult:
    """只有本人可退出。已到開始時間時回傳 EXPIRED 和待寄 ID，供外層保存。"""
    _require_utc(now)
    entry = session.scalar(
        select(WaitlistEntry).where(
            WaitlistEntry.id == waitlist_id,
            WaitlistEntry.requester_id == actor_id,
            WaitlistEntry.status == WaitlistStatus.WAITING,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if entry is None:
        raise WaitlistError("找不到本人可退出的候補")
    expiry = expire_overdue_waitlist_entries(waitlist_ids=[entry.id], now=now, session=session)
    if expiry.expired_ids:
        return WaitlistResult(entry, tuple(expiry.enqueued_notification_ids))
    changed = session.execute(
        update(WaitlistEntry)
        .where(
            WaitlistEntry.id == waitlist_id,
            WaitlistEntry.requester_id == actor_id,
            WaitlistEntry.status == WaitlistStatus.WAITING,
            WaitlistEntry.start_time > now,
        )
        .values(status=WaitlistStatus.WITHDRAWN, status_changed_at=now, updated_at=now)
        .execution_options(synchronize_session="fetch")
    )
    if changed.rowcount != 1:
        raise WaitlistError("候補已結案")
    return WaitlistResult(entry)


def promote_for_room(
    room_id: str, *, try_promote: Callable[[str], str | None], now: datetime, session: Session
) -> ExpiryResult:
    """由正式取消持有房間鎖後呼叫。成立入口保存成功結果，失敗才回傳跳過原因。"""
    expiry = expire_overdue_waitlist_entries(room_ids=[room_id], now=now, session=session)
    waiting_ids = session.scalars(
        select(WaitlistEntry.id)
        .where(
            WaitlistEntry.room_id == room_id,
            WaitlistEntry.status == WaitlistStatus.WAITING,
            WaitlistEntry.start_time > now,
        )
        .order_by(WaitlistEntry.created_at, WaitlistEntry.id)
    ).all()
    for waitlist_id in waiting_ids:
        reason = try_promote(waitlist_id)
        if reason is not None:
            session.execute(
                update(WaitlistEntry)
                .where(WaitlistEntry.id == waitlist_id, WaitlistEntry.status == WaitlistStatus.WAITING)
                .values(last_skip_reason=reason, updated_at=now)
            )
    return expiry
