"""test-plan.md 第 2 節（AUTH）補充測試。預期結果以 SRS v1.1 為準。"""

import re
import subprocess
from pathlib import Path

import pytest
from werkzeug.security import check_password_hash

from app.models import (
    Booking, BookingStatus, LibrarianAccount, LibrarianAuditLog, NotificationRecord, PenaltyPointItem,
    Student, UserSession,
)

DATA = {"room_id": "r1", "date": "2026-12-24", "start": 14, "end": 16}
RULES = {"schedules": [{"day_of_week": 3, "open_hour": 9, "close_hour": 21}]}

LIBRARIAN_WRITES = [
    ("POST", "/api/librarian/rooms", {"name": "新房", "capacity": 4}),
    ("PATCH", "/api/librarian/rooms/r3", {"capacity": 9}),
    ("POST", "/api/librarian/rooms/r3/deactivate", {}),
    ("PUT", "/api/librarian/rooms/r3/schedules", RULES),
    ("POST", "/api/librarian/bookings/ready/check-in", {}),
    ("POST", "/api/librarian/bookings/using/complete-early", {}),
    ("POST", "/api/librarian/bookings/reconcile", {"room_ids": ["r1", "r2"]}),
    ("POST", "/api/librarian/penalties/a/adjust", {"delta": 1, "reason": "測試"}),
    ("POST", "/api/librarian/notifications/retry", {"notification_ids": ["notice"]}),
    ("POST", "/librarian/rooms", {}),
    ("POST", "/librarian/rooms/r3/update", {}),
    ("POST", "/librarian/rooms/r3/deactivate", {}),
    ("POST", "/librarian/rooms/r3/schedules", {}),
    ("POST", "/librarian/bookings/ready/check-in", {}),
    ("POST", "/librarian/bookings/using/complete-early", {}),
    ("POST", "/librarian/penalties/a/adjust", {}),
    ("POST", "/librarian/notifications/retry", {}),
]
STUDENT_WRITES = [
    ("POST", "/student/api/bookings", DATA),
    ("POST", "/student/api/bookings/later/edit", dict(DATA, room_id="r2")),
    ("POST", "/student/api/bookings/later/cancel", {}),
    ("POST", "/student/api/waitlist", dict(DATA, agree_to_waitlist=True)),
    ("POST", "/student/api/bookings/using/devices/activate", {}),
]


@pytest.fixture
def ready(system):
    """10:05：館員與學生的每種寫入操作都有可以成功的對象，拒絕只會來自權限或 CSRF。"""
    system.book("ready", (10, 12), actor="b")
    system.book("using", (9, 12), room="r2", status=BookingStatus.CHECKED_IN)
    system.book("later", (18, 20))
    system.add(NotificationRecord(
        id="notice", recipient_id="a", business_event_key="test", notification_type="TEST", content="待寄送",
    ))
    system.at(10, 5)
    return system


def test_auth02_librarian_enters_management_with_shared_account(system):
    """AUTH-02：進入館員功能，Session 只對應共用帳號，不識別個別館員。"""
    first, second = system.anonymous(), system.anonymous()
    for browser in (first, second):
        response = system.sign_in(browser, "lib")
        assert response.status_code == 302 and response.location.endswith("/librarian/rooms")
        assert browser.get(response.location).status_code == 200
        assert browser.get("/api/auth/me").json["user"] == {
            "role": "LIBRARIAN", "librarian_id": "lib",
            "student_id": None, "student_name": None, "student_email": None,
        }
    sessions = system.rows(UserSession)
    assert len(sessions) == 2 and len({s["token_hash"] for s in sessions}) == 2
    assert all(s["librarian_id"] == "lib" and s["student_db_id"] is None for s in sessions)


def test_auth04_old_cookie_rejected_then_other_account_gets_own_data(system):
    """AUTH-04：登出後原 Cookie 失效，換帳號後取得新帳號的角色與資料。"""
    system.book("mine", (10, 12))
    system.book("theirs", (14, 16), actor="c", room="r2")
    browser = system.login("a")
    cookie = system.app.config["AUTH_COOKIE_NAME"]
    old = browser.client.get_cookie(cookie).value
    assert [r["id"] for r in browser.get("/student/api/records").json["records"]] == ["mine"]
    assert browser.post("/logout").status_code in (200, 302)

    browser.client.set_cookie(cookie, old)
    for path in ("/student/api/records", "/student/records", "/api/auth/me", "/api/student/penalties"):
        response = browser.get(path)
        assert response.status_code == 401 and "R101" not in response.text
    assert browser.get("/student/penalties").location.endswith("/login")

    assert system.sign_in(browser, "c").status_code == 302
    assert browser.get("/api/auth/me").json["user"]["student_id"] == "no-c"
    assert [r["id"] for r in browser.get("/student/api/records").json["records"]] == ["theirs"]
    assert browser.post("/logout").status_code in (200, 302)
    assert system.sign_in(browser, "lib").status_code == 302
    assert browser.get("/api/auth/me").json["user"]["role"] == "LIBRARIAN"
    assert browser.get("/student/api/records").status_code == 403


@pytest.mark.parametrize("method, path, data", LIBRARIAN_WRITES + STUDENT_WRITES)
def test_auth05_anonymous_writes_rejected_without_changes(ready, method, path, data):
    """AUTH-05：未登入直接請求學生及館員寫入操作。"""
    before = ready.snapshot()
    response = ready.anonymous().call(method, path, data)
    if response.status_code == 302:
        assert response.location.endswith("/login")
    else:
        assert response.status_code == 401
    assert ready.snapshot() == before


@pytest.mark.parametrize("method, path, data", LIBRARIAN_WRITES)
def test_auth06_student_cannot_run_librarian_writes(ready, method, path, data):
    """AUTH-06：學生 Session 呼叫館員房間管理、報到、點數調整等操作。"""
    student = ready.login("a")
    before = ready.snapshot()
    response = student.call(method, path, data)
    if response.status_code == 302:  # 頁面版以提示訊息導回公開的房間列表
        assert response.location.endswith("/rooms") and "librarian" not in response.location
        assert "館員" in student.get(response.location).text
    else:
        assert response.status_code == 403
    assert ready.snapshot() == before


def test_auth08_each_success_is_audited_and_failures_are_not(ready):
    """AUTH-08：成功操作保存時間、類型與目標，失敗操作不留紀錄。"""
    now = ready.at(10, 5)
    lib = ready.login("lib")
    created = lib.post("/api/librarian/rooms", {"name": "新房", "capacity": 4})
    room = created.json["room"]["id"]
    base = f"/api/librarian/rooms/{room}"
    retry = ("POST", "/api/librarian/notifications/retry")
    for method, path, data in [
        ("PATCH", base, {"capacity": 5}),
        ("PUT", base + "/schedules", RULES),
        ("POST", base + "/deactivate", {}),
        ("POST", "/api/librarian/bookings/ready/check-in", {}),
        ("POST", "/api/librarian/bookings/ready/complete-early", {}),
        ("POST", "/api/librarian/penalties/a/adjust", {"delta": 1, "reason": "測試"}),
        (*retry, {"notification_ids": ["notice"], "simulate_fail": True}),
        (*retry, {"notification_ids": ["notice"]}),
    ]:
        assert lib.call(method, path, data).status_code == 200
    logs = ready.rows(LibrarianAuditLog)
    assert sorted((g["action_type"].value, g["target_type"], g["target_id"]) for g in logs) == sorted([
        ("ROOM_CREATE", "StudyRoom", room), ("ROOM_UPDATE", "StudyRoom", room),
        ("SCHEDULE_UPDATE", "StudyRoom", room), ("ROOM_DEACTIVATE", "StudyRoom", room),
        ("BOOKING_CHECK_IN", "Booking", "ready"), ("BOOKING_EARLY_COMPLETE", "Booking", "ready"),
        ("PENALTY_ADJUST", "Student", "a"),
        ("NOTIFICATION_SEND", "NotificationRecord", "notice"),
        ("NOTIFICATION_RETRY", "NotificationRecord", "notice"),
    ])
    assert all(g["account_id"] == "lib" and g["created_at"] == now.replace(tzinfo=None) for g in logs)

    for method, path, data, code in [
        ("POST", "/api/librarian/rooms", {"name": "壞房", "capacity": 0}, 400),
        ("PATCH", "/api/librarian/rooms/r2", {"capacity": 0}, 400),
        ("POST", "/api/librarian/rooms/r2/deactivate", {}, 409),
        ("PUT", "/api/librarian/rooms/r2/schedules",
         {"schedules": [{"day_of_week": 3, "open_hour": 20, "close_hour": 21}]}, 409),
        ("POST", "/api/librarian/bookings/ready/check-in", {}, 409),
        ("POST", "/api/librarian/bookings/ready/complete-early", {}, 409),
        ("POST", "/api/librarian/penalties/a/adjust", {"delta": -9, "reason": "超額"}, 400),
        (*retry, {"notification_ids": ["notice"]}, 200),  # 已成功者略過，不算一次寄送
    ]:
        assert lib.call(method, path, data).status_code == code
    assert len(ready.rows(LibrarianAuditLog)) == len(logs)


@pytest.mark.parametrize("token", [None, "tampered"])
def test_auth09_login_and_logout_require_valid_csrf(system, token):
    """AUTH-09：登入、登出缺少或竄改 token。"""
    browser = system.anonymous()
    fields = {"role": "STUDENT", "account": "no-a", "password": system.password}
    if token:
        fields["csrf_token"] = token
    assert browser.client.post("/login", data=fields).status_code == 400
    assert system.rows(UserSession) == []
    assert browser.get("/api/auth/me").status_code == 401

    assert system.sign_in(browser, "a").status_code == 302
    assert browser.post("/logout", token=token).status_code == 400
    assert browser.get("/api/auth/me").json["user"]["student_id"] == "no-a"
    assert system.rows(UserSession)[0]["revoked_at"] is None


@pytest.mark.parametrize("token", [None, "tampered"])
@pytest.mark.parametrize("actor, writes", [("lib", LIBRARIAN_WRITES), ("a", STUDENT_WRITES)])
def test_auth09_state_changes_require_valid_csrf(ready, token, actor, writes):
    """AUTH-09：館員與學生的狀態變更缺少或竄改 token。"""
    browser = ready.login(actor)
    before = ready.snapshot()
    for method, path, data in writes:
        assert browser.call(method, path, data, token=token).status_code == 400, path
    assert ready.snapshot() == before


def test_auth10_seed_stores_only_password_hashes(app, monkeypatch, capsys):
    """AUTH-10：建檔程式寫入的帳號欄位不含明文密碼。"""
    import seed
    from app.extensions import db

    secrets = {"SEED_STUDENT_PASSWORD": "plain-student-pw", "SEED_LIBRARIAN_PASSWORD": "plain-librarian-pw"}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(seed, "load_dotenv", lambda: None)
    monkeypatch.setattr(seed, "create_app", lambda: app)
    seed.main()
    with app.app_context():
        accounts = [
            (db.session.query(Student).filter(Student.student_id.like("B113%")).all(), "plain-student-pw"),
            (db.session.query(LibrarianAccount).all(), "plain-librarian-pw"),
        ]
        for rows, password in accounts:
            assert rows
            for row in rows:
                values = [str(getattr(row, c.name)) for c in row.__table__.columns]
                assert not any(password in value for value in values)
                assert check_password_hash(row.password_hash, password)
    assert not any(value in capsys.readouterr().out for value in secrets.values())


def test_auth10_tracked_files_contain_no_credentials():
    """AUTH-10：掃描目前版控檔案。不含 Git 歷史與 Vercel 設定，兩者須人工檢查。"""
    root = Path(__file__).resolve().parents[3]
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True)
    if listed.returncode:
        pytest.skip("不在 Git 工作目錄中")
    names = [n for n in listed.stdout.decode("utf-8").split("\0") if n]
    assert [n for n in names if re.search(r"(^|/)\.env(\.|$)", n) and not n.endswith(".env.example")] == []

    url = re.compile(r"postgres(?:ql)?(?:\+\w+)?://[^\s:/\"']+:([^\s@\"']+)@")
    secret = re.compile(r"(?:SECRET_KEY|SEED_\w+_PASSWORD)[\"']?\s*[:=]\s*[\"']([^\"'\s]+)[\"']")
    found = []
    for name in names:
        path = root / name
        # 測試檔只有測試用假值，另行排除。其他檔案只允許範例占位文字。
        if "/tests/" in name or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        for value in url.findall(text) + secret.findall(text):
            if not re.search(r"^PASSWORD$|replace|change-me|placeholder|<|\{", value, re.IGNORECASE):
                found.append(name)
    assert found == []


def test_auth06_valid_librarian_requests_do_work(ready):
    """AUTH-05、AUTH-06 對照組：同樣的請求換成館員會成功，證明拒絕來自權限。"""
    lib = ready.login("lib")
    assert lib.post("/api/librarian/bookings/ready/check-in").status_code == 200
    assert lib.post("/api/librarian/penalties/a/adjust", {"delta": 1, "reason": "測試"}).status_code == 200
    assert lib.call("PATCH", "/api/librarian/rooms/r3", {"capacity": 9}).status_code == 200
    assert ready.rows(Booking, id="ready")[0]["status"] == BookingStatus.CHECKED_IN
    assert len(ready.rows(PenaltyPointItem, student_id="a")) == 1
