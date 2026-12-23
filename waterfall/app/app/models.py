from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db


def _uuid_str() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ==================== Enums ====================


class UserRole(str, enum.Enum):
    STUDENT = "STUDENT"
    LIBRARIAN = "LIBRARIAN"


class BookingStatus(str, enum.Enum):
    PENDING_CONFIRMATION = "PENDING_CONFIRMATION"  # 待確認
    BOOKED = "BOOKED"                              # 已預約
    CHECKED_IN = "CHECKED_IN"                      # 已報到
    CANCELLED = "CANCELLED"                        # 已取消
    COMPLETED = "COMPLETED"                        # 已完成
    NO_SHOW = "NO_SHOW"                            # 未到場


class InvitationStatus(str, enum.Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    CLOSED = "CLOSED"


class WaitlistStatus(str, enum.Enum):
    WAITING = "WAITING"
    PROMOTED = "PROMOTED"
    WITHDRAWN = "WITHDRAWN"
    EXPIRED = "EXPIRED"


class OffsetType(str, enum.Enum):
    AUTO_DECAY = "AUTO_DECAY"        # 每滿 7 天自動恢復 (FR-40)
    MANUAL_DEDUCT = "MANUAL_DEDUCT"  # 館員手動減點 FIFO (FR-36)


class NotificationStatus(str, enum.Enum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class LibrarianActionType(str, enum.Enum):
    ROOM_CREATE = "ROOM_CREATE"
    ROOM_UPDATE = "ROOM_UPDATE"
    ROOM_DEACTIVATE = "ROOM_DEACTIVATE"
    SCHEDULE_UPDATE = "SCHEDULE_UPDATE"
    BOOKING_CHECK_IN = "BOOKING_CHECK_IN"
    BOOKING_EARLY_COMPLETE = "BOOKING_EARLY_COMPLETE"
    PENALTY_ADJUST = "PENALTY_ADJUST"
    NOTIFICATION_SEND = "NOTIFICATION_SEND"    # FR-49 (v1.1 補齊)
    NOTIFICATION_RETRY = "NOTIFICATION_RETRY"


# ==================== Identity & Session ====================


class Student(db.Model):
    __tablename__ = "students"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    # 已拍板：以學號作為學生登入帳號，同時供業務辨識與邀請使用 (FR-01, FR-21)
    student_id: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    current_points: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_auto_decay_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    bookings: Mapped[list["Booking"]] = relationship(back_populates="requester")
    invitations: Mapped[list["BookingInvitation"]] = relationship(back_populates="invitee")
    waitlist_entries: Mapped[list["WaitlistEntry"]] = relationship(back_populates="requester")
    penalty_points: Mapped[list["PenaltyPointItem"]] = relationship(back_populates="student")
    point_adjustment_logs: Mapped[list["PointAdjustmentLog"]] = relationship(back_populates="student")
    suspensions: Mapped[list["SuspensionRecord"]] = relationship(back_populates="student")
    notifications: Mapped[list["NotificationRecord"]] = relationship(back_populates="recipient")


class LibrarianAccount(db.Model):
    __tablename__ = "librarian_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )


class UserSession(db.Model):
    """Server-side Session：支援 Vercel Serverless 環境下登出後立即撤銷原 Session (FR-01, NFR-01)。"""

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    role: Mapped[UserRole] = mapped_column(Enum(UserRole, native_enum=False), nullable=False)
    student_db_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("students.id", ondelete="CASCADE"), nullable=True
    )
    librarian_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("librarian_accounts.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ==================== Rooms & Schedules ====================


class StudyRoom(db.Model):
    __tablename__ = "study_rooms"
    __table_args__ = (CheckConstraint("capacity > 0", name="ck_study_rooms_capacity_positive"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    equipment_tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    open_schedules: Mapped[list["RoomOpenSchedule"]] = relationship(back_populates="room")
    bookings: Mapped[list["Booking"]] = relationship(back_populates="room")
    waitlist_entries: Mapped[list["WaitlistEntry"]] = relationship(back_populates="room")
    virtual_devices: Mapped[list["VirtualDevice"]] = relationship(back_populates="room")


class RoomOpenSchedule(db.Model):
    __tablename__ = "room_open_schedules"
    __table_args__ = (
        CheckConstraint("open_hour >= 0 AND open_hour <= 23", name="ck_schedule_open_hour"),
        CheckConstraint("close_hour >= 1 AND close_hour <= 24 AND close_hour > open_hour", name="ck_schedule_hours"),
        Index("ix_room_open_schedules_room_dow", "room_id", "day_of_week"),
        Index("ix_room_open_schedules_room_date", "room_id", "specific_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("study_rooms.id", ondelete="RESTRICT"), nullable=False)
    # 0=週一 ... 6=週日（對齊 Python datetime.weekday()）；特定日期覆寫時設為 null
    day_of_week: Mapped[int | None] = mapped_column(Integer, nullable=True)
    specific_date: Mapped[datetime | None] = mapped_column(Date, nullable=True)
    open_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    close_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    room: Mapped["StudyRoom"] = relationship(back_populates="open_schedules")


# ==================== Booking, Invitation & Waitlist ====================


class Booking(db.Model):
    __tablename__ = "bookings"
    __table_args__ = (
        Index("ix_bookings_room_time_status", "room_id", "start_time", "end_time", "status"),
        Index("ix_bookings_requester_status_start", "requester_id", "status", "start_time"),
        Index("ix_bookings_status_start", "status", "start_time"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("study_rooms.id", ondelete="RESTRICT"), nullable=False)
    requester_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[BookingStatus] = mapped_column(
        Enum(BookingStatus, native_enum=False), nullable=False, default=BookingStatus.BOOKED
    )
    agree_to_waitlist: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    room: Mapped["StudyRoom"] = relationship(back_populates="bookings")
    requester: Mapped["Student"] = relationship(back_populates="bookings")
    invitations: Mapped[list["BookingInvitation"]] = relationship(
        back_populates="booking", cascade="all, delete-orphan"
    )
    penalty_points: Mapped[list["PenaltyPointItem"]] = relationship(back_populates="source_booking")


class BookingInvitation(db.Model):
    __tablename__ = "booking_invitations"
    __table_args__ = (
        UniqueConstraint("booking_id", "invitee_id", name="uq_booking_invitation_pair"),
        Index("ix_booking_invitations_invitee_status", "invitee_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    booking_id: Mapped[str] = mapped_column(String(36), ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False)
    invitee_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[InvitationStatus] = mapped_column(
        Enum(InvitationStatus, native_enum=False), nullable=False, default=InvitationStatus.PENDING
    )
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    booking: Mapped["Booking"] = relationship(back_populates="invitations")
    invitee: Mapped["Student"] = relationship(back_populates="invitations")


class WaitlistEntry(db.Model):
    __tablename__ = "waitlist_entries"
    __table_args__ = (
        Index("ix_waitlist_room_status_created", "room_id", "status", "created_at"),
        Index("ix_waitlist_requester_status", "requester_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("study_rooms.id", ondelete="RESTRICT"), nullable=False)
    requester_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    participant_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[WaitlistStatus] = mapped_column(
        Enum(WaitlistStatus, native_enum=False), nullable=False, default=WaitlistStatus.WAITING
    )
    last_skip_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    room: Mapped["StudyRoom"] = relationship(back_populates="waitlist_entries")
    requester: Mapped["Student"] = relationship(back_populates="waitlist_entries")


# ==================== Penalties & Suspensions ====================


class PenaltyPointItem(db.Model):
    __tablename__ = "penalty_point_items"
    __table_args__ = (Index("ix_penalty_student_offset_occurred", "student_id", "is_offset", "occurred_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    student_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    source_booking_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    is_offset: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    offset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    offset_type: Mapped[OffsetType | None] = mapped_column(Enum(OffsetType, native_enum=False), nullable=True)

    student: Mapped["Student"] = relationship(back_populates="penalty_points")
    source_booking: Mapped["Booking | None"] = relationship(back_populates="penalty_points")


class PointAdjustmentLog(db.Model):
    __tablename__ = "point_adjustment_logs"
    __table_args__ = (Index("ix_point_adj_student_created", "student_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    student_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    before_points: Mapped[int] = mapped_column(Integer, nullable=False)
    after_points: Mapped[int] = mapped_column(Integer, nullable=False)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)

    student: Mapped["Student"] = relationship(back_populates="point_adjustment_logs")


class SuspensionRecord(db.Model):
    __tablename__ = "suspension_records"
    __table_args__ = (Index("ix_suspension_student_active_end", "student_id", "is_active", "end_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    student_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    student: Mapped["Student"] = relationship(back_populates="suspensions")


# ==================== Notifications, Devices & Audit ====================


class NotificationRecord(db.Model):
    __tablename__ = "notification_records"
    __table_args__ = (
        UniqueConstraint("business_event_key", "notification_type", "recipient_id", name="uq_notification_dedup"),
        Index("ix_notifications_status_created", "status", "created_at"),
        Index("ix_notifications_recipient_created", "recipient_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    recipient_id: Mapped[str] = mapped_column(String(36), ForeignKey("students.id", ondelete="RESTRICT"), nullable=False)
    business_event_key: Mapped[str] = mapped_column(String(180), nullable=False)
    notification_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[NotificationStatus] = mapped_column(
        Enum(NotificationStatus, native_enum=False), nullable=False, default=NotificationStatus.PENDING
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    recipient: Mapped["Student"] = relationship(back_populates="notifications")


class VirtualDevice(db.Model):
    __tablename__ = "virtual_devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    room_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("study_rooms.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, default="討論室門禁與電源")
    is_activated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_control_action: Mapped[str] = mapped_column(String(64), nullable=False, default="INIT")
    trigger_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now
    )

    room: Mapped["StudyRoom"] = relationship(back_populates="virtual_devices")


class LibrarianAuditLog(db.Model):
    __tablename__ = "librarian_audit_logs"
    __table_args__ = (Index("ix_librarian_audit_action_created", "action_type", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    action_type: Mapped[LibrarianActionType] = mapped_column(
        Enum(LibrarianActionType, native_enum=False), nullable=False
    )
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)