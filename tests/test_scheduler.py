import unittest
from datetime import datetime, timezone

from boardbot.config import Member, Settings
from boardbot.schedule import Row, ScheduleFields
from boardbot.scheduler import sync_schedule

F = ScheduleFields()
NOW = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)


class FakeBoard:
    """Records writes; serves a fixed set of rows."""

    def __init__(self, rows):
        self._rows = rows
        self.calls = []
        self.field_names = [F.owner, F.start, F.end, F.task, F.effort, F.days, F.imported, "alice 2026"]

    def rows(self, names):
        return iter(self._rows)

    options_list = [("2.4 AI · tool", None), ("7.2 사내 · 기타", None)]

    def options(self, name):
        return self.options_list

    def add_draft(self, title, body="", assignees=frozenset()):
        self.calls.append(("add_draft", title, tuple(sorted(assignees))))
        return "bar-item", "bar-draft"

    def create_issue(self, repository, title, body="", assignees=frozenset()):
        self.calls.append(("create_issue", repository, title, tuple(sorted(assignees))))
        return "bar-item", "bar-issue"

    def update_draft(self, draft_id, **kwargs):
        self.calls.append(("update_draft", draft_id))

    def option_value(self, field, option):
        return {"singleSelectOptionId": option}

    def __getattr__(self, name):  # set_date, set_number, set_text, set_single_select, delete_item
        return lambda *args: self.calls.append((name,) + args)


def settings():
    return Settings(token="t", organization="o", project_number=1,
                    members={"alice": Member("alice", "alice-gh", "AI", "repo")})


class SyncScheduleTest(unittest.TestCase):
    def test_applies_dates_then_creates_bar(self):
        card = Row("card", "[AI] tool", None, {F.owner: "alice", "alice 2026": "2026-11-27",
                                               F.effort: "1일 · 20%", F.task: "2.4 AI · tool"},
                   "issue", kind="ISSUE", closed=True)
        board = FakeBoard([card])
        report = sync_schedule(board, settings(), now=NOW, dry_run=False)
        names = [call[0] for call in board.calls]
        self.assertEqual(report.failed, 0)
        self.assertIn(("set_issue_dates", "issue", {F.start: "2026-11-23", F.end: "2026-11-23"}), board.calls)
        self.assertIn("set_values", names)
        self.assertIn(("add_draft", "[AI] tool", ("alice-gh",)), board.calls)
        self.assertEqual(report.bars, 1)

    def test_dry_run_writes_nothing(self):
        card = Row("card", "x", None, {F.owner: "alice", "alice 2026": "2026-11-27"})
        board = FakeBoard([card])
        sync_schedule(board, settings(), now=NOW, dry_run=True)
        self.assertEqual(board.calls, [])


class RematchTest(unittest.TestCase):
    def card(self, id_, title, **extra):
        return Row(id_, title, None, {F.owner: "alice", "alice 2026": "2026-11-27", F.task: "7.2 사내 · 기타",
                                      F.effort: "1일", F.start: "2026-11-23", F.end: "2026-11-23", F.days: 1.0,
                                      **extra})

    def task_writes(self, board):
        return [c for c in board.calls if c[0] == "set_single_select" and c[2] == F.task]

    def test_parked_card_moves_to_a_task_added_later(self):
        board = FakeBoard([self.card("c1", "tool 점검"), self.card("c2", "잡담")])
        report = sync_schedule(board, settings(), now=NOW, dry_run=False)
        self.assertIn(("set_single_select", "c1", F.task, "2.4 AI · tool"), board.calls)
        self.assertEqual(len(self.task_writes(board)), 1)
        self.assertIn("rematched 1", report.sources)

    def test_imported_cards_keep_their_task(self):
        board = FakeBoard([self.card("c1", "tool 점검", **{F.imported: "notion-1"})])
        sync_schedule(board, settings(), now=NOW, dry_run=False)
        self.assertEqual(self.task_writes(board), [])


class BarIssueTest(unittest.TestCase):
    def card(self):
        return Row("card", "[AI] tool", None, {F.owner: "alice", "alice 2026": "2026-11-27", F.effort: "1일",
                                               F.task: "2.4 AI · tool", F.start: "2026-11-23", F.end: "2026-11-23",
                                               F.days: 1.0}, "issue", kind="ISSUE", closed=True)

    def test_new_bar_is_an_issue_in_the_bars_repository(self):
        board = FakeBoard([self.card()])
        s = settings()
        s = type(s)(**{**s.__dict__, "bars_repository": "bars"})
        sync_schedule(board, s, now=NOW, dry_run=False)
        self.assertIn(("create_issue", "bars", "[AI] tool", ("alice-gh",)), board.calls)
        self.assertIn(("set_issue_dates", "bar-issue", {F.start: "2026-11-23", F.end: "2026-11-23"}), board.calls)

    def test_finished_bar_issue_is_closed_and_removed(self):
        bar = Row("bar", "old", None, {F.imported: "wbs:00000000000000aa:00000000", F.owner: "alice"},
                  "bar-issue", kind="ISSUE", closed=False, repository="bars")
        s = settings()
        board = FakeBoard([self.card(), bar])
        sync_schedule(board, type(s)(**{**s.__dict__, "bars_repository": "bars"}), now=NOW, dry_run=False)
        self.assertIn(("close_issue", "bar-issue"), board.calls)
        self.assertIn(("delete_item", "bar"), board.calls)

    def test_marked_issue_outside_bars_repository_is_not_closed(self):
        stray = Row("bar", "old", None, {F.imported: "wbs:00000000000000aa:00000000", F.owner: "alice"},
                    "other-issue", kind="ISSUE", closed=False, repository="team-a")
        s = settings()
        board = FakeBoard([self.card(), stray])
        sync_schedule(board, type(s)(**{**s.__dict__, "bars_repository": "bars"}), now=NOW, dry_run=False)
        self.assertNotIn(("close_issue", "other-issue"), board.calls)


class SafetyTest(unittest.TestCase):
    def test_mass_delete_is_refused(self):
        bars = [Row(f"bar{i}", "x", None, {F.imported: f"wbs:{i:016x}:00000000", F.owner: "alice"}, "d")
                for i in range(60)]
        board = FakeBoard(bars)
        report = sync_schedule(board, settings(), now=NOW, dry_run=False)
        self.assertEqual([c for c in board.calls if c[0] == "delete_item"], [])
        self.assertEqual(report.failed, 1)

    def test_half_made_bar_is_removed(self):
        card = Row("card", "[AI] tool", None, {F.owner: "alice", "alice 2026": "2026-11-27",
                                               F.effort: "1일 · 20%", F.task: "2.4 AI · tool",
                                               F.start: "2026-11-23", F.end: "2026-11-23", F.days: 1.0})
        board = FakeBoard([card])

        def broken_set_text(*args):
            raise RuntimeError("boom")
        board.set_text = broken_set_text
        with self.assertRaises(RuntimeError):
            sync_schedule(board, settings(), now=NOW, dry_run=False)
        self.assertIn(("delete_item", "bar-item"), board.calls)


if __name__ == "__main__":
    unittest.main()
