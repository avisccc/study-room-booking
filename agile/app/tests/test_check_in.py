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

    def test_scoped_no_show_once(self):
        with closing(connect(self.db)) as db, db:
            db.execute("""INSERT INTO reservations
                (id, room, slot_date, start_time, end_time, username)
                VALUES (2, 'B', '2099-01-01', '09:00', '10:00', 'other')""")
        url = "/admin/reservations?date=2099-01-01&room=A"
        self.clock.return_value = datetime(2099, 1, 1, 9, 10)
        self.assertNotIn("未到場", self.client.get(url).text)
        self.clock.return_value = datetime(2099, 1, 1, 9, 10, 1)
        for _ in range(2):
            self.assertIn("未到場", self.client.get(url).text)
        with closing(connect(self.db)) as db:
            rows = db.execute("SELECT username, points, recorded_at FROM no_show_points").fetchall()
            self.assertEqual([tuple(r) for r in rows], [("student1", 1, "2099-01-01T09:10:01")])

    def test_auto_finish_at_end(self):
        self.submit()
        self.clock.return_value = datetime(2099, 1, 1, 10)
        self.login("student", "student1")
        self.assertIn("已完成", self.client.get("/reservations/mine").text)

    def test_early_finish_requires_staff_and_check_in(self):
        def finish():
            return self.client.post("/admin/reservations/1/finish",
                                    data={"csrf_token": self.token}, follow_redirects=True)
        self.assertIn("尚未報到", finish().text)
        self.submit()
        self.login("student", "student1")
        self.assertEqual(finish().status_code, 403)
        self.login("admin", "staff")
        self.assertIn("已完成", finish().text)
        self.assertIn("已結束", finish().text)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reservation_outcomes").fetchone()[0], 1)

    def test_filtered_availability_releases_only_matching_room(self):
        with closing(connect(self.db)) as db, db:
            db.execute("UPDATE reservations SET end_time='11:00' WHERE id=1")
            db.execute("""INSERT INTO reservations
                (id, room, slot_date, start_time, end_time, username)
                VALUES (2, 'B', '2099-01-01', '09:00', '11:00', 'other')""")
            for room, capacity in [('A', 8), ('B', 2)]:
                db.execute("INSERT INTO schedule_slots VALUES (?, '2099-01-01','10:00','11:00',0)", (room,))
                db.execute("INSERT INTO room_profiles VALUES (?, ?, '')", (room, capacity))
        self.clock.return_value = datetime(2099, 1, 1, 9, 11)
        self.login("student", "student1")
        with patch.object(app, "local_now", self.clock):
            self.client.get("/dashboard?date=2099-01-01&people=6")
        with closing(connect(self.db)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT booking_id FROM reservation_outcomes").fetchall()], [1])
        from weekly_schedule import slots_for_time_range
        self.assertFalse(slots_for_time_range(self.db, "2099-01-01")[0]["reserved"])

    def test_history_filters_and_links_original_penalty(self):
        self.clock.return_value = datetime(2099, 1, 1, 9, 11)
        self.login("student", "student1")
        with closing(connect(self.db)) as db, db:
            db.executemany("""INSERT INTO reservations
                (id,room,slot_date,start_time,end_time,username,cancelled_at)
                VALUES (?,?,'2099-01-02','09:00','10:00',?,?)""",
                [(2,'明天','student1',None),(3,'已退訂','student1','2098-12-31'),
                 (4,'別人的','other','2098-12-31')])
        url = "/reservations/mine?view="
        current = self.client.get(url + "current").text
        self.assertIn("明天", current)
        self.assertNotIn("已退訂", current)
        self.assertNotIn("當次記點 +1", current)
        for _ in range(2):
            history = self.client.get(url + "history").text
            self.assertIn("已退訂", history)
            self.assertNotIn("明天", history)
            self.assertNotIn("別人的", history)
            self.assertEqual(history.count("當次記點 +1"), 1)
