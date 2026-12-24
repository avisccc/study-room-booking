from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import (
    LibrarianActionType,
    LibrarianAuditLog,
    OffsetType,
    PenaltyPointItem,
    PointAdjustmentLog,
    Student,
    SuspensionEndReason,
    SuspensionRecord,
)
from app.services.notification_service import SendNotificationInput, enqueue_notification
from app.time_utils import CampusTime

SUSPENSION_THRESHOLD = 3
DECAY_INTERVAL = timedelta(days=7)
SUSPENSION_DURATION = timedelta(days=7)


class PenaltyError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PenaltySyncResult:
    student_db_id: str
    current_points: int
    decayed_count: int
    expired_suspension_count: int
    active_suspension_end_at: datetime | None
    last_auto_decay_at: datetime | None
    next_auto_decay_at: datetime | None
    enqueued_notification_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BookingEligibility:
    eligible: bool
    current_points: int
    active_suspension_end_at: datetime | None
    enqueued_notification_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class NoShowPenaltyResult:
    point_item: PenaltyPointItem
    added: bool
    current_points: int
    suspension_updated: bool
    active_suspension_end_at: datetime | None
    enqueued_notification_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PointAdjustmentResult:
    adjustment_log: PointAdjustmentLog
    current_points: int
    suspension_updated: bool
    active_suspension_end_at: datetime | None
    enqueued_notification_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StudentPenaltyOverview:
    student_db_id: str
    student_id: str
    student_name: str
    current_points: int
    is_suspended: bool
    active_suspension_end_at: datetime | None
    last_auto_decay_at: datetime | None
    next_auto_decay_at: datetime | None
    point_items: list[PenaltyPointItem]
    suspensions: list[SuspensionRecord]
    adjustment_logs: list[PointAdjustmentLog]
    enqueued_notification_ids: list[str] = field(default_factory=list)


def _resolve_session(session: Session | None) -> Session:
    return session if session is not None else db.session


def _resolve_now(now: datetime | None) -> datetime:
    return CampusTime.ensure_utc(now) if now is not None else datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _lock_student(sess: Session, student_db_id: str) -> Student:
    stmt = select(Student).where(Student.id == student_db_id)
    if sess.bind is not None and sess.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    student = sess.execute(stmt).scalar_one_or_none()
    if student is None:
        raise PenaltyError(404, "STUDENT_NOT_FOUND", "找不到指定的學生資料。")
    return student


def _get_active_point_items(sess: Session, student_db_id: str) -> list[PenaltyPointItem]:
    stmt = (
        select(PenaltyPointItem)
        .where(
            PenaltyPointItem.student_id == student_db_id,
            PenaltyPointItem.is_offset.is_(False),
        )
        .order_by(PenaltyPointItem.occurred_at.asc(), PenaltyPointItem.id.asc())
    )
    return list(sess.execute(stmt).scalars().all())


def _get_active_suspensions(sess: Session, student_db_id: str) -> list[SuspensionRecord]:
    stmt = (
        select(SuspensionRecord)
        .where(
            SuspensionRecord.student_id == student_db_id,
            SuspensionRecord.is_active.is_(True),
        )
        .order_by(SuspensionRecord.end_at.desc(), SuspensionRecord.created_at.desc())
    )
    return list(sess.execute(stmt).scalars().all())


def _compute_next_decay_at(
    oldest_item: PenaltyPointItem,
    last_auto_decay_at: datetime | None,
) -> datetime:
    from_item = _as_utc(oldest_item.occurred_at) + DECAY_INTERVAL
    if last_auto_decay_at is None:
        return from_item
    from_prev = _as_utc(last_auto_decay_at) + DECAY_INTERVAL
    return max(from_item, from_prev)


def _fmt_taipei(dt: datetime) -> str:
    return CampusTime.to_taipei(_as_utc(dt)).strftime("%Y-%m-%d %H:%M")


def _expire_natural_suspensions(
    sess: Session, student_db_id: str, current_now: datetime
) -> tuple[int, list[SuspensionRecord], list[str]]:
    active = _get_active_suspensions(sess, student_db_id)
    expired_count = 0
    still_active: list[SuspensionRecord] = []
    enqueued_ids: list[str] = []
    for rec in active:
        end_utc = _as_utc(rec.end_at)
        if current_now >= end_utc:
            rec.is_active = False
            rec.ended_at = end_utc
            rec.end_reason = SuspensionEndReason.NATURAL_EXPIRY
            expired_count += 1
            enq = enqueue_notification(
                SendNotificationInput(
                    recipient_id=student_db_id,
                    business_event_key=f"suspension-expired:{rec.id}",
                    notification_type="SUSPENSION_UPDATED",
                    content=(
                        f"您的停權期間已於 {_fmt_taipei(end_utc)} 自然到期解除，"
                        "目前已恢復預約資格。"
                    ),
                ),
                now=current_now,
                session=sess,
            )
            if not enq.deduplicated:
                enqueued_ids.append(enq.record.id)
        else:
            still_active.append(rec)
    return expired_count, still_active, enqueued_ids


def sync_student_penalties_and_suspension(
    student_db_id: str,
    now: datetime | None = None,
    *,
    session: Session | None = None,
) -> PenaltySyncResult:
    """
    FR-35, FR-38, FR-39, FR-40, FR-48, NFR-13, SDS 5.5:
    被動補算單一學生的自動恢復點數與自然到期停權（不啟動也不重啟停權，自動恢復不提前解禁）。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    student = _lock_student(sess, student_db_id)

    active_items = _get_active_point_items(sess, student.id)
    decayed_count = 0
    enqueued_ids: list[str] = []

    while active_items:
        oldest = active_items[0]
        next_decay_at = _compute_next_decay_at(oldest, student.last_auto_decay_at)
        if current_now < next_decay_at:
            break

        oldest.is_offset = True
        oldest.offset_at = next_decay_at
        oldest.offset_type = OffsetType.AUTO_DECAY
        student.last_auto_decay_at = next_decay_at
        decayed_count += 1
        active_items.pop(0)

        enq = enqueue_notification(
            SendNotificationInput(
                recipient_id=student.id,
                business_event_key=f"penalty-auto-decay:{oldest.id}",
                notification_type="AUTO_DECAY",
                content=(
                    f"您有一筆違規記點已於 {_fmt_taipei(next_decay_at)} 滿 7 天自動恢復，"
                    f"目前剩餘有效點數 {len(active_items)} 點（自動恢復不會提前解除既有停權）。"
                ),
            ),
            now=current_now,
            session=sess,
        )
        if not enq.deduplicated:
            enqueued_ids.append(enq.record.id)

    # 全部抵銷清零後重設恢復基準，讓下一筆新記點重新起算 (SDS D4 / 5.5)
    if not active_items:
        student.last_auto_decay_at = None

    expired_count, still_active, susp_exp_nids = _expire_natural_suspensions(
        sess, student.id, current_now
    )
    enqueued_ids.extend(susp_exp_nids)

    active_end = _as_utc(still_active[0].end_at) if still_active else None
    next_decay_preview = (
        _compute_next_decay_at(active_items[0], student.last_auto_decay_at)
        if active_items
        else None
    )
    sess.flush()

    return PenaltySyncResult(
        student_db_id=student.id,
        current_points=len(active_items),
        decayed_count=decayed_count,
        expired_suspension_count=expired_count,
        active_suspension_end_at=active_end,
        last_auto_decay_at=_as_utc(student.last_auto_decay_at) if student.last_auto_decay_at else None,
        next_auto_decay_at=next_decay_preview,
        enqueued_notification_ids=enqueued_ids,
    )


def check_student_booking_eligibility(
    student_db_id: str,
    now: datetime | None = None,
    *,
    session: Session | None = None,
) -> BookingEligibility:
    """FR-16, FR-35: 先補算本人點數與自然到期停權，再判斷是否可成立／遞補自身預約。"""
    sync_res = sync_student_penalties_and_suspension(student_db_id, now=now, session=session)
    return BookingEligibility(
        eligible=(sync_res.active_suspension_end_at is None),
        current_points=sync_res.current_points,
        active_suspension_end_at=sync_res.active_suspension_end_at,
        enqueued_notification_ids=sync_res.enqueued_notification_ids,
    )


def is_suspended(
    student_db_id: str,
    now: datetime | None = None,
    *,
    session: Session | None = None,
) -> bool:
    """對應 class-diagram-v3 PenaltyService.isSuspended。"""
    return not check_student_booking_eligibility(student_db_id, now=now, session=session).eligible


def _apply_suspension_on_point_added(
    sess: Session,
    *,
    student: Student,
    current_points: int,
    current_now: datetime,
    event_key_suffix: str,
    trigger_label: str,
) -> tuple[bool, datetime | None, list[str]]:
    _, still_active, enqueued_ids = _expire_natural_suspensions(sess, student.id, current_now)
    active_end = _as_utc(still_active[0].end_at) if still_active else None

    if current_points < SUSPENSION_THRESHOLD:
        return False, active_end, enqueued_ids

    candidate_end = current_now + SUSPENSION_DURATION
    if still_active:
        target = still_active[0]
        old_end = _as_utc(target.end_at)
        new_end = max(old_end, candidate_end)
        updated = new_end > old_end
        if updated:
            target.end_at = new_end
            target.reason = f"{target.reason}；{trigger_label}延長停權"
            enq = enqueue_notification(
                SendNotificationInput(
                    recipient_id=student.id,
                    business_event_key=f"suspension-extend:{event_key_suffix}",
                    notification_type="SUSPENSION_UPDATED",
                    content=(
                        f"因{trigger_label}且目前累計有效點數達 {current_points} 點，"
                        f"停權期間已延長至 {_fmt_taipei(new_end)}。"
                    ),
                ),
                now=current_now,
                session=sess,
            )
            if not enq.deduplicated:
                enqueued_ids.append(enq.record.id)
        return updated, new_end, enqueued_ids

    new_susp = SuspensionRecord(
        student_id=student.id,
        start_at=current_now,
        end_at=candidate_end,
        reason=f"{trigger_label}，累計達 {current_points} 點啟動停權 7 天",
        is_active=True,
    )
    sess.add(new_susp)
    sess.flush()
    enq = enqueue_notification(
        SendNotificationInput(
            recipient_id=student.id,
            business_event_key=f"suspension-start:{event_key_suffix}",
            notification_type="SUSPENSION_UPDATED",
            content=(
                f"因{trigger_label}，目前累計有效點數達 {current_points} 點，"
                f"已啟動停權至 {_fmt_taipei(candidate_end)}。"
            ),
        ),
        now=current_now,
        session=sess,
    )
    if not enq.deduplicated:
        enqueued_ids.append(enq.record.id)
    return True, candidate_end, enqueued_ids


def add_no_show_penalty_point(
    student_db_id: str,
    source_booking_id: str,
    occurred_at: datetime | None = None,
    *,
    session: Session | None = None,
) -> NoShowPenaltyResult:
    """
    FR-37, FR-38, FR-39, NFR-13:
    未到場僅對預約者記 +1 點（以 source_booking_id 唯一約束防重複）；
    若累計 >= 3 點則啟動或延長停權（取較晚者）。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(occurred_at)
    cleaned_booking_id = (source_booking_id or "").strip()
    if not cleaned_booking_id:
        raise PenaltyError(400, "MISSING_SOURCE_BOOKING", "未到場記點必須提供 source_booking_id。")

    student = _lock_student(sess, student_db_id)

    # 先檢查是否已對此預約記過點，避免重複執行再補算或重複觸發通知
    existing = sess.execute(
        select(PenaltyPointItem).where(PenaltyPointItem.source_booking_id == cleaned_booking_id)
    ).scalar_one_or_none()
    if existing is not None:
        active_items = _get_active_point_items(sess, student.id)
        active_susps = [
            s for s in _get_active_suspensions(sess, student.id) if _as_utc(s.end_at) > current_now
        ]
        return NoShowPenaltyResult(
            point_item=existing,
            added=False,
            current_points=len(active_items),
            suspension_updated=False,
            active_suspension_end_at=_as_utc(active_susps[0].end_at) if active_susps else None,
            enqueued_notification_ids=[],
        )

    sync_res = sync_student_penalties_and_suspension(student.id, now=current_now, session=sess)
    enqueued_ids = list(sync_res.enqueued_notification_ids)

    item = PenaltyPointItem(
        student_id=student.id,
        source_booking_id=cleaned_booking_id,
        occurred_at=current_now,
        is_offset=False,
    )
    try:
        with sess.begin_nested():
            sess.add(item)
            sess.flush()
    except IntegrityError:
        existing_race = sess.execute(
            select(PenaltyPointItem).where(PenaltyPointItem.source_booking_id == cleaned_booking_id)
        ).scalar_one()
        active_items = _get_active_point_items(sess, student.id)
        active_susps = [
            s for s in _get_active_suspensions(sess, student.id) if _as_utc(s.end_at) > current_now
        ]
        return NoShowPenaltyResult(
            point_item=existing_race,
            added=False,
            current_points=len(active_items),
            suspension_updated=False,
            active_suspension_end_at=_as_utc(active_susps[0].end_at) if active_susps else None,
            enqueued_notification_ids=enqueued_ids,
        )

    current_points = len(_get_active_point_items(sess, student.id))
    enq_point = enqueue_notification(
        SendNotificationInput(
            recipient_id=student.id,
            business_event_key=f"no-show-penalty:{cleaned_booking_id}",
            notification_type="NO_SHOW_PENALTY",
            content=(
                f"您的預約（{cleaned_booking_id}）逾時未報到，已記 1 點違規點數，"
                f"目前累計有效點數 {current_points} 點。"
            ),
        ),
        now=current_now,
        session=sess,
    )
    if not enq_point.deduplicated:
        enqueued_ids.append(enq_point.record.id)

    susp_updated, active_end, susp_nids = _apply_suspension_on_point_added(
        sess,
        student=student,
        current_points=current_points,
        current_now=current_now,
        event_key_suffix=cleaned_booking_id,
        trigger_label="未到場新增記點",
    )
    enqueued_ids.extend(susp_nids)
    sess.flush()

    return NoShowPenaltyResult(
        point_item=item,
        added=True,
        current_points=current_points,
        suspension_updated=susp_updated,
        active_suspension_end_at=active_end,
        enqueued_notification_ids=enqueued_ids,
    )


def adjust_student_points_by_librarian(
    student_db_id: str,
    delta: int,
    reason: str,
    *,
    librarian_account_id: str | None = None,
    now: datetime | None = None,
    session: Session | None = None,
) -> PointAdjustmentResult:
    """
    FR-36, FR-38, FR-39, FR-49, NFR-12:
    館員手動整數加減點（需填寫原因），紀錄前後／差額／時間／原因並寫入稽核紀錄。
    - 加點：建立獨立 PenaltyPointItem，若 >= 3 啟動或延長停權（取較晚者）。
    - 減點：不得超過目前有效點數（0 點再減或超額減點皆回傳 400 並保留原點數）；
      以 FIFO 抵銷，若減至 < 3 立即解除停權。
    """
    if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
        raise PenaltyError(400, "INVALID_DELTA", "調整點數必須為非 0 整數。")
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise PenaltyError(400, "MISSING_REASON", "調整違規點數必須填寫原因。")

    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    student = _lock_student(sess, student_db_id)

    sync_res = sync_student_penalties_and_suspension(student.id, now=current_now, session=sess)
    enqueued_ids = list(sync_res.enqueued_notification_ids)

    active_items = _get_active_point_items(sess, student.id)
    before_points = len(active_items)

    if delta < 0:
        if before_points == 0:
            raise PenaltyError(400, "POINTS_ALREADY_ZERO", "目前有效點數已為 0，無法再扣減。")
        if abs(delta) > before_points:
            raise PenaltyError(
                400,
                "EXCEEDS_CURRENT_POINTS",
                f"扣減點數（{abs(delta)}）不得超過目前有效點數（{before_points}）。",
            )

    susp_updated = False
    active_end: datetime | None = sync_res.active_suspension_end_at

    if delta > 0:
        after_points = before_points + delta
        adj_log = PointAdjustmentLog(
            student_id=student.id,
            before_points=before_points,
            after_points=after_points,
            delta=delta,
            reason=cleaned_reason,
            created_at=current_now,
        )
        sess.add(adj_log)
        sess.flush()

        for _ in range(delta):
            sess.add(
                PenaltyPointItem(
                    student_id=student.id,
                    adjustment_id=adj_log.id,
                    occurred_at=current_now,
                    is_offset=False,
                )
            )
        sess.flush()

        susp_updated, active_end, susp_nids = _apply_suspension_on_point_added(
            sess,
            student=student,
            current_points=after_points,
            current_now=current_now,
            event_key_suffix=f"adj-{adj_log.id}",
            trigger_label=f"館員調整 +{delta} 點",
        )
        enqueued_ids.extend(susp_nids)
    else:
        actual_deduct = abs(delta)
        after_points = before_points - actual_deduct

        adj_log = PointAdjustmentLog(
            student_id=student.id,
            before_points=before_points,
            after_points=after_points,
            delta=delta,
            reason=cleaned_reason,
            created_at=current_now,
        )
        sess.add(adj_log)
        sess.flush()

        # 保留原項目 adjustment_id 來源歷程，只標記抵銷狀態與時間 (FIFO)
        for item in active_items[:actual_deduct]:
            item.is_offset = True
            item.offset_at = current_now
            item.offset_type = OffsetType.MANUAL_DEDUCT

        if after_points == 0:
            student.last_auto_decay_at = None

        if after_points < SUSPENSION_THRESHOLD:
            _, still_active, susp_exp_nids = _expire_natural_suspensions(
                sess, student.id, current_now
            )
            enqueued_ids.extend(susp_exp_nids)
            if still_active:
                for susp in still_active:
                    susp.is_active = False
                    susp.ended_at = current_now
                    susp.end_reason = SuspensionEndReason.MANUAL_POINT_REDUCTION
                susp_updated = True
                active_end = None
                enq_susp = enqueue_notification(
                    SendNotificationInput(
                        recipient_id=student.id,
                        business_event_key=f"suspension-lifted:{adj_log.id}",
                        notification_type="SUSPENSION_UPDATED",
                        content=(
                            f"館員已將您的有效違規點數調整至 {after_points} 點（原因：{cleaned_reason}），"
                            "既有停權已提前解除。"
                        ),
                    ),
                    now=current_now,
                    session=sess,
                )
                if not enq_susp.deduplicated:
                    enqueued_ids.append(enq_susp.record.id)

    enq_adj = enqueue_notification(
        SendNotificationInput(
            recipient_id=student.id,
            business_event_key=f"penalty-adjust:{adj_log.id}",
            notification_type="PENALTY_ADJUSTED",
            content=(
                f"館員已調整您的違規點數：{before_points} → {after_points} 點"
                f"（變動 {adj_log.delta:+d} 點，原因：{cleaned_reason}）。"
            ),
        ),
        now=current_now,
        session=sess,
    )
    if not enq_adj.deduplicated:
        enqueued_ids.append(enq_adj.record.id)

    sess.add(
        LibrarianAuditLog(
            account_id=librarian_account_id,
            action_type=LibrarianActionType.PENALTY_ADJUST,
            target_type="Student",
            target_id=student.id,
            details=json.dumps(
                {
                    "adjustment_id": adj_log.id,
                    "before_points": before_points,
                    "after_points": after_points,
                    "requested_delta": delta,
                    "effective_delta": adj_log.delta,
                    "reason": cleaned_reason,
                    "suspension_updated": susp_updated,
                    "active_suspension_end_at": active_end.isoformat() if active_end else None,
                },
                ensure_ascii=False,
            ),
            created_at=current_now,
        )
    )
    sess.flush()

    return PointAdjustmentResult(
        adjustment_log=adj_log,
        current_points=after_points,
        suspension_updated=susp_updated,
        active_suspension_end_at=active_end,
        enqueued_notification_ids=enqueued_ids,
    )


def get_student_penalty_overview(
    student_db_id: str,
    now: datetime | None = None,
    *,
    session: Session | None = None,
) -> StudentPenaltyOverview:
    """FR-35: 查詢單一學生前先補算該學生點數與自然到期停權，回傳完整檢視資料。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    sync_res = sync_student_penalties_and_suspension(student_db_id, now=current_now, session=sess)
    student = sess.get(Student, student_db_id)
    assert student is not None

    point_items = list(
        sess.execute(
            select(PenaltyPointItem)
            .where(PenaltyPointItem.student_id == student.id)
            .order_by(PenaltyPointItem.occurred_at.desc(), PenaltyPointItem.id.desc())
        )
        .scalars()
        .all()
    )
    suspensions = list(
        sess.execute(
            select(SuspensionRecord)
            .where(SuspensionRecord.student_id == student.id)
            .order_by(SuspensionRecord.created_at.desc())
        )
        .scalars()
        .all()
    )
    adjustment_logs = list(
        sess.execute(
            select(PointAdjustmentLog)
            .where(PointAdjustmentLog.student_id == student.id)
            .order_by(PointAdjustmentLog.created_at.desc())
        )
        .scalars()
        .all()
    )

    return StudentPenaltyOverview(
        student_db_id=student.id,
        student_id=student.student_id,
        student_name=student.name,
        current_points=sync_res.current_points,
        is_suspended=(sync_res.active_suspension_end_at is not None),
        active_suspension_end_at=sync_res.active_suspension_end_at,
        last_auto_decay_at=sync_res.last_auto_decay_at,
        next_auto_decay_at=sync_res.next_auto_decay_at,
        point_items=point_items,
        suspensions=suspensions,
        adjustment_logs=adjustment_logs,
        enqueued_notification_ids=sync_res.enqueued_notification_ids,
    )


def list_all_students_penalty_overviews(
    now: datetime | None = None,
    *,
    session: Session | None = None,
) -> list[StudentPenaltyOverview]:
    """
    FR-48, SDS 5.5:
    唯讀查詢所有學生目前點數與停權快照，不鎖列、不觸發全校補算、不寫入異動或建立通知；
    個別學生的補算請呼叫 get_student_penalty_overview() 或 sync_student_penalties_and_suspension()。
    """
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    students = list(
        sess.execute(select(Student).order_by(Student.student_id.asc())).scalars().all()
    )
    if not students:
        return []

    student_ids = [s.id for s in students]

    items_by_student: dict[str, list[PenaltyPointItem]] = defaultdict(list)
    for item in sess.execute(
        select(PenaltyPointItem)
        .where(PenaltyPointItem.student_id.in_(student_ids))
        .order_by(PenaltyPointItem.occurred_at.desc(), PenaltyPointItem.id.desc())
    ).scalars():
        items_by_student[item.student_id].append(item)

    susps_by_student: dict[str, list[SuspensionRecord]] = defaultdict(list)
    for susp in sess.execute(
        select(SuspensionRecord)
        .where(SuspensionRecord.student_id.in_(student_ids))
        .order_by(SuspensionRecord.created_at.desc())
    ).scalars():
        susps_by_student[susp.student_id].append(susp)

    logs_by_student: dict[str, list[PointAdjustmentLog]] = defaultdict(list)
    for log in sess.execute(
        select(PointAdjustmentLog)
        .where(PointAdjustmentLog.student_id.in_(student_ids))
        .order_by(PointAdjustmentLog.created_at.desc())
    ).scalars():
        logs_by_student[log.student_id].append(log)

    overviews: list[StudentPenaltyOverview] = []
    for student in students:
        point_items = items_by_student[student.id]
        active_items = sorted(
            (item for item in point_items if not item.is_offset),
            key=lambda item: (_as_utc(item.occurred_at), item.id),
        )
        suspensions = susps_by_student[student.id]
        still_active_susps = sorted(
            (s for s in suspensions if s.is_active and _as_utc(s.end_at) > current_now),
            key=lambda s: _as_utc(s.end_at),
            reverse=True,
        )
        active_end = _as_utc(still_active_susps[0].end_at) if still_active_susps else None
        last_decay = _as_utc(student.last_auto_decay_at) if student.last_auto_decay_at else None
        next_decay = (
            _compute_next_decay_at(active_items[0], last_decay) if active_items else None
        )
        overviews.append(
            StudentPenaltyOverview(
                student_db_id=student.id,
                student_id=student.student_id,
                student_name=student.name,
                current_points=len(active_items),
                is_suspended=(active_end is not None),
                active_suspension_end_at=active_end,
                last_auto_decay_at=last_decay,
                next_auto_decay_at=next_decay,
                point_items=point_items,
                suspensions=suspensions,
                adjustment_logs=logs_by_student[student.id],
                enqueued_notification_ids=[],
            )
        )
    return overviews