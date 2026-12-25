from datetime import timedelta
from unittest.mock import patch

from weekly_schedule import (
    cancel_reservation,
    reschedule_reservation,
    save_room,
)
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from db_backend import connect
from db_fixture import isolated_db
from group_booking import (
    join_waitlist,
    withdraw_waitlist,
)
from weekly_schedule import init_schedule


class WaitlistTest(unittest.TestCase):

    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "test.db")

        self.now = datetime(2099, 1, 1, 8, 0)
        self.day = "2099-01-02"

        init_schedule(self.db)

        with closing(connect(self.db)) as db, db:
            db.executemany("""
                INSERT INTO schedule_slots
                VALUES (?, ?, ?, ?, 0)
            """, [
                ("A", self.day, "10:00", "11:00"),
                ("A", self.day, "11:00", "12:00"),
                ("A", self.day, "12:00", "13:00"),
            ])

            db.execute("""
                INSERT INTO reservations (
                    room, slot_date, start_time,
                    end_time, username
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                "A", self.day, "10:00", "12:00",
                "student01"
            ))

    def join(self, user="student02",
             start="10:00", end="12:00"):

        return join_waitlist(
            self.db, user, "A", self.day,
            start, end, now=self.now
        )

    def status(self, key):
        with closing(connect(self.db)) as db:
            return db.execute("""
                SELECT status FROM waitlist_entries
                WHERE id = ?
            """, (key,)).fetchone()[0]

    def test_join_waitlist(self):
        key, error = self.join()

        self.assertIsNone(error)
        self.assertIsNotNone(key)
        self.assertEqual(self.status(key), "waiting")

        with closing(connect(self.db)) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM reservations"
            ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_duplicate_waitlist_is_rejected(self):
        key, error = self.join()
        self.assertIsNone(error)

        second_key, error = self.join()

        self.assertIsNone(second_key)
        self.assertIsNotNone(error)

    def test_available_slot_cannot_join_waitlist(self):
        key, error = self.join(
            start="12:00", end="13:00"
        )

        self.assertIsNone(key)
        self.assertIsNotNone(error)

    def test_only_owner_can_withdraw(self):
        key, error = self.join()
        self.assertIsNone(error)

        error = withdraw_waitlist(
            self.db, "student03", key,
            now=self.now
        )

        self.assertIsNotNone(error)
        self.assertEqual(self.status(key), "waiting")

        error = withdraw_waitlist(
            self.db, "student02", key,
            now=self.now
        )

        self.assertIsNone(error)
        self.assertEqual(self.status(key), "withdrawn")

    def test_waitlist_expires_at_start_time(self):
        key, error = self.join()
        self.assertIsNone(error)

        start = datetime(2099, 1, 2, 10, 0)

        for _ in range(2):
            error = withdraw_waitlist(
                self.db, "student02", key,
                now=start
            )
            self.assertIsNotNone(error)

        self.assertEqual(self.status(key), "expired")

        with closing(connect(self.db)) as db:
            count = db.execute("""
                SELECT COUNT(*) FROM notifications
                WHERE event_key = ?
                  AND kind = ?
            """, (
                f"waitlist:{key}", "候補失效"
            )).fetchone()[0]

        self.assertEqual(count, 1)

    def test_cancellation_promotes_waitlist(self):
        key, error = self.join()
        self.assertIsNone(error)

        with patch(
            "weekly_schedule.local_now",
            return_value=self.now
        ):
            found, error = cancel_reservation(
                self.db, "student01", "A",
                self.day, "10:00", None
            )

        self.assertTrue(found)
        self.assertIsNone(error)
        self.assertEqual(self.status(key), "promoted")

    def test_multiple_waitlist_promotions(self):
        first, error = self.join(
            start="10:00", end="11:00"
        )
        self.assertIsNone(error)

        second, error = join_waitlist(
            self.db, "student03", "A",
            self.day, "10:00", "12:00",
            now=self.now + timedelta(minutes=1)
        )
        self.assertIsNone(error)

        third, error = join_waitlist(
            self.db, "student04", "A",
            self.day, "11:00", "12:00",
            now=self.now + timedelta(minutes=2)
        )
        self.assertIsNone(error)

        with patch(
            "weekly_schedule.local_now",
            return_value=self.now + timedelta(minutes=3)
        ):
            found, error = cancel_reservation(
                self.db, "student01", "A",
                self.day, "10:00", None
            )

        self.assertTrue(found)
        self.assertIsNone(error)
        self.assertEqual(self.status(first), "promoted")
        self.assertEqual(self.status(second), "waiting")
        self.assertEqual(self.status(third), "promoted")

    def test_reschedule_does_not_promote_waitlist(self):
        key, error = self.join()
        self.assertIsNone(error)

        with closing(connect(self.db)) as db:
            booking_id = db.execute("""
                SELECT id FROM reservations
                WHERE username = ?
            """, ("student01",)).fetchone()[0]

        with patch(
            "weekly_schedule.local_now",
            return_value=self.now
        ):
            found, error = reschedule_reservation(
                self.db, "student01", booking_id,
                ("A", self.day, "12:00", "13:00")
            )

        self.assertTrue(found)
        self.assertIsNone(error)
        self.assertEqual(self.status(key), "waiting")

    def test_rename_preserves_waitlist(self):
        key, error = self.join()
        self.assertIsNone(error)

        self.assertIsNone(
            save_room(self.db, "A", "A-new", "4", "白板")
        )

        with closing(connect(self.db)) as db:
            room = db.execute("""
                SELECT room FROM waitlist_entries
                WHERE id = ?
            """, (key,)).fetchone()[0]

        self.assertEqual(room, "A-new")

        with patch(
            "weekly_schedule.local_now",
            return_value=self.now
        ):
            found, error = cancel_reservation(
                self.db, "student01", "A-new",
                self.day, "10:00", None
            )

        self.assertTrue(found)
        self.assertIsNone(error)
        self.assertEqual(self.status(key), "promoted")

