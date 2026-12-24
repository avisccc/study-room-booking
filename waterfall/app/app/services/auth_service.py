from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models import LibrarianAccount, Student, UserRole, UserSession
from app.time_utils import CampusTime

UserRoleLiteral = Literal["STUDENT", "LIBRARIAN"]

_INVALID_CREDENTIALS_MSG = "帳號或密碼錯誤"
_DUMMY_PASSWORD_HASH = generate_password_hash("timing-guard-placeholder")


@dataclass(frozen=True)
class SessionIdentity:
    session_id: str
    role: UserRoleLiteral
    student_db_id: str | None = None
    student_id: str | None = None
    student_name: str | None = None
    student_email: str | None = None
    librarian_id: str | None = None


class AuthError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _as_utc(dt: datetime) -> datetime:
    """SQLite 讀回 DateTime(timezone=True) 可能為 naive UTC，統一正規化後再比較。"""
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _resolve_session(session: Session | None) -> Session:
    return session if session is not None else db.session


def _resolve_now(now: datetime | None) -> datetime:
    return CampusTime.ensure_utc(now) if now is not None else datetime.now(timezone.utc)


def _create_user_session(
    *,
    role: UserRole,
    student_db_id: str | None,
    librarian_id: str | None,
    ttl_hours: int,
    now: datetime,
    sess: Session,
) -> tuple[UserSession, str]:
    raw_token = secrets.token_urlsafe(32)
    record = UserSession(
        token_hash=_hash_token(raw_token),
        role=role,
        student_db_id=student_db_id,
        librarian_id=librarian_id,
        created_at=now,
        expires_at=now + timedelta(hours=ttl_hours),
    )
    sess.add(record)
    sess.flush()
    return record, raw_token


def login_student(
    student_id: str,
    password: str,
    *,
    ttl_hours: int = 12,
    now: datetime | None = None,
    session: Session | None = None,
) -> tuple[SessionIdentity, str]:
    """FR-01, NFR-01: 以已建檔學號與密碼雜湊驗證，建立 DB 端 UserSession 並回傳 (identity, raw_token)。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    normalized_id = (student_id or "").strip()
    raw_password = password or ""

    student = (
        sess.execute(select(Student).where(Student.student_id == normalized_id)).scalar_one_or_none()
        if normalized_id
        else None
    )
    target_hash = student.password_hash if student is not None else _DUMMY_PASSWORD_HASH
    password_ok = check_password_hash(target_hash, raw_password) if raw_password else False

    if student is None or not password_ok:
        raise AuthError(401, "INVALID_CREDENTIALS", _INVALID_CREDENTIALS_MSG)

    record, raw_token = _create_user_session(
        role=UserRole.STUDENT,
        student_db_id=student.id,
        librarian_id=None,
        ttl_hours=ttl_hours,
        now=current_now,
        sess=sess,
    )
    identity = SessionIdentity(
        session_id=record.id,
        role="STUDENT",
        student_db_id=student.id,
        student_id=student.student_id,
        student_name=student.name,
        student_email=student.email,
    )
    return identity, raw_token


def login_librarian(
    username: str,
    password: str,
    *,
    ttl_hours: int = 12,
    now: datetime | None = None,
    session: Session | None = None,
) -> tuple[SessionIdentity, str]:
    """FR-01, NFR-01: 以共用館員帳號與密碼雜湊驗證，建立 DB 端 UserSession。"""
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    normalized_user = (username or "").strip()
    raw_password = password or ""

    librarian = (
        sess.execute(
            select(LibrarianAccount).where(LibrarianAccount.username == normalized_user)
        ).scalar_one_or_none()
        if normalized_user
        else None
    )
    target_hash = librarian.password_hash if librarian is not None else _DUMMY_PASSWORD_HASH
    password_ok = check_password_hash(target_hash, raw_password) if raw_password else False

    if librarian is None or not password_ok:
        raise AuthError(401, "INVALID_CREDENTIALS", _INVALID_CREDENTIALS_MSG)

    record, raw_token = _create_user_session(
        role=UserRole.LIBRARIAN,
        student_db_id=None,
        librarian_id=librarian.id,
        ttl_hours=ttl_hours,
        now=current_now,
        sess=sess,
    )
    identity = SessionIdentity(
        session_id=record.id,
        role="LIBRARIAN",
        librarian_id=librarian.id,
    )
    return identity, raw_token


def logout_current_session(
    raw_token: str | None,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> None:
    """FR-01: 依 Cookie token 撤銷對應 DB UserSession（設定 revoked_at）。"""
    if not raw_token:
        return
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    token_hash = _hash_token(raw_token)
    record = sess.execute(
        select(UserSession).where(UserSession.token_hash == token_hash)
    ).scalar_one_or_none()
    if record is not None and record.revoked_at is None:
        record.revoked_at = current_now
        sess.flush()


def get_current_session(
    raw_token: str | None,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> SessionIdentity | None:
    """驗證 token 對應之 DB UserSession 是否存在、未撤銷且未過期。"""
    if not raw_token:
        return None
    sess = _resolve_session(session)
    current_now = _resolve_now(now)
    token_hash = _hash_token(raw_token)

    record = sess.execute(
        select(UserSession).where(UserSession.token_hash == token_hash)
    ).scalar_one_or_none()
    if record is None or record.revoked_at is not None:
        return None
    if _as_utc(record.expires_at) <= current_now:
        return None

    if record.role == UserRole.STUDENT:
        if not record.student_db_id:
            return None
        student = sess.get(Student, record.student_db_id)
        if student is None:
            return None
        return SessionIdentity(
            session_id=record.id,
            role="STUDENT",
            student_db_id=student.id,
            student_id=student.student_id,
            student_name=student.name,
            student_email=student.email,
        )

    if record.role == UserRole.LIBRARIAN:
        if not record.librarian_id:
            return None
        librarian = sess.get(LibrarianAccount, record.librarian_id)
        if librarian is None:
            return None
        return SessionIdentity(
            session_id=record.id,
            role="LIBRARIAN",
            librarian_id=librarian.id,
        )

    return None


def require_student(
    raw_token: str | None,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> SessionIdentity:
    """FR-02 / NFR-01: 強制要求學生身分，未登入拋 401、角色不符拋 403。"""
    identity = get_current_session(raw_token, now=now, session=session)
    if identity is None:
        raise AuthError(401, "UNAUTHENTICATED", "請先登入。")
    if identity.role != "STUDENT":
        raise AuthError(403, "FORBIDDEN", "此操作僅限學生帳號執行。")
    return identity


def require_librarian(
    raw_token: str | None,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> SessionIdentity:
    """FR-02 / NFR-01: 強制要求館員身分，未登入拋 401、角色不符拋 403。"""
    identity = get_current_session(raw_token, now=now, session=session)
    if identity is None:
        raise AuthError(401, "UNAUTHENTICATED", "請先登入。")
    if identity.role != "LIBRARIAN":
        raise AuthError(403, "FORBIDDEN", "此操作僅限館員帳號執行。")
    return identity


def assert_owner_or_librarian(
    raw_token: str | None,
    owner_student_db_id: str,
    *,
    now: datetime | None = None,
    session: Session | None = None,
) -> SessionIdentity:
    """FR-02 / NFR-01: 驗證目前使用者為資源擁有者本人或館員。"""
    identity = get_current_session(raw_token, now=now, session=session)
    if identity is None:
        raise AuthError(401, "UNAUTHENTICATED", "請先登入。")
    if identity.role == "LIBRARIAN":
        return identity
    if identity.student_db_id != owner_student_db_id:
        raise AuthError(403, "FORBIDDEN", "無權存取他人資料。")
    return identity