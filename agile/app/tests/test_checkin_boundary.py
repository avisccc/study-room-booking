import unittest
from datetime import datetime
from weekly_schedule import in_check_in_window


class HumanCheckInTest(unittest.TestCase):
    def test_early_checkin(self):
        self.assertFalse(
            in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 9, 59))
        )

    def test_checkin_at_start(self):
        self.assertTrue(
            in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 0, 0))
        )

    def test_checkin_mid_window(self):
        self.assertTrue(
            in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 2))
        )

    def test_checkin_near_end(self):
        self.assertTrue(
            in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 9, 59))
        )

    def test_checkin_at_end(self):
        self.assertTrue(
            in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 10, 0))
        )

    def test_late_checkin(self):
        self.assertFalse(
            in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 11))
        )


if __name__ == "__main__":
    unittest.main()