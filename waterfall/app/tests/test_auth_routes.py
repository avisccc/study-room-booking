from __future__ import annotations

import re

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import LibrarianAccount, Student, StudyRoom, UserSession


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "找不到 CSRF token 欄位"
    return match.group(1)


@pytest.fixture()
def client_ctx():
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": True,
            "SECRET_KEY": "route-test-secret",
            "SESSION_COOKIE_SECURE": False,
        }
    )
    with app.app_context():
        db.create_all()
        db.session.add(
            Student(
                student_id="B11300001",
                email="secret-student@example.edu.tw",
                name="隱私測試生",
                password_hash=generate_password_hash("stu-pass"),
            )
        )
        db.session.add(
            LibrarianAccount(
                username="librarian",
                password_hash=generate_password_hash("lib-pass"),
            )
        )
        db.session.add(StudyRoom(name="R101", capacity=4, equipment_tags=["whiteboard"], is_active=True))
        db.session.commit()
        yield app.test_client()


def test_csrf_missing_returns_400(client_ctx) -> None:
    resp = client_ctx.post("/login", data={"role": "STUDENT", "account": "B11300001", "password": "stu-pass"})
    assert resp.status_code == 400
    assert db.session.query(UserSession).count() == 0


def test_login_logout_revoke_and_role_guard(client_ctx) -> None:
    login_page = client_ctx.get("/login")
    csrf_token = _extract_csrf(login_page.get_data(as_text=True))

    # 錯誤密碼回傳 401 且不建 session
    bad_resp = client_ctx.post(
        "/login",
        data={"csrf_token": csrf_token, "role": "STUDENT", "account": "B11300001", "password": "wrong"},
    )
    assert bad_resp.status_code == 401
    assert "帳號或密碼錯誤" in bad_resp.get_data(as_text=True)
    assert db.session.query(UserSession).count() == 0

    # 學生登入成功
    ok_resp = client_ctx.post(
        "/login",
        data={"csrf_token": csrf_token, "role": "STUDENT", "account": "B11300001", "password": "stu-pass"},
        follow_redirects=False,
    )
    assert ok_resp.status_code == 302
    assert client_ctx.get("/api/auth/me").status_code == 200

    # 學生不可存取館員 API
    assert client_ctx.get("/api/librarian/rooms").status_code == 403

    # 公開查詢不揭露學生個資
    pub_resp = client_ctx.get("/api/rooms")
    assert pub_resp.status_code == 200
    body = pub_resp.get_data(as_text=True)
    assert "secret-student@example.edu.tw" not in body
    assert "隱私測試生" not in body

    # 登出撤銷 session
    rooms_page = client_ctx.get("/rooms")
    logout_csrf = _extract_csrf(rooms_page.get_data(as_text=True))
    out_resp = client_ctx.post("/logout", data={"csrf_token": logout_csrf}, follow_redirects=False)
    assert out_resp.status_code == 302
    assert client_ctx.get("/api/auth/me").status_code == 401

def test_production_requires_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("SECRET_KEY", "")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({"TESTING": False})

    monkeypatch.setenv("SECRET_KEY", "dev-only-change-me")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({"TESTING": False})


def test_student_login_redirect_prefers_student_rooms_when_registered() -> None:
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "redirect-test-secret",
        }
    )

    if "student.rooms" not in app.view_functions:
        @app.get("/student/rooms", endpoint="student.rooms")
        def _dummy_student_rooms() -> str:
            return "student rooms"

    with app.app_context():
        db.create_all()
        db.session.add(
            Student(
                student_id="B11300001",
                email="b1@example.edu.tw",
                name="測試生",
                password_hash=generate_password_hash("stu-pass"),
            )
        )
        db.session.commit()
        client = app.test_client()
        resp = client.post(
            "/login",
            data={"role": "STUDENT", "account": "B11300001", "password": "stu-pass"},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/student/rooms")
