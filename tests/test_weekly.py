import unittest
from datetime import date, datetime, timedelta, timezone

from boardbot.schedule import Row
from boardbot.weekly import (Change, WeekFields, desired_options, half_weeks, last_finished_half,
                             opening_day, plan_changes, report_day, window,
                             year_filter)

F = WeekFields()
HOLIDAYS = {date(2026, 12, 25), date(2026, 12, 11), date(2026, 12, 10)}


def closed(day):
    return day.weekday() >= 5 or day in HOLIDAYS


def kst(*args):
    return datetime(*args, tzinfo=timezone(timedelta(hours=9)))


def row(item="i", **values):
    named = {F.week: values.pop("week", None), "주간": values.pop("column", None),
             "연간": values.pop("year", None), F.memo: values.pop("memo", None)}
    return Row(item, "card", None, {k: v for k, v in named.items() if v}, "c")


class ReportDayTest(unittest.TestCase):
    def test_friday_when_open(self):
        self.assertEqual(report_day(date(2026, 12, 4), closed), date(2026, 12, 4))

    def test_steps_back_over_holidays(self):
        self.assertEqual(report_day(date(2026, 12, 11), closed), date(2026, 12, 9))
        self.assertEqual(report_day(date(2026, 12, 25), closed), date(2026, 12, 24))

    def test_whole_week_off_keeps_friday(self):
        self.assertEqual(report_day(date(2026, 12, 4), lambda d: True), date(2026, 12, 4))


class WindowTest(unittest.TestCase):
    def test_next_week_waits_for_opening_morning(self):
        before = window(kst(2026, 12, 3, 5, 59), 1, closed)
        after = window(kst(2026, 12, 3, 6, 0), 1, closed)
        self.assertEqual([w.key for w in before], ["2026-12-04", "2026-11-27"])
        self.assertEqual([w.key for w in after], ["2026-12-11", "2026-12-04", "2026-11-27"])
        self.assertEqual(after[0].label, "2026-12-09")

    def test_next_week_opens_early_when_friday_is_off(self):
        self.assertEqual([w.key for w in window(kst(2026, 12, 23, 5, 59), 0, closed)], ["2026-12-25"])
        weeks = window(kst(2026, 12, 23, 6, 0), 0, closed)
        self.assertEqual([w.key for w in weeks], ["2027-01-01", "2026-12-25"])

    def test_weekend_still_shows_next_week(self):
        self.assertEqual(window(kst(2026, 12, 6, 12, 0), 0, closed)[0].key, "2026-12-11")


class OpeningDayTest(unittest.TestCase):
    def test_day_before_report_day(self):
        self.assertEqual(opening_day(date(2026, 12, 4), closed), date(2026, 12, 3))
        self.assertEqual(opening_day(date(2026, 12, 11), closed), date(2026, 12, 8))
        self.assertEqual(opening_day(date(2026, 12, 25), closed), date(2026, 12, 23))

    def test_skips_days_off_before_report_day(self):
        off = lambda d: closed(d) or d == date(2026, 12, 3)
        self.assertEqual(opening_day(date(2026, 12, 4), off), date(2026, 12, 2))

    def test_monday_report_day_opens_itself(self):
        off = lambda d: d.weekday() != 0
        self.assertEqual(opening_day(date(2026, 12, 4), off), date(2026, 11, 30))


class OptionsTest(unittest.TestCase):
    def test_keeps_ids_and_relabels(self):
        weeks = window(kst(2026, 12, 4, 9, 0), 1, closed)
        current = [{"id": "a", "name": "2026-12-04", "description": "2026-12-04", "color": "BLUE"},
                   {"id": "b", "name": "2026-11-27", "description": "2026-11-27", "color": "GRAY"},
                   {"id": "c", "name": "2026-11-20", "description": "2026-11-20", "color": "GRAY"}]
        payload = desired_options(weeks, current)
        self.assertEqual([(p.get("id"), p["name"]) for p in payload],
                         [(None, "2026-12-09"), ("a", "2026-12-04"), ("b", "2026-11-27")])
        self.assertEqual(payload[1]["color"], "BLUE")

    def test_no_change(self):
        weeks = window(kst(2026, 12, 2, 9, 0), 0, closed)
        current = [{"id": "a", "name": "2026-12-04", "description": "2026-12-04"}]
        self.assertIsNone(desired_options(weeks, current))


class ChangesTest(unittest.TestCase):
    keys = {"2026-12-09": "2026-12-11", "2026-12-04": "2026-12-04", "2026-11-27": "2026-11-27",
            "2026-06-05": "2026-06-05"}
    shown = {"주간": {"2026-12-11", "2026-12-04", "2026-11-27"},
             "연간": {"2026-12-11", "2026-12-04", "2026-11-27", "2026-06-05"}}

    def plan(self, *rows):
        return plan_changes(rows, fields=F, mirrors=["주간", "연간"], keys_by_label=self.keys, shown=self.shown)

    def test_week_fills_mirrors(self):
        self.assertEqual(self.plan(row(week="2026-12-04")),
                         [Change("i", set=(("주간", "2026-12-04"), ("연간", "2026-12-04")), memo="2026-12-04")])

    def test_older_week_fills_year_only(self):
        self.assertEqual(self.plan(row(week="2026-06-05")),
                         [Change("i", set=(("연간", "2026-06-05"),), memo="2026-06-05")])

    def test_card_added_under_column_gets_week(self):
        self.assertEqual(self.plan(row(column="2026-12-09")),
                         [Change("i", week="2026-12-11", set=(("연간", "2026-12-11"),), memo="2026-12-11")])

    def test_dragged_column_moves_week_and_year(self):
        self.assertEqual(self.plan(row(week="2026-12-04", column="2026-11-27", year="2026-12-04", memo="2026-12-04")),
                         [Change("i", week="2026-11-27", set=(("연간", "2026-11-27"),), memo="2026-11-27")])

    def test_dragged_year_to_old_week_clears_column(self):
        self.assertEqual(self.plan(row(week="2026-12-04", column="2026-12-04", year="2026-06-05", memo="2026-12-04")),
                         [Change("i", week="2026-06-05", clear=("주간",), memo="2026-06-05")])

    def test_changed_week_moves_mirrors(self):
        self.assertEqual(self.plan(row(week="2026-11-27", column="2026-12-04", year="2026-12-04", memo="2026-12-04")),
                         [Change("i", set=(("주간", "2026-11-27"), ("연간", "2026-11-27")), memo="2026-11-27")])

    def test_cards_outside_every_window_left_alone(self):
        self.assertEqual(self.plan(row(week="2025-10-03"), row()), [])

    def test_in_line_needs_nothing(self):
        self.assertEqual(self.plan(row(week="2026-12-04", column="2026-12-04", year="2026-12-04",
                                       memo="2026-12-04")), [])


class ArchiveTest(unittest.TestCase):
    def test_halves_cover_the_year_newest_first(self):
        first, second = half_weeks(2026, "상반기", closed), half_weeks(2026, "하반기", closed)
        self.assertEqual((first[0].key, first[-1].key, len(first)), ("2026-06-26", "2026-01-02", 26))
        self.assertEqual((second[0].key, second[-1].key, len(second)), ("2026-12-25", "2026-07-03", 26))
        self.assertEqual(second[0].label, "2026-12-24")

    def test_new_year_week_reported_in_december_stays_with_the_old_year(self):
        new_year_off = lambda d: closed(d) or d == date(2027, 1, 1)
        second = half_weeks(2026, "하반기", new_year_off)
        self.assertEqual((second[0].key, second[0].label, len(second)), ("2027-01-01", "2026-12-31", 27))
        self.assertEqual(half_weeks(2027, "상반기", new_year_off)[-1].key, "2027-01-08")

    def test_every_week_in_exactly_one_half(self):
        weeks = [w.key for y in (2026, 2027, 2028) for h in ("상반기", "하반기") for w in half_weeks(y, h, closed)]
        self.assertEqual(len(weeks), len(set(weeks)))
        days = sorted(date.fromisoformat(k) for k in weeks)
        self.assertTrue(all(b - a == timedelta(weeks=1) for a, b in zip(days, days[1:])))

    def test_last_finished_half(self):
        self.assertEqual(last_finished_half(kst(2026, 12, 1, 9)), (2026, "상반기"))
        self.assertEqual(last_finished_half(kst(2027, 1, 1, 0, 1)), (2026, "하반기"))

    def test_year_filter_follows_report_days(self):
        new_year_off = lambda d: closed(d) or d == date(2027, 1, 1)
        self.assertEqual(year_filter(2026, "주차", new_year_off), '주차:"2026-01-02".."2027-01-01"')
        self.assertEqual(year_filter(2027, "주차", new_year_off), '주차:"2027-01-08".."2027-12-31"')


if __name__ == "__main__":
    unittest.main()
