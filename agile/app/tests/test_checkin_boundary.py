import unittest
from datetime import datetime
from weekly_schedule import in_check_in_window


class TestCheckIn(unittest.TestCase):
    def test_pass(self):
        d = "2026-12-22"
        s = "10:00"
        times = [
            datetime(2026, 12, 22, 10, 0, 0),
            datetime(2026, 12, 22, 10, 2),
            datetime(2026, 12, 22, 10, 9, 59),
            datetime(2026, 12, 22, 10, 10, 0),
        ]
        for t in times:
            self.assertTrue(in_check_in_window(d, s, t))

    def test_fail(self):
        d = "2026-12-22"
        s = "10:00"
        self.assertFalse(in_check_in_window(d, s, datetime(2026, 12, 22, 9, 59)))
        self.assertFalse(in_check_in_window(d, s, datetime(2026, 12, 22, 10, 11)))


if __name__ == '__main__':
    unittest.main()