"""test-plan.md 第 2 節（AUTH）補充測試。預期結果以 SRS v1.1 為準。"""

import json
import re
import subprocess
from pathlib import Path

import pytest
from werkzeug.security import check_password_hash

from app.models import (
    Booking, BookingInvitation, BookingParticipant, BookingStatus, LibrarianAccount, LibrarianAuditLog,
    NotificationRecord, PenaltyPointItem, Student, StudyRoom, UserSession, WaitlistEntry,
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
    ("POST", "/student/api/invitations/invite/accept", {}),
    ("POST", "/student/api/invitations/invite/reject", {"reason": "有課"}),
    ("POST", "/student/api/waitlist/queue/withdraw", {}),
]
STUDENT_FORMS = [(method, path.replace("/api/", "/"), data) for method, path, data in STUDENT_WRITES]
STUDENT_PAGES = [
    "/student/rooms", "/student/records", "/student/invitations", "/student/waitlist", "/student/bookings/new",
    "/student/bookings/later/edit", "/student/bookings/later/cancel", "/student/penalties", "/student/notifications",
    "/student/api/records", "/student/api/invitations", "/student/api/waitlist",
    "/api/student/penalties", "/api/student/notifications",
]
LIBRARIAN_PAGES = [
    "/librarian/rooms", "/librarian/bookings", "/librarian/penalties", "/librarian/penalties/a",
    "/librarian/notifications", "/api/librarian/rooms", "/api/librarian/bookings", "/api/librarian/penalties",
    "/api/librarian/penalties/a", "/api/librarian/notifications",
]


@pytest.fixture
def ready(system):
    """10:05：館員與學生的每種寫入操作都有可以成功的對象，拒絕只會來自權限或 CSRF。"""
    system.book("ready", (10, 12), actor="b")
    system.book("using", (9, 12), room="r2", status=BookingStatus.CHECKED_IN)
    system.book("later", (18, 20))
    system.book("invited", (20, 21), actor="b", status=BookingStatus.PENDING_CONFIRMATION)
    period = system.slot(18, 19)
    system.add(
        NotificationRecord(
            id="notice", recipient_id="a", business_event_key="test", notification_type="TEST", content="待寄送",
        ),
        BookingInvitation(id="invite", booking_id="invited", invitee_id="a"),
        WaitlistEntry(
            id="queue", requester_id="a", room_id="r1", start_time=period.start, end_time=period.end,
        ),
    )
    system.at(10, 5)
    return system


def test_auth01_student_login_reaches_own_functions(system):
    """AUTH-01：每次登入建立新 Session，對應正確學生並進入學生功能。"""
    for count in (1, 2):
        browser = system.anonymous()
        response = system.sign_in(browser, "a")
        assert response.status_code == 302 and response.location.endswith("/student/rooms")
        assert browser.get(response.location).status_code == 200
        assert browser.get("/api/auth/me").json["user"]["student_id"] == "no-a"
        sessions = system.rows(UserSession)
        assert len(sessions) == len({s["token_hash"] for s in sessions}) == count
        assert all(s["student_db_id"] == "a" and s["librarian_id"] is None for s in sessions)


@pytest.mark.parametrize("actor", ["a", "lib"])
def test_auth03_failure_page_never_reveals_whether_account_exists(system, actor):
    """AUTH-03：帳號不存在與密碼錯誤的畫面，除了自己輸入的帳號外完全相同。"""
    browser = system.anonymous()
    real = "librarian" if actor == "lib" else "no-a"
    pages = []
    for account, password in ((real, "wrong"), ("nobody", "wrong"), ("nobody", system.password)):
        response = system.sign_in(browser, actor, account=account, password=password)
        assert response.status_code == 401 and "帳號或密碼錯誤" in response.text
        assert browser.client.get_cookie(system.app.config["AUTH_COOKIE_NAME"]) is None
        page = re.sub(r'(name="csrf_token" value=")[^"]+', r"\1", response.text)
        pages.append(page.replace(f'value="{account}"', 'value=""'))
    assert pages[0] == pages[1] == pages[2]
    assert system.rows(UserSession) == []
    assert browser.get("/api/auth/me").status_code == 401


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


@pytest.mark.parametrize("method, path, data", LIBRARIAN_WRITES + STUDENT_WRITES + STUDENT_FORMS)
def test_auth05_anonymous_writes_rejected_without_changes(ready, method, path, data):
    """AUTH-05：未登入直接請求學生及館員寫入操作。"""
    before = ready.snapshot()
    response = ready.anonymous().call(method, path, data)
    if response.status_code == 302:
        assert response.location.endswith("/login")
    else:
        assert response.status_code == 401
    assert ready.snapshot() == before


@pytest.mark.parametrize("path", STUDENT_PAGES + LIBRARIAN_PAGES)
def test_auth05_anonymous_queries_rejected(ready, path):
    """AUTH-05：未登入請求受保護的查詢頁面與 API，看不到任何業務資料。"""
    before = ready.snapshot()
    response = ready.anonymous().get(path)
    if response.status_code == 302:
        assert response.location.endswith("/login")
    else:
        assert response.status_code == 401
    assert not re.search("R10[1-3]|no-[a-e]|待寄送", response.text)
    assert ready.snapshot() == before


@pytest.mark.parametrize("method, path, data", STUDENT_WRITES)
def test_auth05_valid_student_requests_do_work(ready, method, path, data):
    """AUTH-05、AUTH-07、AUTH-09 對照組：同樣的請求由本人送出會成功。"""
    if path.endswith("/waitlist"):  # 候補須與有效預約重疊，改用同房 b 的時段
        data = dict(data, start=11, end=12)
    student = ready.login("a")
    before = ready.snapshot()
    assert student.call(method, path, data).status_code in (200, 201)
    assert ready.snapshot() != before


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


@pytest.mark.parametrize("path", LIBRARIAN_PAGES)
def test_auth06_student_cannot_open_librarian_pages(ready, path):
    """AUTH-06、AUTH-07：學生不能開啟館員查詢，包含他人的點數。"""
    response = ready.login("e").get(path)
    if response.status_code == 302:
        assert response.location.endswith("/rooms") and "librarian" not in response.location
    else:
        assert response.status_code == 403
    # 頁首會顯示登入者自己的學號 no-e。
    assert not re.search("R10[1-3]|no-[a-d]|待寄送", response.text)


def test_auth07_student_cannot_read_or_change_another_students_data(ready):
    """AUTH-07：e 以自己的 Session 操作 a 的預約、邀請、候補與設備，並查詢 a 的資料。"""
    ready.add(
        PenaltyPointItem(student_id="a", occurred_at=ready.at(10, 5)),
        BookingParticipant(booking_id="using", student_id="c"),
    )
    other = ready.login("e")
    before = ready.snapshot()
    targeted = [w for w in STUDENT_WRITES + STUDENT_FORMS if re.search("later|using|invite|queue", w[1])]
    assert len(targeted) == 12
    for method, path, data in targeted:
        assert other.call(method, path, data).status_code == 404, path
    for action in ("edit", "cancel"):
        assert other.get(f"/student/bookings/later/{action}").status_code == 404

    forged = "?student_db_id=a&student_id=no-a&requester_id=a"
    for path, key in [
        ("/student/api/records", "records"), ("/student/api/invitations", "invitations"),
        ("/student/api/waitlist", "waitlist"), ("/api/student/notifications", "notifications"),
    ]:
        assert other.get(path + forged).json[key] == [], path
    points = other.get("/api/student/penalties" + forged).json
    assert points["student_id"] == "no-e" and points["current_points"] == 0 and points["point_items"] == []
    for path in ("records", "invitations", "waitlist", "penalties", "notifications"):
        page = other.get(f"/student/{path}{forged}")
        assert page.status_code == 200 and not re.search("R10[1-3]|no-[a-d]|待寄送", page.text), path
    assert ready.snapshot() == before


def test_auth08_page_forms_are_audited_and_failures_are_not(ready):
    """AUTH-08：館員頁面表單與 API 相同，成功才留紀錄；寄送失敗須記為失敗。"""
    now = ready.at(10, 5)
    lib = ready.login("lib")

    def submit(path, **fields):
        response = lib.client.post("/librarian/" + path, data=dict(fields, csrf_token=lib.token))
        assert response.status_code == 302 and "/librarian/" in response.location

    for path, fields in [
        ("rooms", {"name": "壞房", "capacity": "0"}),
        ("rooms/r2/update", {"name": "R102", "capacity": "0"}),
        ("rooms/r2/deactivate", {}),
        ("rooms/r2/schedules", {"day_of_week": "3", "open_hour": "20", "close_hour": "21"}),
        ("bookings/later/check-in", {}),
        ("bookings/ready/complete-early", {}),
        ("penalties/a/adjust", {"delta": "-9", "reason": "超額"}),
        ("penalties/a/adjust", {"delta": "1", "reason": " "}),
    ]:
        submit(path, **fields)
    assert ready.rows(LibrarianAuditLog) == []

    submit("rooms", name="新房", capacity="4")
    room = next(r["id"] for r in ready.rows(StudyRoom) if r["name"] == "新房")
    submit(f"rooms/{room}/update", name="新房", capacity="5")
    submit(f"rooms/{room}/schedules", day_of_week="3", open_hour="9", close_hour="21")
    submit(f"rooms/{room}/deactivate")
    submit("bookings/ready/check-in")
    submit("bookings/ready/complete-early")
    submit("penalties/a/adjust", delta="1", reason="測試")
    submit("notifications/retry", notification_ids="notice", simulate_fail="1")
    submit("notifications/retry", notification_ids="notice")

    logs = ready.rows(LibrarianAuditLog)
    assert sorted((g["action_type"].value, g["target_id"]) for g in logs) == sorted([
        ("ROOM_CREATE", room), ("ROOM_UPDATE", room), ("SCHEDULE_UPDATE", room), ("ROOM_DEACTIVATE", room),
        ("BOOKING_CHECK_IN", "ready"), ("BOOKING_EARLY_COMPLETE", "ready"), ("PENALTY_ADJUST", "a"),
        ("NOTIFICATION_SEND", "notice"), ("NOTIFICATION_RETRY", "notice"),
    ])
    assert all(g["account_id"] == "lib" and g["created_at"] == now.replace(tzinfo=None) for g in logs)
    results = {g["action_type"].value: json.loads(g["details"]) for g in logs if g["target_id"] == "notice"}
    assert results["NOTIFICATION_SEND"]["after_status"] == "FAILED"
    assert results["NOTIFICATION_RETRY"]["after_status"] == "SENT"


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
@pytest.mark.parametrize("actor, writes", [("lib", LIBRARIAN_WRITES), ("a", STUDENT_WRITES + STUDENT_FORMS)])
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
