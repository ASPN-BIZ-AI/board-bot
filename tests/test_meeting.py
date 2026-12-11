import unittest
from datetime import date, datetime, timedelta, timezone

from boardbot.meeting import (Action, Card, Op, _check_weeks, delete_guard, end_for, label, plan,
                              reconcile, week_for)

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=KST)  # Thursday
SETTLE = timedelta(minutes=2)
PEOPLE = {"bob-gh": "밥", "amy-gh": "에이미", "cat-gh": "캣"}
ORDER = ["에이미", "밥", "캣"]
THIS = date(2026, 12, 7)
NEXT = date(2026, 12, 14)
OLD = NOW - timedelta(minutes=10)


def card(item="o", creator="bob-gh", updated=OLD, title="회의", assignees=(), **values):
    names = {"person": "이름", "week": "주차", "weekday": "요일", "start": "시작", "end": "종료",
             "place": "위치", "day": "날짜", "attendees": "참석", "source": "원본", "team": "팀"}
    return Card(item=item, creator=creator, updated=updated, title=title, content="d-" + item,
                assignees=tuple(assignees), values={names[k]: v for k, v in values.items()})


def changes(c, now=NOW):
    return {ch.field: ch.value for ch in plan(c, people=PEOPLE, now=now, settle=SETTLE)}


TEAMS = {"밥": "BPA", "에이미": "AAA", "캣": "SAA"}


def run(*cards, now=NOW, teams=None):
    return reconcile(list(cards), people=PEOPLE, order=ORDER, now=now, settle=SETTLE, teams=teams)


def by_op(actions, op):
    return [a for a in actions if a.op is op]


FULL = dict(person="밥", week=THIS, weekday="금", day="12/11 (금)", start="14:00", end="~15:00", place="본사")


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
        self.assertEqual(changes(card(person="에이미", week=NEXT, weekday="화", day="12/15 (화)")), {})

    def test_label_follows_a_moved_card(self):
        self.assertEqual(changes(card(person="밥", week=THIS, weekday="수", day="12/10 (목)")),
                         {"날짜": "12/9 (수)"})

    def test_week_waits_for_the_card_to_settle(self):
        self.assertEqual(changes(card(person="밥", weekday="금", updated=NOW - timedelta(seconds=30))), {})

    def test_unknown_creator_left_alone(self):
        self.assertNotIn("이름", changes(card(creator="stranger", weekday="금")))

    def test_end_filled_from_start_but_kept_when_set(self):
        self.assertEqual(changes(card(**{**FULL, "end": None})), {"종료": "~15:00"})
        self.assertEqual(changes(card(**{**FULL, "end": "~14:30"})), {})


class CopiesTest(unittest.TestCase):
    def test_single_attendee_needs_nothing(self):
        self.assertEqual(run(card(**FULL)), [])

    def test_assignees_get_copies_and_everyone_is_listed(self):
        actions = run(card(assignees=("cat-gh", "amy-gh", "bob-gh"), **FULL))
        sets = by_op(actions, Op.SET)
        self.assertEqual(len(sets), 1)
        self.assertEqual({c.field: c.value for c in sets[0].changes}, {"참석": "에이미·밥·캣"})
        created = by_op(actions, Op.CREATE)
        self.assertEqual(len(created), 2)
        values = [{c.field: c.value for c in a.changes} for a in created]
        self.assertEqual({v["이름"] for v in values}, {"에이미", "캣"})
        for v in values:
            self.assertEqual(v["원본"], "o")
            self.assertEqual((v["주차"], v["요일"], v["시작"], v["위치"], v["참석"]),
                             (THIS, "금", "14:00", "본사", "에이미·밥·캣"))
        self.assertTrue(all(a.title == "회의" for a in created))

    def test_copies_wait_until_the_original_settles(self):
        actions = run(card(assignees=("cat-gh",), updated=NOW - timedelta(seconds=30), **FULL))
        self.assertEqual(by_op(actions, Op.CREATE), [])

    def test_copy_follows_the_original(self):
        original = card(assignees=("cat-gh",), title="킥오프", **{**FULL, "attendees": "밥·캣", "start": "15:00",
                                                                     "end": "~16:00"})
        copy = card(item="c", creator="bob-gh", title="회의", **{**FULL, "person": "캣", "source": "o",
                                                               "attendees": "밥·캣"})
        actions = run(original, copy)
        sets = by_op(actions, Op.SET)
        self.assertEqual(len(sets), 1)
        self.assertEqual(sets[0].item, "c")
        self.assertEqual({c.field: c.value for c in sets[0].changes}, {"시작": "15:00", "종료": "~16:00"})
        self.assertEqual([(a.content, a.title) for a in by_op(actions, Op.TITLE)], [("d-c", "킥오프")])

    def test_cleared_field_is_cleared_on_the_copy(self):
        original = card(assignees=("cat-gh",), **{**FULL, "place": None, "attendees": "밥·캣"})
        copy = card(item="c", **{**FULL, "person": "캣", "source": "o", "attendees": "밥·캣"})
        sets = by_op(run(original, copy), Op.SET)
        self.assertEqual([(c.field, c.value) for c in sets[0].changes], [("위치", None)])

    def test_removed_attendee_loses_the_copy_and_list_clears(self):
        original = card(**{**FULL, "attendees": "밥·캣"})
        copy = card(item="c", **{**FULL, "person": "캣", "source": "o", "attendees": "밥·캣"})
        actions = run(original, copy)
        self.assertEqual([a.item for a in by_op(actions, Op.DELETE)], ["c"])
        self.assertEqual([(c.field, c.value) for c in by_op(actions, Op.SET)[0].changes], [("참석", None)])

    def test_deleted_original_removes_copies(self):
        copy = card(item="c", **{**FULL, "person": "캣", "source": "gone"})
        self.assertEqual([a.item for a in by_op(run(copy), Op.DELETE)], ["c"])

    def test_duplicate_copy_removed(self):
        original = card(assignees=("cat-gh",), **{**FULL, "attendees": "밥·캣"})
        a = card(item="c1", **{**FULL, "person": "캣", "source": "o", "attendees": "밥·캣"})
        b = card(item="c2", **{**FULL, "person": "캣", "source": "o", "attendees": "밥·캣"})
        actions = run(original, a, b)
        self.assertEqual([x.item for x in by_op(actions, Op.DELETE)], ["c2"])
        self.assertEqual(by_op(actions, Op.CREATE), [])

    def test_copies_are_not_filled_or_copied_again(self):
        original = card(assignees=("cat-gh",), **{**FULL, "attendees": "밥·캣"})
        copy = card(item="c", creator="amy-gh", assignees=("amy-gh",),
                    **{**FULL, "person": "캣", "source": "o", "attendees": "밥·캣"})
        self.assertEqual(run(original, copy), [])

    def test_new_card_filled_and_copied_in_one_pass(self):
        actions = run(card(assignees=("amy-gh",), weekday="금", start="10:00"))
        fills = {c.field: c.value for c in by_op(actions, Op.SET)[0].changes}
        self.assertEqual(fills["이름"], "밥")
        self.assertEqual(fills["참석"], "에이미·밥")
        created = {c.field: c.value for c in by_op(actions, Op.CREATE)[0].changes}
        self.assertEqual((created["이름"], created["주차"], created["종료"], created["날짜"]),
                         ("에이미", THIS, "~11:00", "12/11 (금)"))

    def test_team_follows_each_cards_person(self):
        original = card(assignees=("cat-gh",), **{**FULL, "attendees": "밥·캣"})
        copy = card(item="c", **{**FULL, "person": "캣", "source": "o", "attendees": "밥·캣", "team": "BPA"})
        actions = run(original, copy, teams=TEAMS)
        sets = {a.item: {c.field: c.value for c in a.changes} for a in by_op(actions, Op.SET)}
        self.assertEqual(sets, {"o": {"팀": "BPA"}, "c": {"팀": "SAA"}})

    def test_new_copy_gets_its_own_team(self):
        actions = run(card(assignees=("amy-gh",), **{**FULL, "team": "BPA"}), teams=TEAMS)
        created = {c.field: c.value for c in by_op(actions, Op.CREATE)[0].changes}
        self.assertEqual((created["이름"], created["팀"]), ("에이미", "AAA"))

    def test_delete_guard(self):
        many = [Action(Op.DELETE, item=str(i)) for i in range(30)]
        self.assertFalse(delete_guard(many, 40))
        self.assertTrue(delete_guard(many, 100))
        self.assertTrue(delete_guard(many[:20], 20))


class WeeksNoticeTest(unittest.TestCase):
    def test_notice_when_running_out(self):
        sent = []
        _check_weeks({THIS + timedelta(weeks=k): str(k) for k in range(5)}, NOW, lambda t, b: sent.append(b))
        self.assertEqual(len(sent), 1)
        self.assertIn("5주", sent[0])

    def test_quiet_with_enough_weeks(self):
        sent = []
        _check_weeks({THIS + timedelta(weeks=k): str(k) for k in range(20)}, NOW, lambda t, b: sent.append(b))
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
