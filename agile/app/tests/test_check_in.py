from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from db_backend import connect
from db_fixture import isolated_db
from weekly_schedule import init_schedule

with patch.dict(os.environ, {"SECRET_KEY": "test-only"}):
    import app


class CheckInTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "test.db")
        self.enterContext(patch.object(app, "DB_PATH", self.db))
        self.clock = self.enterContext(patch("weekly_schedule.local_now"))
        self.clock.return_value = datetime(2099, 1, 1, 9)
        init_schedule(self.db)
        with closing(connect(self.db)) as db, db:
            db.execute("""INSERT INTO reservations
                (id, room, slot_date, start_time, end_time, username)
                VALUES (1, 'A', '2099-01-01', '09:00', '10:00', 'student1')""")
        self.client = app.app.test_client()
        self.login("admin", "staff")
        page = self.client.get("/admin/reservations?date=2099-01-01").text
        self.token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]

    def login(self, role, name):
        with self.client.session_transaction() as session:
            session.update(role=role, username=name)

    def submit(self, owner="student1"):
        return self.client.post("/admin/reservations/1/check-in",
                                data={"csrf_token": self.token, "owner": owner},
                                follow_redirects=True)

    def test_inclusive_deadline_and_duplicate(self):
        self.clock.return_value = datetime(2099, 1, 1, 9, 10)
        self.assertIn("報到成功", self.submit().text)
        self.assertIn("不可重複", self.submit().text)
        self.login("student", "student1")
        self.assertIn("已報到", self.client.get("/reservations/mine").text)
        with closing(connect(self.db)) as db:
            rows = db.execute("SELECT staff, checked_at FROM check_ins").fetchall()
            self.assertEqual([tuple(row) for row in rows], [("staff", "2099-01-01T09:10:00")])

    def test_only_staff_can_confirm_owner_at_start(self):
        self.assertIn("預約者本人", self.submit("other").text)
        self.login("student", "student1")
        self.assertEqual(self.submit().status_code, 403)
        self.login("admin", "staff")
        self.assertIn("報到成功", self.submit().text)

    def test_outside_window_and_cancelled(self):
        for stamp in ("08:59:59", "09:10:01"):
            self.clock.return_value = datetime.fromisoformat("2099-01-01T" + stamp)
            self.assertIn("不在報到時間", self.submit().text)
        self.clock.return_value = datetime(2099, 1, 1, 9)
        with closing(connect(self.db)) as db, db:
            db.execute("UPDATE reservations SET cancelled_at='2098-12-30' WHERE id=1")
        self.assertIn("已取消", self.submit().text)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM check_ins").fetchone()[0], 0)
