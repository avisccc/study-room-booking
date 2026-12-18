from db_fixture import isolated_db
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import re
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "reschedule-test-only"}):
    import app

from weekly_schedule import init_schedule


class RescheduleReservationTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = isolated_db(self, Path(directory) / "schedule.db")
        self.day = "2099-04-01"
        init_schedule(self.database)
        with closing(connect(self.database)) as db, db:
            db.executemany(
                """INSERT INTO schedule_slots
                   (room, slot_date, start_time, end_time, reserved)
                   VALUES (?, ?, ?, ?, 0)""",
                [(room, self.day, "13:00", "14:00") for room in ("原討論室", "空閒討論室", "占用討論室")],
            )
            db.executemany(
                """INSERT INTO reservations (room, slot_date, start_time, end_time, username)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    ("原討論室", self.day, "13:00", "14:00", "student-a"),
                    ("占用討論室", self.day, "13:00", "14:00", "student-b"),
                ],
            )
        self.enterContext(patch.object(app, "DB_PATH", self.database))
        self.enterContext(patch("weekly_schedule.local_now", return_value=datetime(2099, 4, 1, 9)))
        self.client = app.app.test_client()
        with self.client.session_transaction() as session:
            session.update(username="student-a", role="student")

    def reschedule(self, new_room):
        page = self.client.get("/reservations/mine").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)
        self.assertIsNotNone(token)
        return self.client.post("/reservations/reschedule", data={
            "reservation_id": "1", "room": new_room, "date": self.day,
            "start_time": "13:00", "end_time": "14:00", "csrf_token": token.group(1),
        }, follow_redirects=True)

    def active_room(self):
        with closing(connect(self.database)) as db:
            return db.execute(
                "SELECT room FROM reservations WHERE id = 1 AND cancelled_at IS NULL"
            ).fetchone()[0]

    def test_move_to_available_slot_updates_reservation(self):
        response = self.reschedule("空閒討論室")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.active_room(), "空閒討論室")

    def test_occupied_target_preserves_original_reservation(self):
        response = self.reschedule("占用討論室")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.active_room(), "原討論室")
        self.assertIn("已被預約", response.get_data(as_text=True))

    def test_choose_a_different_slot_explicitly(self):
        with patch.object(app, "local_now", return_value=datetime(2099, 4, 1, 9)):
            page = self.client.get("/reservations/mine?edit=1").text
            self.assertIn("請選擇新時段", page)
            self.assertNotIn("2099-04-01 13:00–14:00 原討論室", page)
            self.assertIn("2099-04-01 13:00–14:00 空閒討論室", page)

    def test_three_hour_action_boundary(self):
        for minute, available in [(0, True), (1, False)]:
            with patch.object(app, "local_now", return_value=datetime(2099, 4, 1, 10, minute)):
                page = self.client.get("/reservations/mine").text
                self.assertEqual('class="edit"' in page, available)
                self.assertEqual('action="/reservations/cancel"' in page, available)

    def test_picker_keeps_original_context_and_requires_new_selection(self):
        with patch.object(app, "local_now", return_value=datetime(2099, 4, 1, 9)):
            page = self.client.get("/reservations/mine?edit=1").text
        for label in ("日期", "討論室", "使用時長", "可選時段", "原預約", "新預約"):
            self.assertIn(label, page)
        self.assertIn('data-day="2099-04-01"', page)
        self.assertIn('data-room="原討論室"', page)
        self.assertIn('data-hours="1"', page)
        self.assertIn('id="save-change" disabled', page)

    def test_cross_week_when_original_week_has_no_alternatives(self):
        from weekly_schedule import set_weekly
        self.enterContext(patch.object(app, "local_now", return_value=datetime(2099, 4, 1, 9)))
        weekday = str(datetime(2099, 4, 8).weekday())
        self.assertIsNone(set_weekly(self.database, "原討論室", [weekday], "14:00", "16:00"))
        with closing(connect(self.database)) as db, db:
            db.execute("UPDATE schedule_slots SET reserved=1 WHERE room='空閒討論室'")
        url = "/reservations/mine?edit=1"
        page = self.client.get(url).text
        self.assertIn('name="new_date"', page)
        self.assertIn('所選週沒有可改訂', page)
        for invalid in ("2099-03-31", "invalid"):
            self.assertIn('有效日期', self.client.get(url + "&new_date=" + invalid).text)
        page = self.client.get(url + "&new_date=2099-04-08").text
        self.assertIn('data-day="2099-04-08"', page)
        self.assertIn('2099-04-08 14:00–16:00 原討論室', page)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        result = self.client.post("/reservations/reschedule", data={
            "csrf_token": token, "reservation_id": "1",
            "target": '["原討論室","2099-04-08","14:00","16:00"]'
        }, follow_redirects=True)
        self.assertIn("預約已修改", result.text)
        self.assertIn('data-day="2099-04-08"', self.client.get(url).text)
