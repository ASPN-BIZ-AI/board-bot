import unittest
from datetime import datetime, timezone

from boardbot.rollup import MARKER, normalise, plan_rollups
from boardbot.schedule import Row, ScheduleFields

F = ScheduleFields()
NOW = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)
LANES = ["alice 2026"]


def card(week, title="AI tool", task="2.4 AI · tool", effort="1일 · 20%", owner="alice", ident=None):
    return Row(ident or f"c-{week}-{title}", title, None,
               {F.owner: owner, "alice 2026": week, F.task: task, F.effort: effort})


def plan(*rows):
    return plan_rollups(list(rows), lanes=LANES, fields=F, now=NOW)


class RollupTest(unittest.TestCase):
    def test_consecutive_weeks_become_one_bar(self):
        result = plan(card("2026-11-06"), card("2026-11-13"), card("2026-11-20", effort="2일 · 40%"))
        self.assertEqual(len(result.create), 1)
        bar = result.create[0]
        self.assertEqual((bar.start, bar.end, bar.owner, bar.task),
                         ("2026-11-02", "2026-11-17", "alice", "2.4 AI · tool"))
        self.assertTrue(bar.key.startswith(MARKER))

    def test_long_pause_splits_the_bar(self):
        result = plan(card("2026-09-04"), card("2026-11-20"))
        self.assertEqual(len(result.create), 2)

    def test_title_case_and_spacing_are_ignored(self):
        result = plan(card("2026-11-13", "AI  tool"), card("2026-11-20", "ai tool"))
        self.assertEqual(len(result.create), 1)
        self.assertEqual(result.create[0].title, "ai tool")  # latest wording is shown

    def test_other_authors_are_separate(self):
        self.assertEqual(len(plan(card("2026-11-20"), card("2026-11-20", owner="bob")).create), 2)

    def test_old_cards_are_ignored(self):
        self.assertEqual(plan(card("2026-01-09")).create, [])

    def test_existing_bar_is_stretched_not_recreated(self):
        first = plan(card("2026-11-13")).create[0]
        bar = Row("bar", first.title, None, {F.imported: first.marker, F.owner: "alice", F.task: first.task,
                                             F.start: first.start, F.end: first.end}, "draft")
        result = plan(bar, card("2026-11-13"), card("2026-11-20"))
        self.assertEqual(result.create, [])
        [(row, changes)] = result.update
        self.assertEqual(changes[F.end], "2026-11-16")
        self.assertIn("주간 카드 2장", changes["body"])
        self.assertTrue(changes[F.imported].startswith(first.key + ":"))

    def test_unchanged_bar_is_left_alone(self):
        first = plan(card("2026-11-13")).create[0]
        bar = Row("bar", first.title, None, {F.imported: first.marker, F.owner: "alice", F.task: first.task,
                                             F.start: first.start, F.end: first.end}, "draft")
        self.assertEqual(len(plan(bar, card("2026-11-13"))), 0)

    def test_body_lists_weeks_newest_first(self):
        body = plan(card("2026-11-13"), card("2026-11-20", effort="2일 · 40%")).create[0].body
        self.assertIn("**alice** · 주간 카드 2장 · 소요 3일", body)
        self.assertLess(body.index("2026-11-20 주 · 2일"), body.index("2026-11-13 주 · 1일"))

    def test_orphan_bar_is_removed(self):
        bar = Row("bar", "gone", None, {F.imported: MARKER + "0" * 16, F.owner: "alice"}, "draft")
        self.assertEqual(plan(bar).delete, [bar])

    def test_bars_are_never_folded_into_bars(self):
        bar = Row("bar", "AI tool", None, {F.imported: MARKER + "x", F.owner: "alice", "alice 2026": "2026-11-20"})
        result = plan(bar)
        self.assertEqual((result.create, result.delete), ([], [bar]))

    def test_normalise_uses_first_line(self):
        self.assertEqual(normalise("  Foo   Bar \nsecond"), "foo bar")


if __name__ == "__main__":
    unittest.main()
