
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from attendance import finish
from db_backend import connect
from db_fixture import isolated_db
from devices import DEVICES, device_snapshot, set_devices
from weekly_schedule import init_schedule, save_room


class DeviceTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "test.db")
        self.now = datetime(2099, 1, 1, 9, 5)
        init_schedule(self.db)
        self.booking(1, "A", "student1", checked=True)
        self.booking(2, "B", "student2", checked=True)
        self.booking(3, "C", "student1")
        self.booking(4, "D", "student1", cancelled="2098-12-31")

    def booking(self, key, room, owner, checked=False, cancelled=None):
        with closing(connect(self.db)) as db, db:
            db.execute("""
                INSERT INTO reservations
                    (id, room, slot_date, start_time, end_time,
                     username, cancelled_at)
                VALUES (?, ?, '2099-01-01', '09:00', '10:00', ?, ?)
            """, (key, room, owner, cancelled))
            if checked:
                db.execute("""
                    INSERT INTO check_ins (reservation_id, checked_at, staff)
                    VALUES (?, '2099-01-01T09:00:00', 'staff')
                """, (key,))

    def snapshot(self, key=1, user="student1", now=None):
        return device_snapshot(self.db, key, user, now or self.now)

    def states(self, key=1, user="student1", now=None):
        return {
            item["name"]: item["active"]
            for item in self.snapshot(key, user, now)["devices"]
        }

    def operate(self, key=1, user="student1", device=None,
                active=True, now=None):
        return set_devices(
            self.db, key, user, now or self.now,
            device=device, active=active
        )

    def test_room_rename_preserves_device_control(self):
        self.assertIsNone(self.operate())
        self.assertEqual(self.states(), dict.fromkeys(DEVICES, True))

        self.assertIsNone(
            save_room(self.db, "A", "A-new", "4", "白板")
        )

        self.assertEqual(self.snapshot()["room"], "A-new")
        self.assertEqual(self.states(), dict.fromkeys(DEVICES, True))

        self.assertIsNone(self.operate(active=False))
        self.assertFalse(any(self.states().values()))

        with closing(connect(self.db)) as db:
            for table in ("device_states", "device_logs"):
                rows = db.execute(
                    f"SELECT DISTINCT room FROM {table}"
                ).fetchall()
                self.assertEqual(
                    [row[0] for row in rows], ["A-new"]
                )

    def test_room_rename_preserves_auto_shutdown(self):
        self.assertIsNone(self.operate())

        self.assertIsNone(
            save_room(self.db, "A", "A-new", "4", "白板")
        )

        end = datetime(2099, 1, 1, 10, 0)

        self.assertFalse(any(self.states(now=end).values()))

        logs = self.snapshot(now=end)["logs"]

        self.assertEqual(
            sum(log["action"] == "OFF" for log in logs), 4
        )

    def test_individual_switch(self):
        self.assertIsNone(self.operate(device="light"))
        self.assertIsNone(self.operate(device="air_conditioner"))
        self.assertIsNone(self.operate(device="light", active=False))
        self.assertEqual(self.states(), {
            "light": False,
            "air_conditioner": True,
            "door": False,
            "power": False,
        })
        logs = self.snapshot()["logs"]
        self.assertEqual(len(logs), 3)

    def test_all_switches_are_idempotent(self):
        for _ in range(2):
            self.assertIsNone(self.operate())
        self.assertEqual(self.states(), dict.fromkeys(DEVICES, True))
        self.assertEqual(len(self.snapshot()["logs"]), 4)

        for _ in range(2):
            self.assertIsNone(self.operate(active=False))
        self.assertEqual(self.states(), dict.fromkeys(DEVICES, False))
        self.assertEqual(len(self.snapshot()["logs"]), 8)

    def test_only_owner_can_operate_or_view(self):
        self.assertIsNotNone(self.operate(user="student2"))
        self.assertIsNone(self.snapshot(user="student2"))
        self.assertFalse(any(self.states().values()))
        self.assertEqual(self.snapshot()["logs"], [])

    def test_not_checked_in_cancelled_and_invalid_input(self):
        self.assertIsNotNone(self.operate(key=3))
        self.assertIsNotNone(self.operate(key=4))
        self.assertIsNotNone(self.operate(key=99))
        self.assertIsNotNone(self.operate(device="unknown"))
        self.assertIsNotNone(self.operate(active="on"))
        for key in (1, 3, 4):
            self.assertFalse(any(self.states(key).values()))
            self.assertEqual(self.snapshot(key)["logs"], [])

    def test_before_start_and_after_end(self):
        before = datetime(2099, 1, 1, 8, 59)
        after = datetime(2099, 1, 1, 10)
        self.assertIsNotNone(self.operate(now=before))
        self.assertIsNotNone(self.operate(now=after))
        self.assertFalse(any(self.states(now=after).values()))
        self.assertEqual(self.snapshot(now=after)["logs"], [])

    def test_end_time_turns_off_devices_once(self):
        self.assertIsNone(self.operate())
        self.assertIsNone(self.operate(key=2, user="student2",
                                      device="light"))
        end = datetime(2099, 1, 1, 10)
        for _ in range(2):
            self.assertFalse(any(self.states(now=end).values()))
        logs = self.snapshot(now=end)["logs"]
        off = [log for log in logs if log["action"] == "OFF"]
        self.assertEqual(len(logs), 8)
        self.assertEqual(len(off), 4)
        for log in off:
            self.assertEqual(log["reason"], "使用時間屆滿")
            self.assertEqual(log["occurred_at"], end.isoformat())

        # Check room B without triggering its own settlement.
        with closing(connect(self.db)) as db:
            row = db.execute("""
                SELECT active FROM device_states
                WHERE room='B' AND device='light'
            """).fetchone()
            self.assertEqual(row[0], 1)

    def test_early_finish_turns_off_devices(self):
        self.assertIsNone(self.operate())
        self.assertIsNone(self.operate(key=2, user="student2",
                                      device="light"))
        self.assertIsNone(finish(self.db, 1, "staff", lambda: self.now))
        self.assertIsNotNone(finish(self.db, 1, "staff", lambda: self.now))
        self.assertFalse(any(self.states().values()))
        self.assertTrue(self.states(2, "student2")["light"])
        self.assertIsNotNone(self.operate())
        off = [log for log in self.snapshot()["logs"]
               if log["action"] == "OFF"]
        self.assertEqual(len(off), 4)
        self.assertTrue(all(
            log["reason"] == "館員提前結束" for log in off
        ))

    def test_no_show_turns_off_stale_device(self):
        # Simulate a stale ON state; normal permission checks forbid it.
        with closing(connect(self.db)) as db, db:
            db.execute("""
                INSERT INTO device_states
                    (room, device, active, reservation_id, updated_at)
                VALUES ('C', 'light', 1, 3, ?)
            """, (self.now.isoformat(),))

        late = datetime(2099, 1, 1, 9, 11)
        for _ in range(2):
            self.assertFalse(any(self.states(3, now=late).values()))

        logs = self.snapshot(3, now=late)["logs"]
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["action"], "OFF")
        self.assertEqual(logs[0]["reason"], "逾時未報到")


if __name__ == "__main__":
    unittest.main()
