from db_fixture import isolated_db
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "schedule-test-only"}):
    import app

from weekly_schedule import init_schedule, week_start


class ScheduleFilterTest(unittest.TestCase):
    def test_filters_slots_by_date_and_time(self):
        with TemporaryDirectory() as directory:
            database = isolated_db(self, Path(directory) / "schedule.db")
            init_schedule(database, demo=True)

            with patch.object(app, "DB_PATH", database), app.app.test_client() as client:
                with client.session_transaction() as session:
                    session["username"] = "test-student"
                    session["role"] = "student"

                response = client.get("/dashboard", query_string={
                    "date": week_start().isoformat(),
                    "start_time": "10:00",
                    "end_time": "11:00",
                })

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("10:00–11:00", html)
        self.assertNotIn("11:00–12:00", html)

    def test_students_see_and_filter_room_profiles(self):
        from weekly_schedule import save_room
        root = self.enterContext(TemporaryDirectory())
        db = isolated_db(self, Path(root) / "rooms.db")
        init_schedule(db, demo=True)
        name = "示範討論室 A"
        self.assertIsNone(save_room(db, name, name, "6", "白板、投影機"))
        with patch.object(app, "DB_PATH", db), app.app.test_client() as client:
            with client.session_transaction() as session:
                session.update(username="student", role="student")
            page = client.get("/dashboard?view=week").get_data(as_text=True)
            for text in ('<th class="capacity">容納人數</th><th>設備</th>',
                         '<td class="capacity">6 人</td>', '<td class="equipment">白板、投影機</td>',
                         '<td class="capacity">未設定</td>', '<td class="equipment">未列設備</td>'):
                self.assertIn(text, page)
            query = dict(date=week_start().isoformat(), start_time="10:00",
                         end_time="11:00", people="6", equipment="白板，投影機")
            def search():
                return client.get("/dashboard", query_string=query)
            page = search().get_data(as_text=True)
            self.assertIn(name, page)
            self.assertNotIn("示範討論室 B", page)
            query["people"] = "7"
            self.assertNotIn(name, search().get_data(as_text=True))
            query.update(people="1", equipment="白板、電視")
            self.assertNotIn(name, search().get_data(as_text=True))
            query["people"] = "0"
            self.assertEqual(search().status_code, 400)
