from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from collections.abc import Collection
from typing import Sequence

from sqlalchemy import ColumnElement, and_, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.extensions import db
from app.models import (
    Booking,
    BookingInvitation,
    BookingParticipant,
    BookingStatus,
    LibrarianActionType,
    LibrarianAuditLog,
    Student,
    VirtualDevice,
    WaitlistEntry,
)
from app.services.device_service import DeviceGateway, deactivate_room_devices_on_end_or_no_show
from app.services.invitation_service import expire_overdue_pending_bookings
from app.services.notification_service import SendNotificationInput, enqueue_notification
from app.services.penalty_service import (
    add_no_show_penalty_point,
    sync_student_penalties_and_suspension,
)
from app.services.row_locks import lock_rooms, lock_students
from app.services.waitlist_service import expire_overdue_waitlist_entries, overdue_conditions
from app.time_utils import CampusTime

CHECK_IN_GRACE = timedelta(minutes=10)
START_REMINDER_WINDOW = timedelta(minutes=30)
END_REMINDER_WINDOW = timedelta(minutes=10)
_TAIPEI_TZ = timezone(timedelta(hours=8))


class BookingLifecycleError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ReconcileScope:
    room_ids: tuple[str, ...] | None = None
    student_db_id: str | None = None
    booking_ids: tuple[str, ...] | None = None
    start_from: datetime | None = None
    start_to: datetime | None = None
    waitlist_ids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ReconcileResult:
    expired_pending_ids: list[str]
    marked_no_show_ids: list[str]
    completed_ids: list[str]
    expired_waitlist_ids: list[str]
    enqueued_notification_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LibrarianBookingQueryResult:
    bookings: list[Booking]
    reconcile_result: ReconcileResult


def _resolve_session(session: Session | None) -> Session:
    return session if session is not None else db.session


def _resolve_now(now: datetime | None) -> datetime:
    return CampusTime.ensure_utc(now) if now is not None else datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _fmt_taipei(dt: datetime) -> str:
    return CampusTime.to_taipei(_as_utc(dt)).strftime("%Y-%m-%d %H:%M")


def _taipei_hour_to_utc(target_date: date, hour: int) -> datetime:
    local_midnight = datetime(target_date.year, target_date.month, target_date.day, tzinfo=_TAIPEI_TZ)
    return (local_midnight + timedelta(hours=hour)).astimezone(timezone.utc)


def _has_active_checked_in_booking(
    sess: Session,
    room_id: str,
    *,
    exclude_booking_id: str,
    current_now: datetime,
) -> bool:
    stmt = select(
        select(Booking.id)
        .where(
            Booking.room_id == room_id,
            Booking.id != exclude_booking_id,
            Booking.status == BookingStatus.CHECKED_IN,
            Booking.start_time <= current_now,
            Booking.end_time > current_now,
        )
        .exists()
    )
    return bool(sess.scalar(stmt))


def _build_booking_scope_filters(
    scope: ReconcileScope,
    start_from: datetime | None,
    start_to: datetime | None,
) -> list | None:
    """回傳 SQLAlchemy 篩選條件；無預約範圍條件或交集為空時回傳 None。"""
    if (
        scope.room_ids is None
        and scope.student_db_id is None
        and scope.booking_ids is None
        and start_from is None
    ):
        return None

    filters: list = []
    if scope.room_ids is not None:
        if len(scope.room_ids) == 0:
            return None
        filters.append(Booking.room_id.in_(scope.room_ids))
    if scope.booking_ids is not None:
        if len(scope.booking_ids) == 0:
            return None
        filters.append(Booking.id.in_(scope.booking_ids))
    if scope.student_db_id is not None:
        filters.append(
            or_(
                Booking.requester_id == scope.student_db_id,
                Booking.invitations.any(BookingInvitation.invitee_id == scope.student_db_id),
                Booking.participants.any(BookingParticipant.student_id == scope.student_db_id),
            )
        )
    if start_from is not None:
        filters.append(Booking.start_time >= start_from)
    if start_to is not None:
        filters.append(Booking.start_time < start_to)
    return filters


def _overdue_bookings(current_now: datetime) -> ColumnElement[bool]:
    """逾時未到場或已達結束時間的有效預約。"""
    return or_(
        and_(Booking.status == BookingStatus.BOOKED, Booking.start_time < current_now - CHECK_IN_GRACE),
        and_(Booking.status == BookingStatus.CHECKED_IN, Booking.end_time <= current_now),
    )


def _needing_reminder(current_now: datetime) -> ColumnElement[bool]:
    return or_(
        and_(
            Booking.status == BookingStatus.BOOKED,
            Booking.start_time > current_now,
            Booking.start_time <= current_now + START_REMINDER_WINDOW,
        ),
        and_(
            Booking.status.in_((BookingStatus.BOOKED, BookingStatus.CHECKED_IN)),
            Booking.end_time > current_now,
            Booking.end_time <= current_now + END_REMINDER_WINDOW,
        ),
    )


def _reconciles_waitlists(scope: ReconcileScope) -> bool:
    """支援 waitlist_ids 搭配 booking_ids=() 或混合指定；未指定 waitlist_ids 且指定 booking_ids 時略過。"""
    if scope.room_ids is not None and len(scope.room_ids) == 0:
        return False
    if scope.waitlist_ids is not None:
        return len(scope.waitlist_ids) > 0
    return scope.booking_ids is None and (
        scope.room_ids is not None or scope.student_db_id is not None or scope.start_from is not None
    )


def lock_scopes(
    scopes: Sequence[ReconcileScope],
    *,
    now: datetime,
    session: Session,
    include_reminders: bool = False,
    room_ids: Collection[str] = (),
    student_ids: Collection[str] = (),
    booking_ids: Collection[str] = (),
) -> frozenset[str]:
    """
    補算寫入前，依 row_locks 的固定順序一次鎖定全部範圍，回傳已鎖定的學生 ID。
    同一交易補算後還要執行預約命令時，另以 room_ids、student_ids、booking_ids 傳入命令所需的對象，
    否則命令會在持有學生鎖之後才鎖房間，與其他預約流程的順序相反。
    """
    students, bookings, waitlists, device_rooms = set(student_ids), set(booking_ids), set(), set()
    for scope in scopes:
        start_from = CampusTime.ensure_utc(scope.start_from) if scope.start_from is not None else None
        start_to = CampusTime.ensure_utc(scope.start_to) if scope.start_to is not None else None
        if scope.student_db_id is not None:
            students.add(scope.student_db_id)
        filters = _build_booking_scope_filters(scope, start_from, start_to)
        if filters is not None:
            overdue_pending = and_(
                Booking.status == BookingStatus.PENDING_CONFIRMATION, Booking.start_time <= now
            )
            for key, room_id, requester_id, status in session.execute(
                select(Booking.id, Booking.room_id, Booking.requester_id, Booking.status)
                .where(*filters, or_(overdue_pending, _overdue_bookings(now)))
            ):
                bookings.add(key)
                students.add(requester_id)
                if status != BookingStatus.PENDING_CONFIRMATION:
                    device_rooms.add(room_id)
            if include_reminders:
                students.update(session.scalars(
                    select(Booking.requester_id).where(*filters, _needing_reminder(now))
                ))
        if _reconciles_waitlists(scope):
            conditions = overdue_conditions(
                room_ids=scope.room_ids, student_db_id=scope.student_db_id, waitlist_ids=scope.waitlist_ids,
                start_from=start_from, start_to=start_to, now=now,
            )
            for key, requester_id in session.execute(
                select(WaitlistEntry.id, WaitlistEntry.requester_id).where(*conditions)
            ):
                waitlists.add(key)
                students.add(requester_id)

    if room_ids:
        lock_rooms(session, room_ids)
    if students:
        lock_students(session, Student.id.in_(students))
    for ids, model, column, order in (
        (bookings, Booking, Booking.id, (Booking.id,)),
        (waitlists, WaitlistEntry, WaitlistEntry.id, (WaitlistEntry.id,)),
        (device_rooms, VirtualDevice, VirtualDevice.room_id,
         (VirtualDevice.room_id.asc(), VirtualDevice.name.asc(), VirtualDevice.id.asc())),
    ):
        if ids:
            session.scalars(
                select(model).where(column.in_(ids)).order_by(*order)
                .with_for_update().execution_options(populate_existing=True)
            ).all()
    return frozenset(students)


def _merge_reconcile_results(a: ReconcileResult, b: ReconcileResult) -> ReconcileResult:
    return ReconcileResult(
        expired_pending_ids=list(dict.fromkeys([*a.expired_pending_ids, *b.expired_pending_ids])),
        marked_no_show_ids=list(dict.fromkeys([*a.marked_no_show_ids, *b.marked_no_show_ids])),
        completed_ids=list(dict.fromkeys([*a.completed_ids, *b.completed_ids])),
        expired_waitlist_ids=list(dict.fromkeys([*a.expired_waitlist_ids, *b.expired_waitlist_ids])),
        enqueued_notification_ids=list(
            dict.fromkeys([*a.enqueued_notification_ids, *b.enqueued_notification_ids])
        ),
    )


def _enqueue_reminders_for_booking(
    sess: Session,
    booking: Booking,
    current_now: datetime,
    enqueued_ids: list[str],
) -> None:
    """FR-42: 開始 <=30 分鐘、結束 <=10 分鐘提醒，僅通知預約者且以事件鍵去重。"""
    start_utc = _as_utc(booking.start_time)
    end_utc = _as_utc(booking.end_time)
    room_name = booking.room.name if booking.room is not None else booking.room_id

    if (
        booking.status == BookingStatus.BOOKED
        and current_now < start_utc
        and (start_utc - current_now) <= START_REMINDER_WINDOW
    ):
        enq = enqueue_notification(
            SendNotificationInput(
                recipient_id=booking.requester_id,
                business_event_key=f"booking-start-reminder:{booking.id}",
                notification_type="START_REMINDER",
                content=(
                    f"提醒：您預約的討論室「{room_name}」將於 {_fmt_taipei(start_utc)} 開始，"
                    "請於開始後 10 分鐘內洽館員完成報到。"
                ),
            ),
            now=current_now,
            session=sess,
        )
        if not enq.deduplicated:
            enqueued_ids.append(enq.record.id)

    if (
        booking.status in {BookingStatus.BOOKED, BookingStatus.CHECKED_IN}
        and current_now < end_utc
        and (end_utc - current_now) <= END_REMINDER_WINDOW
    ):
        enq = enqueue_notification(
            SendNotificationInput(
                recipient_id=booking.requester_id,
                business_event_key=f"booking-end-reminder:{booking.id}",
                notification_type="END_REMINDER",
                content=(
                    f"提醒：您預約的討論室「{room_name}」將於 {_fmt_taipei(end_utc)} 結束，"
                    "請留意收拾隨身物品並準時離場。"
                ),
            ),
            now=current_now,
            session=sess,
        )
        if not enq.deduplicated:
            enqueued_ids.append(enq.record.id)


def reconcile_bookings_in_scope(
    scope: ReconcileScope,
    *,
    now: datetime | None = None,
    device_gateway: DeviceGateway | None = None,
    include_reminders: bool = False,
    locked_student_ids: frozenset[str] | None = None,
    session: Session | None = None,
) -> ReconcileResult:
    """
    FR-33, FR-34, FR-37, FR-42, FR-47, FR-48, NFR-13, SDS 5.7 固定順序（條件更新確保冪等）：
    1. 待確認申請逾期（PENDING_CONFIRMATION 且 now >= start_time）-> CANCELLED、結束未回覆邀請、enqueue 通知
    2. 其他到期預約狀態與設備同步（BOOKED 逾 +10 分鐘 -> NO_SHOW 關設備；CHECKED_IN 達 end_time -> COMPLETED 關設備）
    3. 未到場記點與停權評估（透過 penalty_service 並 enqueue 通知）
    4. 範圍內候補失效（now >= start_time 之 WAITING -> EXPIRED；支援指定 waitlist_ids，不波及無關候補）
    5. 點數自動恢復與停權自然到期（不因既有 >=3 點重啟停權，且僅限本範圍相關學生）
    6. 必要提醒（開始 <=30 分鐘、結束 <=10 分鐘，僅預約者且去重；預設關閉，由館員查詢明確啟用）

    呼叫端已用 lock_scopes 鎖定更大範圍時，須傳入其回傳的 locked_student_ids，避免再追加鎖定。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    start_from = CampusTime.ensure_utc(scope.start_from) if scope.start_from is not None else None
    start_to = CampusTime.ensure_utc(scope.start_to) if scope.start_to is not None else None

    if (
        scope.room_ids is None
        and scope.student_db_id is None
        and scope.booking_ids is None
        and scope.waitlist_ids is None
        and start_from is None
    ):
        return ReconcileResult([], [], [], [], [])

    if start_from is not None and start_to is not None and start_from >= start_to:
        return ReconcileResult([], [], [], [], [])

    if locked_student_ids is None:
        locked_student_ids = lock_scopes(
            (scope,), now=current_now, session=sess, include_reminders=include_reminders
        )

    expired_pending_ids: list[str] = []
    marked_no_show_ids: list[str] = []
    completed_ids: list[str] = []
    expired_waitlist_ids: list[str] = []
    enqueued_ids: list[str] = []
    affected_student_ids: set[str] = set()
    if scope.student_db_id is not None:
        affected_student_ids.add(scope.student_db_id)

    booking_filters = _build_booking_scope_filters(scope, start_from, start_to)

    # 1. 待確認申請逾期（復用 invitation_service，共用通知與邀請結案邏輯）
    if booking_filters is not None:
        exp_pending = expire_overdue_pending_bookings(
            room_ids=scope.room_ids,
            student_db_id=scope.student_db_id,
            booking_ids=scope.booking_ids,
            start_from=start_from,
            start_to=start_to,
            now=current_now,
            session=sess,
        )
        expired_pending_ids.extend(exp_pending.expired_ids)
        enqueued_ids.extend(exp_pending.enqueued_notification_ids)
        if exp_pending.expired_ids:
            req_ids = sess.scalars(
                select(Booking.requester_id).where(Booking.id.in_(exp_pending.expired_ids))
            ).all()
            affected_student_ids.update(req_ids)

    # 2. 其他到期預約狀態與設備同步（BOOKED 逾 +10 分鐘 -> NO_SHOW；CHECKED_IN 達 end_time -> COMPLETED）
    no_show_targets: list[tuple[str, str]] = []  # (requester_id, booking_id)
    if booking_filters is not None:
        due_bookings = list(
            sess.scalars(
                select(Booking)
                .where(*booking_filters, _overdue_bookings(current_now))
                .order_by(Booking.id.asc())
            ).all()
        )

        for booking in due_bookings:
            affected_student_ids.add(booking.requester_id)
            start_utc = _as_utc(booking.start_time)
            end_utc = _as_utc(booking.end_time)

            if booking.status == BookingStatus.BOOKED and current_now > (start_utc + CHECK_IN_GRACE):
                upd = sess.execute(
                    update(Booking)
                    .where(Booking.id == booking.id, Booking.status == BookingStatus.BOOKED)
                    .values(
                        status=BookingStatus.NO_SHOW,
                        status_updated_at=current_now,
                        status_reason="逾時未報到（超過開始後 10 分鐘）",
                    )
                    .execution_options(synchronize_session="fetch")
                )
                if upd.rowcount == 1:
                    marked_no_show_ids.append(booking.id)
                    no_show_targets.append((booking.requester_id, booking.id))
                    if not _has_active_checked_in_booking(
                        sess, booking.room_id, exclude_booking_id=booking.id, current_now=current_now
                    ):
                        deactivate_room_devices_on_end_or_no_show(
                            booking.room_id,
                            reason=f"預約 {booking.id} 逾時未報到",
                            gateway=device_gateway,
                            now=current_now,
                            session=sess,
                        )

            elif booking.status == BookingStatus.CHECKED_IN and current_now >= end_utc:
                upd = sess.execute(
                    update(Booking)
                    .where(Booking.id == booking.id, Booking.status == BookingStatus.CHECKED_IN)
                    .values(
                        status=BookingStatus.COMPLETED,
                        status_updated_at=current_now,
                        status_reason="已達結束時間，系統自動完成",
                    )
                    .execution_options(synchronize_session="fetch")
                )
                if upd.rowcount == 1:
                    completed_ids.append(booking.id)
                    if not _has_active_checked_in_booking(
                        sess, booking.room_id, exclude_booking_id=booking.id, current_now=current_now
                    ):
                        deactivate_room_devices_on_end_or_no_show(
                            booking.room_id,
                            reason=f"預約 {booking.id} 已達結束時間",
                            gateway=device_gateway,
                            now=current_now,
                            session=sess,
                        )

    # 3. 未到場記點與停權評估（學生已於 lock_scopes 依序鎖定）
    synced_in_step3: set[str] = set()
    for requester_id, booking_id in sorted(no_show_targets):
        ns_res = add_no_show_penalty_point(
            requester_id,
            booking_id,
            occurred_at=current_now,
            session=sess,
        )
        synced_in_step3.add(requester_id)
        enqueued_ids.extend(ns_res.enqueued_notification_ids)

    # 4. 範圍內候補失效
    if _reconciles_waitlists(scope):
        exp_wl = expire_overdue_waitlist_entries(
            room_ids=scope.room_ids,
            student_db_id=scope.student_db_id,
            waitlist_ids=scope.waitlist_ids,
            start_from=start_from,
            start_to=start_to,
            now=current_now,
            session=sess,
        )
        expired_waitlist_ids.extend(exp_wl.expired_ids)
        enqueued_ids.extend(exp_wl.enqueued_notification_ids)
        if exp_wl.expired_ids:
            wl_req_ids = sess.scalars(
                select(WaitlistEntry.requester_id).where(WaitlistEntry.id.in_(exp_wl.expired_ids))
            ).all()
            affected_student_ids.update(wl_req_ids)

    # 6a. 僅於明確啟用提醒（館員查詢）時查詢待提醒預約並納入步驟 5 補算名單（FR-42, FR-48）
    reminder_candidates: list[Booking] = []
    if include_reminders and booking_filters is not None:
        # 鎖定後才新成立的預約留待下次查詢，不追加學生鎖。
        reminder_candidates = list(
            sess.scalars(
                select(Booking)
                .options(selectinload(Booking.room))
                .where(
                    *booking_filters,
                    _needing_reminder(current_now),
                    Booking.requester_id.in_(locked_student_ids),
                )
                .order_by(Booking.id.asc())
            ).all()
        )
        for booking in reminder_candidates:
            affected_student_ids.add(booking.requester_id)

    # 5. 點數自動恢復與停權自然到期（僅針對本次範圍相關學生）
    for student_id in sorted(affected_student_ids - synced_in_step3):
        sync_res = sync_student_penalties_and_suspension(
            student_id, now=current_now, session=sess
        )
        enqueued_ids.extend(sync_res.enqueued_notification_ids)

    # 6. 必要提醒（開始 <=30 分鐘、結束 <=10 分鐘，僅預約者且去重）
    if include_reminders:
        for booking in reminder_candidates:
            _enqueue_reminders_for_booking(sess, booking, current_now, enqueued_ids)

    sess.flush()
    return ReconcileResult(
        expired_pending_ids=expired_pending_ids,
        marked_no_show_ids=marked_no_show_ids,
        completed_ids=completed_ids,
        expired_waitlist_ids=expired_waitlist_ids,
        enqueued_notification_ids=list(dict.fromkeys(enqueued_ids)),
    )


def _lock_booking(sess: Session, booking_id: str) -> Booking:
    stmt = (
        select(Booking)
        .options(selectinload(Booking.room))
        .where(Booking.id == booking_id)
        .execution_options(populate_existing=True)
    )
    booking = sess.scalar(stmt.with_for_update())
    if booking is None:
        raise BookingLifecycleError(404, "BOOKING_NOT_FOUND", "找不到指定的預約紀錄。")
    return booking


def check_in_booking(
    booking_id: str,
    *,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> Booking:
    """FR-32, FR-49: 館員於 [start_time, start_time + 10min] 內辦理報到並寫入稽核紀錄（含 account_id）。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    booking = _lock_booking(sess, booking_id)

    if booking.status != BookingStatus.BOOKED:
        raise BookingLifecycleError(
            409,
            "INVALID_BOOKING_STATUS",
            f"目前狀態（{booking.status.value}）無法辦理報到，僅限已預約（BOOKED）狀態。",
        )

    start_utc = _as_utc(booking.start_time)
    deadline_utc = start_utc + CHECK_IN_GRACE
    if current_now < start_utc:
        raise BookingLifecycleError(
            409,
            "CHECK_IN_TOO_EARLY",
            f"尚未開放報到，請於 {_fmt_taipei(start_utc)} ～ {_fmt_taipei(deadline_utc)} 期間辦理。",
        )
    if current_now > deadline_utc:
        raise BookingLifecycleError(
            409,
            "CHECK_IN_EXPIRED",
            f"已超過開始後 10 分鐘報到期限（{_fmt_taipei(deadline_utc)}），請執行狀態補算標記未到場。",
        )

    booking.status = BookingStatus.CHECKED_IN
    booking.checked_in_at = current_now
    booking.status_updated_at = current_now
    booking.status_reason = "館員辦理報到"

    sess.add(
        LibrarianAuditLog(
            account_id=librarian_account_id,
            action_type=LibrarianActionType.BOOKING_CHECK_IN,
            target_type="Booking",
            target_id=booking.id,
            details=json.dumps(
                {
                    "booking_id": booking.id,
                    "room_id": booking.room_id,
                    "requester_id": booking.requester_id,
                    "checked_in_at": current_now.isoformat(),
                    "start_time": start_utc.isoformat(),
                },
                ensure_ascii=False,
            ),
            created_at=current_now,
        )
    )
    sess.flush()
    return booking


def complete_booking_early(
    booking_id: str,
    *,
    librarian_account_id: str | None = None,
    device_gateway: DeviceGateway | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> Booking:
    """FR-34, FR-47, FR-49: 館員提前結束已報到預約、關閉設備並寫入稽核紀錄（含 account_id）。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    booking = _lock_booking(sess, booking_id)

    if booking.status != BookingStatus.CHECKED_IN:
        raise BookingLifecycleError(
            409,
            "INVALID_BOOKING_STATUS",
            f"目前狀態（{booking.status.value}）無法提前結束，僅限已報到（CHECKED_IN）狀態。",
        )

    end_utc = _as_utc(booking.end_time)
    if current_now >= end_utc:
        raise BookingLifecycleError(
            409,
            "ALREADY_REACHED_END_TIME",
            "已達原定結束時間，請由狀態補算標記正常完成。",
        )

    booking.status = BookingStatus.COMPLETED
    booking.status_updated_at = current_now
    booking.status_reason = "館員提前結束"

    closed_devices: list[str] = []
    if not _has_active_checked_in_booking(
        sess, booking.room_id, exclude_booking_id=booking.id, current_now=current_now
    ):
        changed = deactivate_room_devices_on_end_or_no_show(
            booking.room_id,
            reason=f"預約 {booking.id} 提前結束",
            gateway=device_gateway,
            now=current_now,
            session=sess,
        )
        closed_devices = [d.id for d in changed]

    sess.add(
        LibrarianAuditLog(
            account_id=librarian_account_id,
            action_type=LibrarianActionType.BOOKING_EARLY_COMPLETE,
            target_type="Booking",
            target_id=booking.id,
            details=json.dumps(
                {
                    "booking_id": booking.id,
                    "room_id": booking.room_id,
                    "requester_id": booking.requester_id,
                    "completed_at": current_now.isoformat(),
                    "original_end_time": end_utc.isoformat(),
                    "closed_device_ids": closed_devices,
                },
                ensure_ascii=False,
            ),
            created_at=current_now,
        )
    )
    sess.flush()
    return booking


def _resolve_query_window(
    target_date: date | None,
    start_hour: int | None,
    end_hour: int | None,
) -> tuple[datetime | None, datetime | None]:
    if target_date is None:
        if start_hour is not None or end_hour is not None:
            raise BookingLifecycleError(400, "MISSING_DATE", "指定時段篩選時必須提供查詢日期。")
        return None, None
    h_start = 0 if start_hour is None else start_hour
    h_end = 24 if end_hour is None else end_hour
    if not (0 <= h_start <= 23 and 1 <= h_end <= 24 and h_start < h_end):
        raise BookingLifecycleError(
            400,
            "INVALID_HOUR_RANGE",
            "時段篩選須符合 0 ≤ 開始小時 < 結束小時 ≤ 24。",
        )
    return _taipei_hour_to_utc(target_date, h_start), _taipei_hour_to_utc(target_date, h_end)


def query_bookings_for_librarian_with_notifications(
    *,
    target_date: date | None = None,
    room_id: str | None = None,
    start_hour: int | None = None,
    end_hour: int | None = None,
    now: datetime | None = None,
    device_gateway: DeviceGateway | None = None,
    session: Session | None = None,
) -> LibrarianBookingQueryResult:
    """
    FR-07, FR-42, FR-48:
    館員查詢預約並觸發範圍內到期更新與提醒（僅通知預約者且去重），同時回傳待派送通知 ID。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    window_start, window_end = _resolve_query_window(target_date, start_hour, end_hour)
    cleaned_room_id = (room_id or "").strip() or None
    room_filter = (cleaned_room_id,) if cleaned_room_id is not None else None

    display_filters: list = []
    if cleaned_room_id is not None:
        display_filters.append(Booking.room_id == cleaned_room_id)
    if window_start is not None and window_end is not None:
        display_filters.append(Booking.start_time < window_end)
        display_filters.append(Booking.end_time > window_start)

    reconcile_res = ReconcileResult([], [], [], [], [])

    if window_start is not None and window_end is not None:
        # 1) 依查詢區間與房間補算該範圍內的預約、候補與提醒
        scopes = [ReconcileScope(room_ids=room_filter, start_from=window_start, start_to=window_end)]

        # 2) 若有跨午夜（start_time < window_start 但結束時間落入本區間）的預約，也一併補算與提醒
        cross_ids = list(
            sess.scalars(
                select(Booking.id).where(
                    *display_filters,
                    Booking.start_time < window_start,
                )
            ).all()
        )
        if cross_ids:
            scopes.append(ReconcileScope(room_ids=room_filter, booking_ids=tuple(cross_ids)))

        # 兩段範圍屬同一交易，須先一起鎖定才能維持固定順序。
        locked = lock_scopes(scopes, now=current_now, session=sess, include_reminders=True)
        for scope in scopes:
            reconcile_res = _merge_reconcile_results(reconcile_res, reconcile_bookings_in_scope(
                scope,
                now=current_now,
                device_gateway=device_gateway,
                include_reminders=True,
                locked_student_ids=locked,
                session=sess,
            ))
    elif cleaned_room_id is not None:
        reconcile_res = reconcile_bookings_in_scope(
            ReconcileScope(room_ids=(cleaned_room_id,)),
            now=current_now,
            device_gateway=device_gateway,
            include_reminders=True,
            session=sess,
        )
    else:
        # 未指定日期與房間時，僅補算當下尚未結案的顯示範圍，避免無界掃描候補表 (FR-48)
        candidate_ids = list(
            sess.scalars(
                select(Booking.id).where(
                    Booking.status.in_(
                        (
                            BookingStatus.PENDING_CONFIRMATION,
                            BookingStatus.BOOKED,
                            BookingStatus.CHECKED_IN,
                        )
                    )
                )
            ).all()
        )
        if candidate_ids:
            reconcile_res = reconcile_bookings_in_scope(
                ReconcileScope(booking_ids=tuple(candidate_ids)),
                now=current_now,
                device_gateway=device_gateway,
                include_reminders=True,
                session=sess,
            )

    bookings = list(
        sess.scalars(
            select(Booking)
            .options(
                selectinload(Booking.room),
                selectinload(Booking.requester),
                selectinload(Booking.participants).selectinload(BookingParticipant.student),
            )
            .where(*display_filters)
            .order_by(Booking.start_time.asc(), Booking.id.asc())
        ).all()
    )
    return LibrarianBookingQueryResult(bookings=bookings, reconcile_result=reconcile_res)


def query_bookings_for_librarian(
    *,
    target_date: date | None = None,
    room_id: str | None = None,
    start_hour: int | None = None,
    end_hour: int | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> Sequence[Booking]:
    """對應骨架簽章，回傳查詢後的 Booking 序列。"""
    return query_bookings_for_librarian_with_notifications(
        target_date=target_date,
        room_id=room_id,
        start_hour=start_hour,
        end_hour=end_hour,
        now=now,
        session=session,
    ).bookings