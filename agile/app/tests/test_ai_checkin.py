import unittest
from datetime import datetime
from weekly_schedule import in_check_in_window

class AICheckInTest(unittest.TestCase):
    def test_one_second_before_start(self):
        self.assertFalse(in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 9, 59, 59)))

    def test_exact_start(self):
        self.assertTrue(in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 0)))

    def test_exact_deadline(self):
        self.assertTrue(in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 10)))

    def test_one_second_after_deadline(self):
        self.assertFalse(in_check_in_window("2026-12-22", "10:00", datetime(2026, 12, 22, 10, 10, 1)))

    def test_window_crosses_midnight(self):
        self.assertTrue(in_check_in_window("2026-12-22", "23:55", datetime(2026, 12, 23, 0, 0)))

if __name__ == "__main__":
    unittest.main()
