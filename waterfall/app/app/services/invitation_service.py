"""SDS §5.3：待確認申請、本人回覆及結案。外層先補算，提交後才寄送。

逾期、拒絕及全員接受後無法成立都回傳應保存的業務結果。寫入或通知
發生例外時，外層必須回滾整筆交易。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Sequence

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    Booking, BookingInvitation, BookingParticipant, BookingStatus, InvitationStatus,
    Student, WaitlistEntry,
)
from app.services import booking_service, notification_service, waitlist_service
from app.services.availability_policy import AvailabilityPolicy, _booking_time
from app.services.booking_service import BookingError
from app.services.expiry_result import ExpiryResult
from app.services.time_slot import TimeSlot


@dataclass(frozen=True)
class InvitationResult:
    booking: Booking
    enqueued_notification_ids: tuple[str, ...] = ()
    waitlist_entry: WaitlistEntry | None = None
    expired: bool = False


class _AlreadyExpired(BookingError):
    """其他交易已取得結案權，本次不再通知。"""


def _require_utc(value: datetime) -> None:
    if value.utcoffset() != timedelta(0):
        raise ValueError("時間須為帶時區的 UTC 時間")


def _resolve_invitees(keys: Sequence[str], requester_id: str, session: Session) -> list[str]:
    if not keys or isinstance(keys, str) or any(not isinstance(key, str) for key in keys):
        raise BookingError("請提供受邀學生名單")
    identifiers = [key.strip() for key in keys]
    rows = session.execute(
        select(Student.id, Student.student_id, Student.email)
        .where(or_(Student.student_id.in_(identifiers), Student.email.in_(identifiers)))
    )
    lookup = {}
    for student in rows:
        for key in (student.student_id, student.email):
            lookup.setdefault(key, set()).add(student.id)
    resolved = []
    for key in identifiers:
        matches = lookup.get(key, set())
        if not key or len(matches) != 1:
            raise BookingError("無法以學號或 Email 識別受邀學生")
        resolved.append(next(iter(matches)))
    if requester_id in resolved or len(resolved) != len(set(resolved)):
        raise BookingError("不得邀請本人或重複邀請同一學生")
    return resolved


def _notify(
    booking: Booking, recipients: Sequence[str], event: str,
    kind: notification_service.NotificationType, content: str, session: Session,
) -> tuple[str, ...]:
    records = []
    for recipient in recipients:
        result = notification_service.enqueue_notification(
            notification_service.SendNotificationInput(
                recipient_id=recipient, business_event_key=f"invitation:{booking.id}:{event}",
                notification_type=kind, content=content,
            ),
            session=session,
        )
        if not result.deduplicated:
            records.append(result.record)
    session.flush()
    return tuple(record.id for record in records)


def create_pending_booking(
    room_id: str, slot: TimeSlot, requester_id: str, invitees: Sequence[str], *,
    agree_to_waitlist: bool = False, now: datetime, session: Session,
) -> InvitationResult:
    """FR-21、22：只發邀請。即使當下有房間衝突，也須等全員接受才決定結果。"""
    _require_utc(now)
    if not isinstance(agree_to_waitlist, bool):
        raise BookingError("候補意向須為布林值")
    members = _resolve_invitees(invitees, requester_id, session)
    room = booking_service._lock_resources(room_id, requester_id, session)
    check = AvailabilityPolicy.check(room_id, slot, requester_id, members, now=now, session=session)
    if not check.available and not check.only_room_conflict:
        raise BookingError("、".join(sorted(v.value for v in check.violations)), check)
    booking = Booking(
        room_id=room_id, requester_id=requester_id, start_time=slot.start, end_time=slot.end,
        status=BookingStatus.PENDING_CONFIRMATION, agree_to_waitlist=agree_to_waitlist,
        status_updated_at=now, status_reason="等待受邀者回覆", created_at=now, updated_at=now,
        invitations=[
            BookingInvitation(
                invitee_id=member, status=InvitationStatus.PENDING, created_at=now, updated_at=now
            )
            for member in members
        ],
    )
    session.add(booking)
    session.flush()
    start = slot.start.astimezone(slot.campus_tz)
    end = slot.end.astimezone(slot.campus_tz)
    content = (
        f"{booking.requester.name} 邀請你使用 {room.name}，"
        f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}（台北時間）。"
        "申請待確認，請於開始前在系統回覆。"
    )
    ids = _notify(booking, members, "sent", "INVITATION_SENT", content, session)
    return InvitationResult(booking, check.enqueued_notification_ids + ids)


def _locked_invitations(booking_id: str, session: Session) -> Sequence[BookingInvitation]:
    return session.scalars(
        select(BookingInvitation)
        .where(BookingInvitation.booking_id == booking_id)
        .order_by(BookingInvitation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()


def _cancel(
    booking: Booking, invitations: Sequence[BookingInvitation], reason: str, event: str,
    now: datetime, session: Session, *, joined: waitlist_service.WaitlistResult | None = None,
    prior_ids: tuple[str, ...] = (),
) -> InvitationResult:
    """只結束未回覆邀請。轉候補已由 A03 通知，不再發取消通知。"""
    changed = session.execute(
        update(Booking)
        .where(Booking.id == booking.id, Booking.status == BookingStatus.PENDING_CONFIRMATION)
        .values(status=BookingStatus.CANCELLED, status_reason=reason, status_updated_at=now, updated_at=now)
    )
    if changed.rowcount != 1:
        if event == "expired":
            raise _AlreadyExpired("申請已結案")
        # 回覆或候補可能已寫入，必須讓外層回滾。
        raise RuntimeError("待確認申請狀態已變更，無法結案")
    pending = [i.id for i in invitations if i.status == InvitationStatus.PENDING]
    if pending:
        closed = session.execute(
            update(BookingInvitation)
            .where(
                BookingInvitation.booking_id == booking.id,
                BookingInvitation.id.in_(pending),
                BookingInvitation.status == InvitationStatus.PENDING,
            )
            .values(status=InvitationStatus.CLOSED, updated_at=now)
        )
        if closed.rowcount != len(pending):
            raise RuntimeError("部分邀請狀態已變更，無法結案")
    if joined is not None:
        return InvitationResult(booking, prior_ids + joined.enqueued_notification_ids, joined.entry)
    # C 尚無 INVITATION_EXPIRED，依取消事件通知，另以 event 區分結案原因。
    kind: notification_service.NotificationType = (
        "INVITATION_REJECTED" if event == "rejected" else "BOOKING_CANCELLED"
    )
    recipients = [booking.requester_id, *(i.invitee_id for i in invitations)]
    ids = _notify(booking, recipients, event, kind, f"{booking.room.name}：{reason}，不可再回覆。", session)
    return InvitationResult(booking, prior_ids + ids, expired=event == "expired")


def _expire(
    booking: Booking, invitations: Sequence[BookingInvitation], now: datetime, session: Session
) -> InvitationResult:
    return _cancel(booking, invitations, "已到開始時間，邀請逾期，申請已取消", "expired", now, session)


def expire_overdue_pending_bookings(
    *,
    room_ids: Sequence[str] | None = None,
    student_db_id: str | None = None,
    booking_ids: Sequence[str] | None = None,
    start_from: datetime | None = None,
    start_to: datetime | None = None,
    now: datetime,
    session: Session,
) -> ExpiryResult:
    """供 C 補算，取篩選交集及 [start_from, start_to)，不做全站掃描。"""
    _require_utc(now)
    for bound in (start_from, start_to):
        if bound is not None:
            _require_utc(bound)
    if room_ids is None and student_db_id is None and booking_ids is None and start_from is None:
        return ExpiryResult([], [])
    filters = [Booking.status == BookingStatus.PENDING_CONFIRMATION, Booking.start_time <= now]
    if room_ids is not None:
        filters.append(Booking.room_id.in_(room_ids))
    if booking_ids is not None:
        filters.append(Booking.id.in_(booking_ids))
    if student_db_id is not None:
        filters.append(or_(
            Booking.requester_id == student_db_id,
            Booking.invitations.any(BookingInvitation.invitee_id == student_db_id),
            Booking.participants.any(BookingParticipant.student_id == student_db_id),
        ))
    if start_from is not None:
        filters.append(Booking.start_time >= start_from)
    if start_to is not None:
        filters.append(Booking.start_time < start_to)
    bookings = session.scalars(
        select(Booking).where(*filters).order_by(Booking.id)
        .with_for_update().execution_options(populate_existing=True)
    ).all()
    expired, notifications = [], []
    for booking in bookings:
        invitations = _locked_invitations(booking.id, session)
        if invitations and all(i.status == InvitationStatus.ACCEPTED for i in invitations):
            continue
        try:
            result = _expire(booking, invitations, now, session)
        except _AlreadyExpired:
            continue
        expired.append(booking.id)
        notifications.extend(result.enqueued_notification_ids)
    return ExpiryResult(expired, notifications)


def _finalize(
    booking: Booking, invitations: Sequence[BookingInvitation],
    campus_tz: tzinfo, now: datetime, session: Session,
) -> InvitationResult:
    # A02 的成立入口會鎖後重驗並建立唯一一組成功通知。
    try:
        result = booking_service.create_from_accepted_invitation(
            booking.id, [i.invitee_id for i in invitations],
            campus_tz=campus_tz, now=now, session=session,
        )
    except BookingError as exc:
        if exc.availability is None:
            raise RuntimeError("全員接受後申請狀態不一致") from exc
        # 轉候補會再次檢查資格，第一次補算的通知不會再入列。
        prior_ids = exc.enqueued_notification_ids
        reason = f"預約未成立，申請已取消：{exc}"
        if exc.only_room_conflict and booking.agree_to_waitlist:
            try:
                joined = waitlist_service.join_waitlist(
                    booking.room_id, booking_service._source_slot(booking, campus_tz, session),
                    booking.requester_id, agree_to_waitlist=booking.agree_to_waitlist,
                    application_id=booking.id, now=now, session=session,
                )
            except waitlist_service.WaitlistError as error:
                prior_ids += error.enqueued_notification_ids
                reason = f"無法轉入候補，申請已取消：{error}"
            else:
                return _cancel(
                    booking, invitations, "房間時段衝突，原申請已取消並轉入候補",
                    "waitlisted", now, session, joined=joined, prior_ids=prior_ids,
                )
        return _cancel(booking, invitations, reason, "failed", now, session, prior_ids=prior_ids)
    return InvitationResult(result.booking, result.enqueued_notification_ids)


def _respond(
    invitation_id: str, actor_id: str, status: InvitationStatus, reason: str | None,
    campus_tz: tzinfo, now: datetime, session: Session,
) -> InvitationResult:
    _require_utc(now)
    booking_id = session.scalar(select(BookingInvitation.booking_id).where(
        BookingInvitation.id == invitation_id,
        BookingInvitation.invitee_id == actor_id,
        BookingInvitation.status == InvitationStatus.PENDING,
    ))
    if booking_id is None:
        raise BookingError("找不到本人可回覆的邀請")
    booking, _ = booking_service._lock_source(
        Booking, booking_id, BookingStatus.PENDING_CONFIRMATION, session
    )
    invitations = _locked_invitations(booking.id, session)
    if not any(
        i.id == invitation_id and i.invitee_id == actor_id and i.status == InvitationStatus.PENDING
        for i in invitations
    ):
        raise BookingError("邀請已回覆或結案")
    if booking_service._source_slot(booking, campus_tz, session).start <= now:
        return _expire(booking, invitations, now, session)
    changed = session.execute(
        update(BookingInvitation)
        .where(
            BookingInvitation.id == invitation_id,
            BookingInvitation.booking_id == booking.id,
            BookingInvitation.invitee_id == actor_id,
            BookingInvitation.status == InvitationStatus.PENDING,
        )
        .values(status=status, responded_at=now, reason=reason, updated_at=now)
    )
    if changed.rowcount != 1:
        raise BookingError("邀請已回覆或結案")
    if status == InvitationStatus.REJECTED:
        return _cancel(booking, invitations, "受邀者拒絕邀請，申請已取消", "rejected", now, session)
    if all(i.status == InvitationStatus.ACCEPTED for i in invitations):
        return _finalize(booking, invitations, campus_tz, now, session)
    return InvitationResult(booking)


def accept_invitation(
    invitation_id: str, actor_id: str, *, campus_tz: tzinfo, now: datetime, session: Session
) -> InvitationResult:
    return _respond(invitation_id, actor_id, InvitationStatus.ACCEPTED, None, campus_tz, now, session)


def reject_invitation(
    invitation_id: str, actor_id: str, reason: str, *, campus_tz: tzinfo, now: datetime, session: Session
) -> InvitationResult:
    return _respond(invitation_id, actor_id, InvitationStatus.REJECTED, reason, campus_tz, now, session)


def cancel_pending_booking(
    booking_id: str, actor_id: str, *, now: datetime, session: Session
) -> InvitationResult:
    """FR-11、18：待確認僅限預約者於開始前取消，不觸發遞補。"""
    _require_utc(now)
    if not actor_id:
        raise BookingError("缺少預約者身分")
    booking, _ = booking_service._lock_source(
        Booking, booking_id, BookingStatus.PENDING_CONFIRMATION, session, actor_id=actor_id
    )
    invitations = _locked_invitations(booking.id, session)
    sqlite = session.get_bind(mapper=Booking).dialect.name == "sqlite"
    if _booking_time(booking.start_time, sqlite=sqlite) <= now:
        return _expire(booking, invitations, now, session)
    return _cancel(booking, invitations, "預約者已取消待確認申請", "cancelled", now, session)
