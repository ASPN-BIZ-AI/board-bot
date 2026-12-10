import unittest
from datetime import timedelta

from boardbot.board import ISSUE, Item
from boardbot.config import Member, Settings
from boardbot.planner import Action, Kind, Plan
from boardbot.sync import Synchronizer

BOB = Member("bob", "bob-gh", "RPA", "team-b")


class FakeBoard:
    def __init__(self):
        self.calls = []

    def option_id(self, field, option):
        return "opt"

    def set_single_select(self, item_id, field, option):
        self.calls.append(("set", field, option))

    def add_assignees(self, content_id, logins):
        self.calls.append(("assign", tuple(sorted(logins))))

    def transfer_issue(self, issue_id, repository):
        self.calls.append(("transfer", repository))


def run(action):
    board = FakeBoard()
    settings = Settings(token="t", organization="o", project_number=1, members={"bob": BOB})
    report = Synchronizer(board, settings, dry_run=False).run(Plan([action]))
    return board.calls, report


def card(assignees=()):
    return Item(id="item", kind=ISSUE, content_id="issue", updated_at=None,
                assignees=frozenset(assignees), author="bob-gh", repository="inbox")


class ClaimTest(unittest.TestCase):
    def test_fields_are_set_before_the_transfer(self):
        calls, report = run(Action(Kind.CLAIM, card(), BOB, fill_owner=True, fill_team=True,
                                   repository="team-b"))
        self.assertEqual(calls, [("set", "작성자", "bob"), ("set", "팀", "RPA"),
                                 ("assign", ("bob-gh",)), ("transfer", "team-b")])
        self.assertEqual(report.claimed, 1)

    def test_existing_assignees_and_repository_are_kept(self):
        calls, _ = run(Action(Kind.CLAIM, card(["carol-gh"]), BOB, fill_owner=True))
        self.assertEqual(calls, [("set", "작성자", "bob")])


if __name__ == "__main__":
    unittest.main()
