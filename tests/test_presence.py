import unittest
from datetime import date, datetime, timedelta, timezone

from boardbot.presence import Card, due, last_cutoff

KST = timezone(timedelta(hours=9))


def kst(*args):
    return datetime(*args, tzinfo=KST)


def card(status="외근", end=None, updated=kst(2026, 12, 9, 10, 0)):
    return Card("i", status, end, updated)


class CutoffTest(unittest.TestCase):
    def test_before_and_after_nine_pm(self):
        self.assertEqual(last_cutoff(kst(2026, 12, 9, 20, 59)), kst(2026, 12, 8, 21, 0))
        self.assertEqual(last_cutoff(kst(2026, 12, 9, 21, 0)), kst(2026, 12, 9, 21, 0))

    def test_utc_input(self):
        self.assertEqual(last_cutoff(datetime(2026, 12, 9, 12, 5, tzinfo=timezone.utc)), kst(2026, 12, 9, 21, 0))


class DueTest(unittest.TestCase):
    def test_day_trip_stays_until_evening(self):
        self.assertFalse(due(card(), kst(2026, 12, 9, 18, 0)))
        self.assertTrue(due(card(), kst(2026, 12, 9, 21, 5)))

    def test_office_and_empty_are_left_alone(self):
        self.assertFalse(due(card("사무실"), kst(2026, 12, 10, 9, 0)))
        self.assertFalse(due(card(None), kst(2026, 12, 10, 9, 0)))

    def test_set_after_cutoff_lasts_until_next_night(self):
        late = card(updated=kst(2026, 12, 9, 22, 30))  # 내일 바로 현장
        self.assertFalse(due(late, kst(2026, 12, 10, 9, 0)))
        self.assertTrue(due(late, kst(2026, 12, 10, 21, 0)))

    def test_multi_day_trip_waits_for_end_date(self):
        trip = card("출장", end=date(2026, 12, 11))
        self.assertFalse(due(trip, kst(2026, 12, 9, 21, 5)))
        self.assertFalse(due(trip, kst(2026, 12, 10, 21, 5)))
        self.assertTrue(due(trip, kst(2026, 12, 11, 21, 5)))

    def test_missed_night_is_caught_up(self):
        trip = card("출장", end=date(2026, 12, 11))
        self.assertTrue(due(trip, kst(2026, 12, 12, 8, 0)))


if __name__ == "__main__":
    unittest.main()
