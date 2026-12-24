"""FR-09 先依登入身分合併、分頁，再載入該頁的房間與名單。"""

from sqlalchemy import and_, literal, or_, select, union_all
from sqlalchemy.orm import joinedload, selectinload

from app.models import (
    Booking, BookingInvitation, BookingParticipant, BookingStatus, InvitationStatus, Student, StudyRoom,
    WaitlistEntry, WaitlistParticipant, WaitlistStatus,
)
from app.services.availability_policy import _booking_time
from app.services.booking_service import can_activate_devices

PAGE_SIZE = 10


def _related(student_id):
    return or_(
        Booking.requester_id == student_id,
        Booking.invitations.any(BookingInvitation.invitee_id == student_id),
        Booking.participants.any(BookingParticipant.student_id == student_id),
    )


def page_keys(student_id, page, *, now, session, waitlist_only=False):
    # 同時受邀且已成為參與者仍只有一筆。候補僅限本人提出。
    waiting = select(
        literal("waitlist").label("kind"), WaitlistEntry.id, WaitlistEntry.created_at,
        and_(WaitlistEntry.start_time <= now, WaitlistEntry.status == WaitlistStatus.WAITING).label("due"),
    ).where(WaitlistEntry.requester_id == student_id)
    if waitlist_only:
        records = waiting.subquery()
    else:
        bookings = select(
            literal("booking").label("kind"), Booking.id, Booking.created_at,
            and_(Booking.start_time <= now, Booking.status.in_((
                BookingStatus.PENDING_CONFIRMATION, BookingStatus.BOOKED, BookingStatus.CHECKED_IN,
            ))).label("due"),
        ).where(_related(student_id))
        records = union_all(bookings, waiting).subquery()
    keys = session.execute(
        select(records.c.kind, records.c.id, records.c.due)
        .order_by(records.c.created_at.desc(), records.c.kind, records.c.id)
        .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)
    ).all()
    return keys[:PAGE_SIZE], len(keys) > PAGE_SIZE


def pending_invitation_keys(student_id, *, session):
    return session.execute(
        select(literal("booking").label("kind"), Booking.id)
        .join(Booking.invitations)
        .where(
            BookingInvitation.invitee_id == student_id,
            BookingInvitation.status == InvitationStatus.PENDING,
            Booking.status == BookingStatus.PENDING_CONFIRMATION,
        )
        .order_by(Booking.start_time, Booking.id)
    ).all()


def _summary(entry, student_id, campus, sqlite, now):
    booking = isinstance(entry, Booking)
    owner = entry.requester_id == student_id
    roles = ["預約者" if booking else "候補申請人"] if owner else []
    invitations = entry.invitations if booking else ()
    mine = next((i for i in invitations if i.invitee_id == student_id), None)
    if mine:
        roles.append("受邀者")
    if any(p.student_id == student_id for p in entry.participants):
        roles.append("參與者")

    def local(value):
        return campus.to_taipei(_booking_time(value, sqlite=sqlite)).isoformat(timespec="minutes")

    summary = {
        "kind": "booking" if booking else "waitlist", "id": entry.id,
        "room": entry.room.name, "start": local(entry.start_time), "end": local(entry.end_time),
        "roles": roles, "owner": owner, "requester": entry.requester.name,
        "participants": sorted(p.student.name for p in entry.participants),
        "agree_to_waitlist": entry.agree_to_waitlist if invitations else None,
        "pending_invitation_id": (
            mine.id if mine and mine.status == InvitationStatus.PENDING
            and entry.status == BookingStatus.PENDING_CONFIRMATION else None
        ),
        "invitations": [
            {"name": i.invitee.name, "status": i.status.value} for i in invitations
        ],
        "status": entry.status.value, "reason": entry.status_reason if booking else None,
        "can_activate_devices": booking and can_activate_devices(entry, student_id, now=now, sqlite=sqlite),
    }
    if not booking:
        summary["joined_at"] = local(entry.created_at)
        summary["status_changed_at"] = local(entry.status_changed_at)
        if entry.status == WaitlistStatus.WAITING:
            summary["reason"] = entry.last_skip_reason
    return summary


def load_page(student_id, keys, *, campus, now, session):
    result = {}
    for kind, model, member in (
        ("booking", Booking, BookingParticipant), ("waitlist", WaitlistEntry, WaitlistParticipant),
    ):
        ids = [key.id for key in keys if key.kind == kind]
        if not ids:
            continue
        query = select(model).where(model.id.in_(ids)).options(
            joinedload(model.room).load_only(StudyRoom.name),
            joinedload(model.requester).load_only(Student.name),
            selectinload(model.participants).joinedload(member.student).load_only(Student.name),
        )
        if model is Booking:
            query = query.where(_related(student_id)).options(
                selectinload(Booking.invitations).joinedload(BookingInvitation.invitee).load_only(Student.name)
            )
        else:
            query = query.where(WaitlistEntry.requester_id == student_id)
        sqlite = session.get_bind(mapper=model).dialect.name == "sqlite"
        for entry in session.scalars(query.execution_options(populate_existing=True)):
            result[kind, entry.id] = _summary(entry, student_id, campus, sqlite, now)
    return [result[key.kind, key.id] for key in keys if (key.kind, key.id) in result]
