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

    def options(self, name):
        return [("2.4 AI · tool", None)]

    def add_draft(self, title, body="", assignees=frozenset()):
        self.calls.append(("add_draft", title, tuple(sorted(assignees))))
        return "bar-item", "bar-draft"

    def update_draft(self, draft_id, **kwargs):
        self.calls.append(("update_draft", draft_id))

    def __getattr__(self, name):  # set_date, set_number, set_text, set_single_select, delete_item
        return lambda *args: self.calls.append((name,) + args)


def settings():
    return Settings(token="t", organization="o", project_number=1,
                    members={"alice": Member("alice", "alice-gh", "AI", "repo")})


class SyncScheduleTest(unittest.TestCase):
    def test_applies_dates_then_creates_bar(self):
        card = Row("card", "[AI] tool", None, {F.owner: "alice", "alice 2026": "2026-11-27",
                                               F.effort: "1일 · 20%", F.task: "2.4 AI · tool"})
        board = FakeBoard([card])
        report = sync_schedule(board, settings(), now=NOW, dry_run=False)
        names = [call[0] for call in board.calls]
        self.assertEqual(report.failed, 0)
        self.assertIn("set_date", names)
        self.assertIn(("add_draft", "[AI] tool", ("alice-gh",)), board.calls)
        self.assertEqual(report.bars, 1)

    def test_dry_run_writes_nothing(self):
        card = Row("card", "x", None, {F.owner: "alice", "alice 2026": "2026-11-27"})
        board = FakeBoard([card])
        sync_schedule(board, settings(), now=NOW, dry_run=True)
        self.assertEqual(board.calls, [])


if __name__ == "__main__":
    unittest.main()
