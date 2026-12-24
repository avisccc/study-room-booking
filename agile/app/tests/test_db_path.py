"""AI 審查建議 #10 的回歸測試。

執行方式（在 repo 根目錄）：
    pip install -r agile/app/requirements.txt pytest
    pytest agile/app/tests -v
"""
import importlib.util
import sys
from pathlib import Path
import pytest

# 測試用的假值，不是真的密碼
TEST_STUDENT_PASSWORD = "test-student-pw"
TEST_ADMIN_PASSWORD = "test-admin-pw"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """建立暫存資料庫路徑，並切換到「另一個」工作目錄，模擬在任意資料夾執行。"""
    db_file = tmp_path / "t.db"
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("STUDENT_PASSWORD", TEST_STUDENT_PASSWORD)
    monkeypatch.setenv("ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.chdir(other_dir)
    return db_file, other_dir


@pytest.fixture
def client(env, monkeypatch):
    import database

    app_path = Path(__file__).resolve().parents[1] / "app.py"

    spec = importlib.util.spec_from_file_location(
        "_hw5_isolated_app", app_path
    )

    app_module = importlib.util.module_from_spec(spec)

    monkeypatch.setitem(
        sys.modules, "_hw5_isolated_app", app_module
    )

    spec.loader.exec_module(app_module)

    database.init_db()

    app_module.app.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False
    )

    return app_module.app.test_client()


def login(client, username, password):
    return client.post("/", data={"username": username, "password": password})


def test_init_db_and_app_share_db_path_regardless_of_cwd(env, client):
    db_file, other_dir = env

    # init_db 建立的資料庫，就是 app 登入時讀取的那一個
    resp = login(client, "student01", TEST_STUDENT_PASSWORD)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/dashboard")

    # 只有 DB_PATH 指定的檔案存在；工作目錄下沒有多出任何資料庫
    assert db_file.exists()
    assert list(other_dir.rglob("*.db")) == []


def test_admin_requires_librarian_role(client):
    login(client, "student01", TEST_STUDENT_PASSWORD)
    assert client.get("/admin").status_code == 403


def test_admin_page_allowed_for_admin(client):
    login(client, "admin01", TEST_ADMIN_PASSWORD)
    assert client.get("/admin").status_code == 200


def test_dashboard_redirects_when_not_logged_in(client):
    resp = client.get("/dashboard")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")

def test_fixture_isolates_production_database(monkeypatch, request):
    import os

    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://invalid.invalid/fake"
    )
    monkeypatch.setenv("VERCEL", "1")

    client = request.getfixturevalue("client")
    db_file, _ = request.getfixturevalue("env")

    assert "DATABASE_URL" not in os.environ
    assert "VERCEL" not in os.environ
    assert db_file.exists()

    resp = login(client, "student01", TEST_STUDENT_PASSWORD)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/dashboard")