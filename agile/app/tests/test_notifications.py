from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from db_fixture import isolated_db
from db_backend import connect
from weekly_schedule import init_schedule, book_slot, reservations_for_admin
with patch.dict(os.environ, {"SECRET_KEY": "test-only"}):
    import app


class MailTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.path = isolated_db(self, Path(root) / "test.db")
        self.enterContext(patch.object(app, "DB_PATH", self.path))
        self.now = self.enterContext(patch("weekly_schedule.local_now"))
        self.now.return_value = datetime(2099, 1, 1, 8)
        init_schedule(self.path)
        with closing(connect(self.path)) as db, db:
            db.execute("INSERT INTO schedule_slots VALUES ('A','2099-01-01','09:00','10:00',0)")
        self.client = app.app.test_client()

    def reserve(self):
        self.assertIsNone(book_slot(self.path, "amy", "A", "2099-01-01", "09:00", "10:00"))

    def login(self, role, user):
        with self.client.session_transaction() as session:
            session.update(username=user, role=role)

    def records(self):
        with closing(connect(self.path)) as db:
            return [tuple(r) for r in db.execute(
                "SELECT kind, recipient, status FROM notifications ORDER BY kind").fetchall()]

    def test_booking_visible_only_to_owner(self):
        self.reserve()
        self.login("student", "amy")
        self.assertIn("預約成立", self.client.get("/notifications").text)
        self.login("student", "bob")
        self.assertNotIn("預約成立", self.client.get("/notifications?username=amy").text)

    def test_failure_retry_and_no_resend(self):
        with patch.dict(os.environ, {"MOCK_MAIL_MODE": "fail"}):
            self.reserve()
        self.assertEqual(self.records(), [("預約成立", "amy", "失敗")])
        self.login("admin", "staff")
        page = self.client.get("/notifications").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        path = re.search(r'action="(/notifications/[^"]+/retry)"', page)[1]
        self.login("student", "amy")
        self.assertEqual(self.client.post(path, data={"csrf_token": token}).status_code, 403)
        self.login("admin", "staff")
        for _ in range(2):
            self.client.post(path, data={"csrf_token": token})
        self.assertEqual(self.records(), [("預約成立", "amy", "成功")])
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM mail_attempts").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)

    def test_reminders_scoped_and_unique(self):
        self.reserve()
        self.now.return_value = datetime(2099, 1, 1, 8, 30)
        def query(mode, room="A"):
            reservations_for_admin(self.path, "2099-01-01", room, "", "", mode)
        query("all")
        query("start", "B")
        self.assertEqual(len(self.records()), 1)
        query("start")
        query("start")
        self.assertIn(("即將開始", "amy", "成功"), self.records())
        with closing(connect(self.path)) as db, db:
            db.execute("INSERT INTO check_ins SELECT id,'2099-01-01T09:00:00','staff' FROM reservations")
        self.now.return_value = datetime(2099, 1, 1, 9, 50)
        query("end")
        query("end")
        self.assertIn(("即將結束", "amy", "成功"), self.records())
        self.assertEqual(len(self.records()), 3)

    def test_two_adjustments_are_distinct(self):
        from penalties import Ledger
        with closing(connect(self.path)) as db, db:
            ledger = Ledger(db, "amy")
            for _ in range(2):
                ledger.change(self.now(), "館員調整", 1, "更正", "staff")
        self.assertEqual(len(self.records()), 2)

    def test_upcoming_does_not_mark_past_absent(self):
        self.reserve()
        self.now.return_value = datetime(2099, 1, 1, 9, 15)
        reservations_for_admin(self.path, "2099-01-01", "", "", "", "start")
        self.assertEqual(len(self.records()), 1)

    def test_pending_can_be_sent_from_original_record(self):
        from notifications import retry
        with patch.dict(os.environ, {"MOCK_MAIL_MODE": "pending"}):
            self.reserve()
        self.assertEqual(self.records()[0][2], "待寄送")
        with closing(connect(self.path)) as db:
            key = db.execute("SELECT id FROM notifications").fetchone()[0]
        retry(self.path, key, "staff")
        self.assertEqual(self.records(), [("預約成立", "amy", "成功")])

    def test_read_only_own_delivered_messages(self):
        self.reserve()
        self.login("student", "amy")
        page = self.client.get("/notifications").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        key = re.search(r'data-unread="([a-f0-9]+)"', page)[1]
        def count():
            return self.client.get("/notifications/unread").json["count"]
        def read():
            return self.client.post("/notifications/read", json=[key],
                                    headers={"X-CSRFToken": token})
        self.assertEqual(count(), 1)
        self.assertEqual(self.client.post("/notifications/read", json=[key]).status_code, 400)
        self.login("student", "bob")
        self.assertEqual(count(), 0)
        read()
        self.login("student", "amy")
        self.assertEqual(count(), 1)
        self.assertEqual(read().status_code, 200)
        read()
        self.assertEqual(count(), 0)
        self.assertNotIn('data-unread="', self.client.get("/notifications").text)
        self.login("admin", "staff")
        self.assertEqual(read().status_code, 403)

    def test_staff_reads_are_independent(self):
        self.reserve()
        self.login("admin", "staff")
        page = self.client.get("/notifications").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        key = re.search(r'data-unread="([a-f0-9]+)"', page)[1]
        def read():
            return self.client.post("/admin/notifications/read", json=[key],
                                    headers={"X-CSRFToken": token})
        self.assertEqual(self.client.get("/admin/notifications/unread").json["count"], 1)
        self.assertEqual(read().json["count"], 0)
        self.assertEqual(read().json["count"], 0)
        self.assertNotIn('data-unread="', self.client.get("/notifications").text)
        self.login("admin", "other")
        self.assertEqual(self.client.get("/admin/notifications/unread").json["count"], 1)
        self.login("student", "amy")
        self.assertEqual(read().status_code, 403)
        self.assertEqual(self.client.get("/notifications/unread").json["count"], 1)
