from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from db_fixture import isolated_db
from db_backend import connect
from weekly_schedule import init_schedule, book_slot, reservations_for_student
with patch.dict(os.environ, {"SECRET_KEY": "test-only"}):
    import app
from penalties import account


class PenaltiesTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.path = isolated_db(self, Path(temp) / "test.db")
        init_schedule(self.path)
        self.start = datetime(2099, 1, 1, 8)
        with closing(connect(self.path)) as db, db:
            db.execute("CREATE TABLE users (username TEXT PRIMARY KEY, role TEXT)")
            db.execute("INSERT INTO users VALUES ('amy','student'), ('bob','student')")
            db.execute("INSERT INTO schedule_slots VALUES ('A','2099-01-02','10:00','11:00',0)")
        self.enterContext(patch.object(app, "DB_PATH", self.path))

    def state(self, day, delta=None, reason="更正"):
        return account(self.path, "amy", lambda: self.start + timedelta(days=day),
                       delta, reason, "staff")

    def test_expiry_does_not_restart_on_query(self):
        self.assertEqual(self.state(0, 4)["until"], self.start + timedelta(days=7))
        self.assertEqual(self.state(7)["score"], 3)
        self.assertIsNone(self.state(7)["until"])
        self.assertIsNone(self.state(8)["until"])
        self.assertEqual(self.state(8, 1)["until"], self.start + timedelta(days=15))

    def test_extend_and_manual_release(self):
        self.state(0, 3)
        self.assertEqual(self.state(2, 1)["until"], self.start + timedelta(days=9))
        self.assertIsNone(self.state(3, -2)["until"])

    def test_automatic_recovery_does_not_lift_early(self):
        self.state(0, 2)
        self.state(3, 1)
        self.assertEqual(self.state(7)["score"], 2)
        self.assertEqual(self.state(7)["until"], self.start + timedelta(days=10))

    def test_fifo_and_catch_up(self):
        self.state(0, 1)
        self.state(4, 3)
        self.state(5, -1)
        self.assertEqual(self.state(7)["score"], 3)
        self.assertEqual(self.state(18)["score"], 1)
        self.assertEqual(self.state(25)["score"], 0)
        self.assertEqual(self.state(26, 1)["score"], 1)
        self.assertEqual(self.state(32)["score"], 1)

    def test_bad_adjustments(self):
        self.state(0, 1)
        for delta, reason in [(-2, "更正"), (1, " "), (0, "x"), ("1.2", "x")]:
            with self.assertRaises(ValueError):
                self.state(1, delta, reason)
        self.assertEqual(self.state(1)["score"], 1)

    def test_absence_blocks_booking_once(self):
        with closing(connect(self.path)) as db, db:
            db.execute("""INSERT INTO reservations (username,room,slot_date,start_time,end_time)
                        VALUES ('amy','A','2099-01-01','08:00','09:00')""")
        self.state(0, 2)
        with patch("weekly_schedule.local_now", return_value=self.start + timedelta(minutes=11)):
            for _ in range(2):
                reservations_for_student(self.path, "amy")
            self.assertIn("停權", book_slot(self.path, "amy", "A", "2099-01-02", "10:00", "11:00"))
            self.assertIsNone(book_slot(self.path, "bob", "A", "2099-01-02", "10:00", "11:00"))
        self.assertEqual(self.state(1)["score"], 3)

    def test_admin_form_and_student_privacy(self):
        client = app.app.test_client()
        with client.session_transaction() as session:
            session.update(username="staff", role="admin")
        html = client.get("/admin/points?username=amy").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', html)[1]
        data = dict(csrf_token=token, username="amy", delta="3", reason="測試調整")
        page = client.post("/admin/points", data=data, follow_redirects=True)
        self.assertIn("測試調整", page.text)
        with client.session_transaction() as session:
            session.update(username="bob", role="student")
        self.assertEqual(client.post("/admin/points", data=data).status_code, 403)
        self.assertIn("0 點", client.get("/points?username=amy").text)
        with client.session_transaction() as session:
            session["username"] = "amy"
        self.assertIn("停權至", client.get("/points").text)

    def test_ended_absence_before_booking_without_opening_history(self):
        self.state(0, 2)
        with closing(connect(self.path)) as db, db:
            db.executemany("""INSERT INTO reservations (username,room,slot_date,start_time,end_time)
                VALUES (?,?,'2099-01-01','08:00','09:00')""", [('amy','A'), ('bob','B')])
        with patch("weekly_schedule.local_now", return_value=datetime(2099, 1, 2, 8)):
            for _ in range(2):
                error = book_slot(self.path, "amy", "A", "2099-01-02", "10:00", "11:00")
                self.assertIn("停權", error or "")
        self.assertEqual(self.state(1)["score"], 3)
        with closing(connect(self.path)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT username FROM no_show_points").fetchall()], ["amy"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 2)
