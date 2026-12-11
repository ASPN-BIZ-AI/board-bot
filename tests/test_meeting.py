import unittest
from datetime import date, datetime, timedelta, timezone

from boardbot.meeting import Card, Change, _check_weeks, end_for, label, plan, week_for

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=KST)  # Thursday
SETTLE = timedelta(minutes=2)
PEOPLE = {"bob-gh": "밥"}
THIS = date(2026, 12, 7)
NEXT = date(2026, 12, 14)


def card(**kw):
    base = dict(item="i", creator="bob-gh", updated=NOW - timedelta(minutes=10))
    base.update(kw)
    return Card(**base)


def changes(c, now=NOW):
    return {ch.field: ch.value for ch in plan(c, people=PEOPLE, now=now, settle=SETTLE)}


class HelpersTest(unittest.TestCase):
    def test_week_for_upcoming_and_past_days(self):
        today = NOW.date()
        self.assertEqual(week_for("목", today), THIS)
        self.assertEqual(week_for("금", today), THIS)
        self.assertEqual(week_for("수", today), NEXT)
        self.assertIsNone(week_for("x", today))

    def test_weekend_rolls_over(self):
        self.assertEqual(week_for("월", date(2026, 12, 12)), NEXT)

    def test_label(self):
        self.assertEqual(label(THIS, "목"), "12/10 (목)")
        self.assertEqual(label(date(2026, 12, 28), "금"), "1/1 (금)")

    def test_end_for(self):
        self.assertEqual(end_for("10:00"), "~11:00")
        self.assertEqual(end_for("19:30"), "~20:30")
        self.assertIsNone(end_for("soon"))


class PlanTest(unittest.TestCase):
    def test_new_card_in_weekday_column(self):
        self.assertEqual(changes(card(weekday="금")), {"이름": "밥", "주차": THIS, "날짜": "12/11 (금)"})

    def test_person_and_week_set_by_hand_are_kept(self):
        got = changes(card(person="앨리스", week=NEXT, weekday="화", day="12/15 (화)"))
        self.assertEqual(got, {})

    def test_label_follows_a_moved_card(self):
        got = changes(card(person="밥", week=THIS, weekday="수", day="12/10 (목)"))
        self.assertEqual(got, {"날짜": "12/9 (수)"})

    def test_week_waits_for_the_card_to_settle(self):
        got = changes(card(person="밥", weekday="금", updated=NOW - timedelta(seconds=30)))
        self.assertEqual(got, {})

    def test_unknown_creator_left_alone(self):
        self.assertNotIn("이름", changes(card(creator="stranger", weekday="금")))

    def test_end_filled_from_start(self):
        got = changes(card(person="밥", week=THIS, weekday="금", day="12/11 (금)", start="14:00"))
        self.assertEqual(got, {"종료": "~15:00"})

    def test_end_set_by_hand_kept(self):
        got = changes(card(person="밥", week=THIS, weekday="금", day="12/11 (금)", start="14:00", end="~14:30"))
        self.assertEqual(got, {})

    def test_no_weekday_no_week(self):
        self.assertEqual(changes(card(person="밥")), {})


class WeeksNoticeTest(unittest.TestCase):
    def test_notice_when_running_out(self):
        sent = []
        weeks = {THIS + timedelta(weeks=k): str(k) for k in range(5)}
        _check_weeks(weeks, NOW, lambda title, body: sent.append(body))
        self.assertEqual(len(sent), 1)
        self.assertIn("5주", sent[0])

    def test_quiet_with_enough_weeks(self):
        sent = []
        weeks = {THIS + timedelta(weeks=k): str(k) for k in range(20)}
        _check_weeks(weeks, NOW, lambda title, body: sent.append(body))
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
