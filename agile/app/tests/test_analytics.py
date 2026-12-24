from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
import os
import unittest

from analytics import build_report, history_start
from db_backend import connect
from db_fixture import isolated_db
from weekly_schedule import init_schedule

with patch.dict(os.environ, {"SECRET_KEY": "test-only"}):
    import app


class AnalyticsTest(unittest.TestCase):

    def setUp(self):

        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "analytics.db")

        self.now = datetime(2025, 1, 13, 10, 30)
        self.day = date(2025, 1, 6)

        init_schedule(self.db)

        self.enterContext(
            patch.object(app, "DB_PATH", self.db)
        )

        self.enterContext(
            patch.object(app, "local_now", return_value=self.now)
        )

        self.enterContext(
            patch("weekly_schedule.local_now", return_value=self.now)
        )

        with closing(connect(self.db)) as db, db:

            db.execute("""
                INSERT INTO room_status VALUES ('A', 1)
            """)

            db.execute("""
                INSERT INTO room_profiles VALUES ('A', 4, '白板')
            """)

        self.client = app.app.test_client()

    def login(self, role):

        with self.client.session_transaction() as session:
            session.clear()
            session["role"] = role
            session["username"] = role + "01"

    def booking(
        self, day="2025-01-06",
        start="09:00", end="11:00",
        checked=None, outcome=None,
        recorded=None, cancelled=None
    ):

        with closing(connect(self.db)) as db, db:

            key = db.execute("""
                INSERT INTO reservations
                    (room, slot_date, start_time,
                     end_time, username, cancelled_at)
                VALUES ('A', ?, ?, ?, 'student01', ?)
                RETURNING id
            """, (day, start, end, cancelled)).fetchone()[0]

            if checked:
                db.execute("""
                    INSERT INTO check_ins VALUES (?, ?, 'admin01')
                """, (key, checked))

            if outcome:
                db.execute("""
                    INSERT INTO reservation_outcomes
                    VALUES (?, ?, ?, 'test', 'admin01')
                """, (key, outcome, recorded))

        return key

    def log(self, device, action, stamp):

        with closing(connect(self.db)) as db, db:

            db.execute("""
                INSERT INTO device_logs
                    (id, room, device, reservation_id,
                     action, reason, occurred_at)
                VALUES (?, 'A', ?, NULL, ?, 'test', ?)
            """, (
                uuid4().hex, device, action, stamp
            ))

    def report(self, start=None, end=None):

        return build_report(
            self.db,
            start or self.day,
            end or self.day,
            self.now
        )

    def test_actual_usage_early_finish(self):

        self.booking(
            checked="2025-01-06T09:10:00",
            outcome="已完成",
            recorded="2025-01-06T10:10:00"
        )

        report = self.report()

        self.assertEqual(report["summary"]["bookings"], 1)
        self.assertEqual(report["summary"]["scheduled_hours"], 2)
        self.assertEqual(report["summary"]["usage_hours"], 1)
        self.assertEqual(report["rooms"][0]["usage_hours"], 1)

    def test_cancelled_no_show_and_unknown(self):

        self.booking(
            start="08:00",
            end="09:00",
            cancelled="2025-01-05T09:00:00"
        )

        self.booking(
            start="09:00",
            end="10:00",
            outcome="未到場",
            recorded="2025-01-06T09:11:00"
        )

        self.booking(
            start="10:00",
            end="11:00",
            checked="2025-01-06T10:00:00"
        )

        self.booking(
            start="11:00",
            end="12:00"
        )

        s = self.report()["summary"]

        self.assertEqual(s["bookings"], 4)
        self.assertEqual(s["cancelled"], 1)
        self.assertEqual(s["no_show"], 1)
        self.assertEqual(s["checked_in"], 1)
        self.assertEqual(s["unresolved"], 1)
        self.assertEqual(s["no_show_rate"], 50.0)

    def test_device_cross_day_and_duplicate_on(self):

        self.log("light", "ON", "2025-01-05T23:30:00")
        self.log("light", "ON", "2025-01-06T00:10:00")
        self.log("light", "OFF", "2025-01-06T00:30:00")

        self.log("power", "ON", "2025-01-06T22:30:00")

        report = self.report()

        durations = {
            item["device"]: item["hours"]
            for item in report["devices"]
        }

        self.assertEqual(durations["light"], 0.5)
        self.assertEqual(durations["power"], 1.5)
        self.assertEqual(report["summary"]["device_hours"], 2)
        self.assertEqual(report["summary"]["open_device_intervals"], 1)

        self.assertEqual(
            history_start(self.db, self.now.date()),
            date(2025, 1, 5)
        )

    def test_average_excludes_unfinished_hour(self):

        self.booking(
            day="2025-01-06",
            checked="2025-01-06T09:00:00"
        )

        self.booking(
            day="2025-01-13",
            checked="2025-01-13T09:00:00"
        )

        report = self.report(
            end=self.now.date()
        )

        # 兩個週一的 09:00 都已完整結束
        self.assertEqual(report["heatmap_counts"][0][9], 2)
        self.assertEqual(report["average_heatmap"][0][9], 1)

        # 第二個週一的 10:00 尚未完整結束
        self.assertEqual(report["heatmap_counts"][0][10], 1)
        self.assertEqual(report["average_heatmap"][0][10], 1)

        self.assertEqual(report["summary"]["usage_hours"], 3.5)

    def test_long_range_monthly_trend(self):

        report = self.report(
            start=date(2024, 10, 1),
            end=self.now.date()
        )

        self.assertTrue(report["monthly"])

        self.assertEqual(
            [row["date"] for row in report["trend"]],
            ["2024-10", "2024-11", "2024-12", "2025-01"]
        )

        self.assertEqual(report["summary"]["usage_hours"], 0)
        self.assertIsNone(report["summary"]["peak_hour"])
        self.assertIsNone(report["summary"]["no_show_rate"])

    def test_guest_and_student_denied(self):

        self.assertEqual(
            self.client.get("/admin/analytics").status_code,
            302
        )

        self.login("student")

        for url in (
            "/admin/analytics",
            "/admin/analytics?download=csv"
        ):
            self.assertEqual(
                self.client.get(url).status_code, 403
            )

    def test_admin_dashboard_and_csv(self):

        self.login("admin")

        response = self.client.get("/admin/analytics")

        self.assertEqual(response.status_code, 200)
        self.assertIn("智慧空間營運分析", response.text)
        self.assertIn("每週時段使用熱力圖", response.text)

        csv = self.client.get(
            "/admin/analytics?period=30&download=csv"
        )

        self.assertEqual(csv.status_code, 200)
        self.assertIn("text/csv", csv.content_type)
        self.assertIn("attachment", csv.headers["Content-Disposition"])
        self.assertIn("平均需求", csv.text)

    def test_invalid_date_range(self):

        self.login("admin")

        response = self.client.get(
            "/admin/analytics?period=custom"
            "&start=2025-01-13&end=2025-01-01"
        )

        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
