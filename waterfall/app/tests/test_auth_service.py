from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import LibrarianAccount, Student, UserSession
from app.services.auth_service import (
    AuthError,
    assert_owner_or_librarian,
    get_current_session,
    login_librarian,
    login_student,
    logout_current_session,
    require_librarian,
    require_student,
)


@pytest.fixture()
def app_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "test-secret",
        }
    )
    with app.app_context():
        db.create_all()
        s1 = Student(
            student_id="B11300001",
            email="b11300001@example.edu.tw",
            name="學生一",
            password_hash=generate_password_hash("student-pw"),
        )
        s2 = Student(
            student_id="B11300002",
            email="b11300002@example.edu.tw",
            name="學生二",
            password_hash=generate_password_hash("student-pw"),
        )
        lib = LibrarianAccount(
            username="librarian",
            password_hash=generate_password_hash("lib-pw"),
        )
        db.session.add_all([s1, s2, lib])
        db.session.commit()
        yield s1, s2, lib


def test_student_login_logout_and_expiry(app_ctx) -> None:
    s1, _, _ = app_ctx
    now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)

    identity, raw_token = login_student("B11300001", "student-pw", ttl_hours=2, now=now, session=db.session)
    db.session.commit()

    assert identity.role == "STUDENT"
    assert identity.student_db_id == s1.id
    stored = db.session.get(UserSession, identity.session_id)
    assert stored is not None
    assert stored.token_hash != raw_token  # DB 不存明文 token

    assert get_current_session(raw_token, now=now + timedelta(hours=1), session=db.session) is not None
    assert get_current_session(raw_token, now=now + timedelta(hours=2), session=db.session) is None

    logout_current_session(raw_token, now=now + timedelta(minutes=10), session=db.session)
    db.session.commit()
    assert get_current_session(raw_token, now=now + timedelta(minutes=15), session=db.session) is None


def test_invalid_credentials_uniform_message_and_no_session(app_ctx) -> None:
    with pytest.raises(AuthError) as exc1:
        login_student("NOTEXIST", "wrong", session=db.session)
    with pytest.raises(AuthError) as exc2:
        login_student("B11300001", "wrong", session=db.session)
    assert exc1.value.status_code == 401
    assert exc2.value.status_code == 401
    assert exc1.value.message == exc2.value.message == "帳號或密碼錯誤"
    assert db.session.query(UserSession).count() == 0


def test_role_and_owner_guards(app_ctx) -> None:
    s1, s2, _ = app_ctx
    _, stu_token = login_student("B11300001", "student-pw", session=db.session)
    _, lib_token = login_librarian("librarian", "lib-pw", session=db.session)
    db.session.commit()

    with pytest.raises(AuthError) as e_unauth:
        require_student(None, session=db.session)
    assert e_unauth.value.status_code == 401

    with pytest.raises(AuthError) as e_stu_on_lib:
        require_librarian(stu_token, session=db.session)
    assert e_stu_on_lib.value.status_code == 403

    with pytest.raises(AuthError) as e_other_owner:
        assert_owner_or_librarian(stu_token, s2.id, session=db.session)
    assert e_other_owner.value.status_code == 403

    assert assert_owner_or_librarian(stu_token, s1.id, session=db.session).student_db_id == s1.id
    assert assert_owner_or_librarian(lib_token, s2.id, session=db.session).role == "LIBRARIAN"