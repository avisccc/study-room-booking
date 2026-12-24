"""SDS §5.2 的預約命令。外層先補算，負責交易結束及提交後寄送。

BookingError 是寫入前的業務拒絕，外層可保留已完成的補算或處理來源結案。
資料庫、通知等其他例外須由外層回滾整筆交易。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Sequence, TypeVar
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    Booking,
    BookingInvitation,
    BookingParticipant,
    BookingStatus,
    InvitationStatus,
    Student,
    StudyRoom,
    VirtualDevice,
    WaitlistEntry,
    WaitlistParticipant,
    WaitlistStatus,
)
from app.services import device_service, notification_service, waitlist_service
from app.services.availability_policy import (
    AvailabilityPolicy,
    AvailabilityResult,
    Violation,
    _booking_time,
)
from app.services.time_slot import TimeSlot

_Source = TypeVar("_Source", Booking, WaitlistEntry)


@dataclass(frozen=True)
class BookingResult:
    booking: Booking
    enqueued_notification_ids: tuple[str, ...]


@dataclass(frozen=True)
class DeviceActivation:
    room_id: str
    changed: bool
    devices: tuple[VirtualDevice, ...]


class DeviceActivationError(Exception):
    """設備可能已部分變更，外層必須回滾。"""


class BookingError(Exception):
    def __init__(self, message: str, availability: AvailabilityResult | None = None) -> None:
        super().__init__(message)
        self.availability = availability
        self.enqueued_notification_ids = availability.enqueued_notification_ids if availability else ()

    @property
    def only_room_conflict(self) -> bool:
        return self.availability is not None and self.availability.only_room_conflict


def _lock_resources(
    room_id: str, requester_id: str, session: Session, *,
    original_room_id: str | None = None, include_waitlist: bool = False,
) -> StudyRoom:
    # 所有入口固定先依 ID 鎖房，再鎖預約者。鎖後刷新 Session 中的舊資料。
    room_ids = {room_id}
    if original_room_id is not None:
        room_ids.add(original_room_id)
    rooms = session.scalars(
        select(StudyRoom)
        .where(StudyRoom.id.in_(room_ids))
        .order_by(StudyRoom.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if len(rooms) != len(room_ids):
        raise BookingError("找不到討論室", AvailabilityResult(frozenset({Violation.ROOM_UNAVAILABLE})))
    students = Student.id == requester_id
    if include_waitlist:
        # 跨房同時取消可能涉及相同學生，先按一致順序取得整批預約者鎖。
        waiting = select(WaitlistEntry.requester_id).where(
            WaitlistEntry.room_id == room_id, WaitlistEntry.status == WaitlistStatus.WAITING
        )
        students = or_(students, Student.id.in_(waiting))
    locked = session.scalars(
        select(Student)
        .where(students)
        .order_by(Student.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if not any(student.id == requester_id for student in locked):
        raise BookingError("找不到預約者")
    return next(room for room in rooms if room.id == room_id)


def _lock_source(
    model: type[_Source],
    source_id: str,
    expected: BookingStatus | WaitlistStatus,
    session: Session,
    *,
    actor_id: str | None = None,
    new_room_id: str | None = None,
    include_waitlist: bool = False,
) -> tuple[_Source, StudyRoom]:
    # 初查只取得鎖定範圍。等待期間若原單已跨房或結案，不得沿用舊範圍寫入。
    filters = [model.id == source_id, model.status == expected]
    if actor_id is not None:
        filters.append(model.requester_id == actor_id)
    keys = session.execute(select(model.room_id, model.requester_id).where(*filters)).one_or_none()
    if keys is None:
        raise BookingError("找不到可操作的紀錄")
    room = _lock_resources(
        keys.room_id if new_room_id is None else new_room_id,
        keys.requester_id, session, original_room_id=keys.room_id, include_waitlist=include_waitlist,
    )
    source = session.scalar(
        select(model)
        .where(*filters, model.room_id == keys.room_id, model.requester_id == keys.requester_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if source is None:
        raise BookingError("紀錄已變更，請重新查詢")
    return source, room


def _source_slot(source: Booking | WaitlistEntry, campus_tz: tzinfo, session: Session) -> TimeSlot:
    sqlite = session.get_bind(mapper=type(source)).dialect.name == "sqlite"
    return TimeSlot.create(
        _booking_time(source.start_time, sqlite=sqlite),
        _booking_time(source.end_time, sqlite=sqlite),
        campus_tz=campus_tz,
    )


def _check(
    room: StudyRoom, slot: TimeSlot, requester_id: str, participants: Sequence[str],
    now: datetime, session: Session, *, exclude_booking_id: str | None = None,
) -> tuple[str, ...]:
    result = AvailabilityPolicy.check(
        room.id, slot, requester_id, participants, exclude_booking_id, now=now, session=session
    )
    if not result.available:
        raise BookingError("、".join(sorted(v.value for v in result.violations)), result)
    return result.enqueued_notification_ids


def _new_booking(
    room: StudyRoom, slot: TimeSlot, requester_id: str, now: datetime, reason: str
) -> Booking:
    return Booking(
        room_id=room.id, requester_id=requester_id, start_time=slot.start, end_time=slot.end,
        status=BookingStatus.BOOKED, status_updated_at=now, status_reason=reason,
        created_at=now, updated_at=now,
    )


def _add_participants(booking: Booking, accepted_at: dict[str, datetime]) -> None:
    # 部分回覆時已保存的接受紀錄須保留，避免重建同一筆參與關係。
    existing = {p.student_id for p in booking.participants}
    booking.participants.extend(
        BookingParticipant(student_id=member, accepted_at=timestamp)
        for member, timestamp in accepted_at.items() if member not in existing
    )


def _finish(
    booking: Booking, room: StudyRoom, slot: TimeSlot, participants: Sequence[str],
    kind: notification_service.NotificationType, session: Session,
    *, prior_ids: tuple[str, ...] = (),
) -> BookingResult:
    session.flush()
    event_key = f"booking:{booking.id}:{kind}"
    if kind == "BOOKING_MODIFIED":
        # 同一筆預約可有多次修改，即使兩次共用相同的測試時間。
        event_key += f":{uuid4()}"
    start = slot.start.astimezone(slot.campus_tz)
    end = slot.end.astimezone(slot.campus_tz)
    content = f"{booking.status_reason}：{room.name}，{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}（台北時間）"
    enqueued = []
    for recipient_id in (booking.requester_id, *participants):
        result = notification_service.enqueue_notification(
            notification_service.SendNotificationInput(
                recipient_id=recipient_id, business_event_key=event_key,
                notification_type=kind, content=content,
            ),
            session=session,
        )
        if not result.deduplicated:
            enqueued.append(result.record)
    session.flush()
    return BookingResult(booking, prior_ids + tuple(record.id for record in enqueued))


def create_booking(
    room_id: str, slot: TimeSlot, requester_id: str, *, now: datetime, session: Session
) -> BookingResult:
    """FR-08：單人建立。requester_id 取自已驗證的學生身分。"""
    room = _lock_resources(room_id, requester_id, session)
    ids = _check(room, slot, requester_id, (), now, session)
    booking = _new_booking(room, slot, requester_id, now, "預約成立")
    session.add(booking)
    return _finish(booking, room, slot, (), "BOOKING_CONFIRMED", session, prior_ids=ids)


def can_activate_devices(booking: Booking, actor_id: str, *, now: datetime, sqlite: bool) -> bool:
    """FR-46：紀錄頁與鎖後重驗共用同一個使用區間。"""
    if booking.requester_id != actor_id or booking.status != BookingStatus.CHECKED_IN:
        return False
    start = _booking_time(booking.start_time, sqlite=sqlite)
    end = _booking_time(booking.end_time, sqlite=sqlite)
    return start <= now < end


def activate_devices(
    booking_id: str, actor_id: str, *, now: datetime, session: Session
) -> DeviceActivation:
    """FR-45～47：與館員結束使用鎖定同一筆預約，再切換該房設備。"""
    if not actor_id:
        raise BookingError("缺少預約者身分")
    if now.utcoffset() != timedelta(0):
        raise ValueError("now 須為帶時區的 UTC 時間")
    booking = session.scalar(
        select(Booking).join(Booking.room)
        .where(Booking.id == booking_id, Booking.requester_id == actor_id)
        .with_for_update(of=Booking)
        .execution_options(populate_existing=True)
    )
    if booking is None:
        raise BookingError("找不到可操作的預約。")
    sqlite = session.get_bind(mapper=Booking).dialect.name == "sqlite"
    if not can_activate_devices(booking, actor_id, now=now, sqlite=sqlite):
        if booking.status in (BookingStatus.COMPLETED, BookingStatus.CANCELLED, BookingStatus.NO_SHOW):
            raise BookingError("這筆預約已結案，無法啟用設備。")
        raise BookingError("僅限已報到的預約者在預約時段內啟用設備。")

    try:
        changed = device_service.set_room_device_power(
            booking.room_id, on=True, reason="REQUESTER_ACTIVATION", now=now, session=session
        )
        # Gateway 只回傳有變動的設備，須另查全房才能判斷重送及實際狀態。
        devices = device_service.list_virtual_devices(room_id=booking.room_id, session=session)
    except Exception as exc:
        raise DeviceActivationError("設備服務無法完成啟用") from exc
    if not devices and not changed:
        raise BookingError("此討論室沒有可啟用的虛擬設備。")
    if not devices or any(d.room_id != booking.room_id or not d.is_activated for d in devices):
        raise DeviceActivationError("設備啟用結果不一致")
    return DeviceActivation(booking.room_id, bool(changed), tuple(devices))


def modify_booking(
    booking_id: str, actor_id: str, room_id: str, slot: TimeSlot, *, now: datetime, session: Session
) -> BookingResult:
    """FR-10：只改本人 BOOKED 的房間與時間，保留已接受名單。"""
    if not actor_id:
        raise BookingError("缺少預約者身分")
    booking, room = _lock_source(
        Booking, booking_id, BookingStatus.BOOKED, session, actor_id=actor_id, new_room_id=room_id
    )
    members = session.scalars(
        select(BookingParticipant.student_id).where(BookingParticipant.booking_id == booking_id)
    ).all()
    _check(room, slot, actor_id, members, now, session, exclude_booking_id=booking_id)
    # 鎖後比對實際內容，避免同一份修改表單重送時又產生一組修改通知。
    if booking.room_id == room_id and _source_slot(booking, slot.campus_tz, session) == slot:
        raise BookingError("房間與時段未變更，已保留原預約")
    changed = session.execute(
        update(Booking)
        .where(
            Booking.id == booking_id,
            Booking.requester_id == actor_id,
            Booking.status == BookingStatus.BOOKED,
        )
        .values(
            room_id=room_id, start_time=slot.start, end_time=slot.end,
            status_updated_at=now, updated_at=now, status_reason="預約修改成功",
        )
    )
    if changed.rowcount != 1:
        raise BookingError("預約狀態已變更")
    session.expire(booking, ["room"])
    return _finish(booking, room, slot, members, "BOOKING_MODIFIED", session)


def cancel_booking(
    booking_id: str, actor_id: str, *, campus_tz: tzinfo, now: datetime, session: Session
) -> BookingResult:
    """FR-11、18、30：本人整筆取消 BOOKED，同一交易處理同房候補及所有待寄通知。"""
    if not actor_id:
        raise BookingError("缺少預約者身分")
    if now.utcoffset() != timedelta(0):
        raise ValueError("now 須為帶時區的 UTC 時間")
    booking, room = _lock_source(
        Booking, booking_id, BookingStatus.BOOKED, session, actor_id=actor_id, include_waitlist=True
    )
    slot = _source_slot(booking, campus_tz, session)
    if slot.start < now + timedelta(hours=3):
        raise BookingError("距原開始時間不足 3 小時，無法取消")
    changed = session.execute(
        update(Booking)
        .where(
            Booking.id == booking_id,
            Booking.requester_id == actor_id,
            Booking.status == BookingStatus.BOOKED,
        )
        .values(
            status=BookingStatus.CANCELLED, status_updated_at=now, updated_at=now,
            status_reason="預約者已取消預約",
        )
    )
    if changed.rowcount != 1:
        raise BookingError("預約狀態已變更")

    notification_ids = []

    def try_promote(waitlist_id: str) -> str | None:
        try:
            result = create_from_waitlist(waitlist_id, campus_tz=campus_tz, now=now, session=session)
        except BookingError as exc:
            # 僅業務拒絕可繼續下一筆；寫入或通知失敗由外層回滾。
            notification_ids.extend(exc.enqueued_notification_ids)
            return str(exc)
        notification_ids.extend(result.enqueued_notification_ids)
        return None

    expiry = waitlist_service.promote_for_room(
        room.id, try_promote=try_promote, now=now, session=session
    )
    notification_ids.extend(expiry.enqueued_notification_ids)
    members = [p.student_id for p in booking.participants]
    cancelled = _finish(booking, room, slot, members, "BOOKING_CANCELLED", session)
    notification_ids.extend(cancelled.enqueued_notification_ids)
    return BookingResult(booking, tuple(notification_ids))


def create_from_accepted_invitation(
    booking_id: str, participant_ids: Sequence[str], *,
    campus_tz: tzinfo, now: datetime, session: Session,
) -> BookingResult:
    """FR-23：只轉換全員接受的原申請，邀請回覆與失敗結案由外層負責。"""
    booking, room = _lock_source(Booking, booking_id, BookingStatus.PENDING_CONFIRMATION, session)
    invitations = session.scalars(
        select(BookingInvitation)
        .where(BookingInvitation.booking_id == booking_id)
        .order_by(BookingInvitation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if not invitations or any(i.status != InvitationStatus.ACCEPTED for i in invitations):
        raise BookingError("邀請尚未全員接受")
    accepted = {i.invitee_id: i.responded_at or now for i in invitations}
    if sorted(participant_ids) != sorted(accepted) or any(
        p.student_id not in accepted for p in booking.participants
    ):
        raise BookingError("參與名單與已接受邀請不符")
    slot = _source_slot(booking, campus_tz, session)
    ids = _check(room, slot, booking.requester_id, participant_ids, now, session)
    changed = session.execute(
        update(Booking)
        .where(Booking.id == booking_id, Booking.status == BookingStatus.PENDING_CONFIRMATION)
        .values(
            status=BookingStatus.BOOKED, status_updated_at=now, updated_at=now,
            status_reason="全員接受，預約成立",
        )
    )
    if changed.rowcount != 1:
        raise BookingError("申請已結案")
    _add_participants(booking, accepted)
    return _finish(booking, room, slot, participant_ids, "BOOKING_CONFIRMED", session, prior_ids=ids)


def create_from_waitlist(
    waitlist_id: str, *, campus_tz: tzinfo, now: datetime, session: Session
) -> BookingResult:
    """FR-30：只處理外層選定的一筆候補，取得遞補權後才建立新預約。"""
    entry, room = _lock_source(WaitlistEntry, waitlist_id, WaitlistStatus.WAITING, session)
    members = session.scalars(
        select(WaitlistParticipant.student_id)
        .where(WaitlistParticipant.waitlist_entry_id == waitlist_id)
        .order_by(WaitlistParticipant.id).with_for_update()
    ).all()
    slot = _source_slot(entry, campus_tz, session)
    ids = _check(room, slot, entry.requester_id, members, now, session)
    changed = session.execute(
        update(WaitlistEntry)
        .where(WaitlistEntry.id == waitlist_id, WaitlistEntry.status == WaitlistStatus.WAITING)
        .values(status=WaitlistStatus.PROMOTED, status_changed_at=now, updated_at=now)
    )
    if changed.rowcount != 1:
        raise BookingError("候補已結案")
    booking = _new_booking(room, slot, entry.requester_id, now, "候補遞補成功，預約成立")
    _add_participants(booking, {member: now for member in members})
    session.add(booking)
    return _finish(booking, room, slot, members, "WAITLIST_PROMOTED", session, prior_ids=ids)
