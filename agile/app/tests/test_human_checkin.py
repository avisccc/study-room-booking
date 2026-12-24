import unittest
from datetime import datetime
from weekly_schedule import in_check_in_window


class HumanCheckInTest(unittest.TestCase):

    def test_early_checkin(self):
        self.assertFalse(
            in_check_in_window(
                "2026-12-22", "10:00",
                datetime(2026, 12, 22, 9, 55)
            )
        )

    def test_checkin_1001(self):
        self.assertTrue(
            in_check_in_window(
                "2026-12-22", "10:00",
                datetime(2026, 12, 22, 10, 1)
            )
        )

    def test_checkin_1005(self):
        self.assertTrue(
            in_check_in_window(
                "2026-12-22", "10:00",
                datetime(2026, 12, 22, 10, 5)
            )
        )

    def test_checkin_1009(self):
        self.assertTrue(
            in_check_in_window(
                "2026-12-22", "10:00",
                datetime(2026, 12, 22, 10, 9)
            )
        )

    def test_late_checkin(self):
        self.assertFalse(
            in_check_in_window(
                "2026-12-22", "10:00",
                datetime(2026, 12, 22, 10, 11)
            )
        )


if __name__ == "__main__":
    unittest.main()