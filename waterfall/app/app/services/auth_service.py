from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

UserRoleLiteral = Literal["STUDENT", "LIBRARIAN"]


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


def login_student(
    student_id: str,
    password: str,
    *,
    session: Session | None = None,
) -> tuple[SessionIdentity, str]:
    """FR-01: 以已建檔學號與密碼驗證（雜湊比對），建立 DB 端 UserSession 並回傳 (identity, raw_token)。"""
    raise NotImplementedError("TODO(PR2): implement login_student")


def login_librarian(
    username: str,
    password: str,
    *,
    session: Session | None = None,
) -> tuple[SessionIdentity, str]:
    """FR-01: 以共用館員帳號與密碼驗證（雜湊比對），建立 DB 端 UserSession。"""
    raise NotImplementedError("TODO(PR2): implement login_librarian")


def logout_current_session(*, session: Session | None = None) -> None:
    """FR-01: 撤銷 DB 端 UserSession (填入 revoked_at) 並清除 Cookie。"""
    raise NotImplementedError("TODO(PR2): implement logout_current_session")


def get_current_session(*, session: Session | None = None) -> SessionIdentity | None:
    """驗證 Cookie Token 對應之 DB UserSession 是否存在、未撤銷且未過期。"""
    raise NotImplementedError("TODO(PR2): implement get_current_session")


def require_student(*, session: Session | None = None) -> SessionIdentity:
    """FR-02 / NFR-01: 強制要求學生身分，否則拋出 AuthError(401/403)。"""
    raise NotImplementedError("TODO(PR2): implement require_student")


def require_librarian(*, session: Session | None = None) -> SessionIdentity:
    """FR-02 / NFR-01: 強制要求館員身分，否則拋出 AuthError(401/403)。"""
    raise NotImplementedError("TODO(PR2): implement require_librarian")


def assert_owner_or_librarian(
    owner_student_db_id: str,
    *,
    session: Session | None = None,
) -> SessionIdentity:
    """FR-02 / NFR-01: 驗證目前使用者為資源擁有者本人或館員。"""
    raise NotImplementedError("TODO(PR2): implement assert_owner_or_librarian")