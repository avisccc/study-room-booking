from db_fixture import isolated_db
from contextlib import closing
import os
from pathlib import Path
import re
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "opening-hours-test-only"}):
    import app

from weekly_schedule import book_slot, init_schedule, slots_for_time_range


class OpeningHoursTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(directory) / "test.db")
        self.day = "2099-04-01"
        init_schedule(self.db)
        with closing(connect(self.db)) as connection, connection:
            connection.execute("INSERT INTO schedule_slots VALUES ('A', ?, '10:00', '11:00', 0)", (self.day,))
        self.enterContext(patch.object(app, "DB_PATH", self.db))
        self.client = app.app.test_client()

    def update(self, start, end, role="admin"):
        with self.client.session_transaction() as session:
            session.update(username=role, role=role)
        url = "/admin/rooms" if role == "admin" else f"/dashboard?date={self.day}"
        page = self.client.get(url).get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        return self.client.post("/admin/rooms/opening-hours", data={
            "name": "A", "date": self.day, "start_time": start,
            "end_time": end, "csrf_token": token,
        }, follow_redirects=True)

    def openings(self):
        return [(slot["start_time"], slot["end_time"]) for slot in slots_for_time_range(self.db, self.day)]

    def test_admin_replaces_openings_for_one_date(self):
        response = self.update("11:00", "13:00")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.openings(), [("11:00", "12:00"), ("12:00", "13:00")])
        self.assertIsNone(book_slot(self.db, "student", "A", self.day, "11:00", "13:00"))

    def test_changes_cannot_exclude_an_effective_reservation(self):
        self.assertIsNone(book_slot(self.db, "student", "A", self.day, "10:00", "11:00"))
        response = self.update("11:00", "13:00")
        self.assertIn("有效預約", response.get_data(as_text=True))
        self.assertEqual(self.openings(), [("10:00", "11:00")])

    def test_student_cannot_update_opening_hours(self):
        response = self.update("11:00", "13:00", role="student")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.openings(), [("10:00", "11:00")])

    def test_weekly_repeats_and_single_day_takes_priority(self):
        from datetime import date, timedelta
        from weekly_schedule import set_weekly, weekly_rules
        day = date.fromisoformat(self.day)
        self.assertIsNone(set_weekly(self.db, "A", [str(day.weekday())], "08:00", "12:00"))
        self.assertEqual(len(self.openings()), 1)
        self.day = (day + timedelta(days=7)).isoformat()
        self.assertEqual(len(self.openings()), 4)
        self.update("09:00", "11:00")
        self.assertEqual(len(self.openings()), 2)
        self.day = (day + timedelta(days=70)).isoformat()
        self.assertEqual(len(self.openings()), 4)
        self.assertIsNone(set_weekly(self.db, "A", [str(day.weekday())], None, None, True))
        self.assertFalse(weekly_rules(self.db))
        self.assertFalse(self.openings())

    def test_weekly_conflict_is_atomic(self):
        from datetime import date, timedelta
        from weekly_schedule import set_weekly, weekly_rules
        day = date.fromisoformat(self.day) + timedelta(days=7)
        days = [str(day.weekday()), str((day.weekday()+1)%7)]
        self.assertIsNone(set_weekly(self.db, "A", days, "08:00", "12:00"))
        self.assertIsNone(book_slot(self.db, "amy", "A", day.isoformat(), "08:00", "10:00"))
        for remove in (False, True):
            self.assertIn("已有預約", set_weekly(self.db, "A", days, "09:00", "11:00", remove))
        self.assertEqual([r["start_time"] for r in weekly_rules(self.db)], ["08:00"]*2)
        self.day = day.isoformat()
        self.assertEqual(len(self.openings()), 4)

    def test_opening_hours_forms_offer_only_valid_whole_hours(self):
        with self.client.session_transaction() as session:
            session.update(username="staff", role="admin")
        page = self.client.get("/admin/rooms").text
        for action in ("/admin/rooms/weekly", "/admin/rooms/opening-hours"):
            form = re.search(r'<form[^>]*action="' + re.escape(action) + r'"[^>]*>(.*?)</form>', page, re.S)[1]
            for field, hours in (("start_time", range(23)), ("end_time", range(1, 24))):
                select = re.search(r'<select name="' + field + r'" required>(.*?)</select>', form, re.S)[1]
                self.assertIn('<option value="" selected disabled>', select)
                self.assertEqual(re.findall(r'<option value="(\d\d:\d\d)"', select),
                                 [f"{hour:02}:00" for hour in hours])
            self.assertNotIn('type="time"', form)

    def test_weekly_admin_form(self):
        with self.client.session_transaction() as session:
            session.update(username="staff", role="admin")
        page = self.client.get("/admin/rooms").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        data = dict(name="A", weekday=["0","4"], start_time="08:00", end_time="17:00", csrf_token=token)
        url = "/admin/rooms/weekly"
        page = self.client.post(url, data=data, follow_redirects=True).text
        self.assertIn("每週一", page)
        self.assertIn("每週五", page)
        for change in (dict(weekday=[]),dict(weekday=["7"]),dict(start_time="08:30"),dict(end_time="07:00")):
            self.assertIn('class="error"', self.client.post(url, data={**data, **change}, follow_redirects=True).text)
        with self.client.session_transaction() as session:
            session.update(username="amy", role="student")
        self.assertEqual(self.client.post(url, data=data).status_code, 403)

    def test_room_changes_record_successful_actions_only(self):
        page = self.update("08:00", "12:00").text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        self.assertIn("08:00–12:00", page)
        self.update("12:00", "08:00")
        data = {"name": "A", "csrf_token": token}
        for active in ("0", "1"):
            self.client.post("/admin/rooms/status", data={**data, "active": active})
        weekly = {**data, "weekday": "0", "start_time": "09:00", "end_time": "12:00"}
        self.client.post("/admin/rooms/weekly", data=weekly)
        self.client.post("/admin/rooms/weekly", data={**weekly, "action": "remove"})
        with closing(connect(self.db)) as db:
            rows = db.execute("SELECT action, room, actor, occurred_at FROM room_changes").fetchall()
        self.assertCountEqual([row[0] for row in rows],
            ["設定單日時段", "停用討論室", "啟用討論室", "設定每週時段", "移除每週時段"])
        self.assertTrue(all(row[1] == "A" and row[2] == "admin" and row[3] for row in rows))

    def test_room_log_shows_previous_hours_and_paginates(self):
        page = self.update("08:00", "12:00").text
        self.assertIn("10:00–11:00 → 08:00–12:00", page)
        for _ in range(10):
            self.update("09:00", "12:00")
        first = self.client.get("/admin/rooms").text
        second = self.client.get("/admin/rooms?log_page=2").text
        self.assertIn("下一頁", first)
        self.assertNotIn("10:00–11:00 → 08:00–12:00", first)
        self.assertIn("10:00–11:00 → 08:00–12:00", second)
        self.assertIn("上一頁", second)
