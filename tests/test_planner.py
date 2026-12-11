import unittest
from datetime import datetime, timedelta, timezone

from boardbot.board import DRAFT, ISSUE, Item
from boardbot.config import Fields, Member
from boardbot.planner import Kind, build_plan, resolve_owner

NOW = datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc)
FIELDS = Fields()
MEMBERS = {
    "alice": Member("alice", "alice-gh", "AI", "team-a"),
    "bob": Member("bob", "bob-gh", "RPA", "team-b"),
}
FIELD_NAMES = ["Title", FIELDS.owner, FIELDS.team, FIELDS.imported, "alice 2026", "bob 2026"]


def item(kind=DRAFT, *, minutes_ago=10, assignees=(), **values):
    return Item(
        id=f"item-{len(values)}-{kind}",
        kind=kind,
        content_id="content",
        updated_at=NOW - timedelta(minutes=minutes_ago),
        assignees=frozenset(assignees),
        values=values,
    )


def plan_for(*items):
    return build_plan(items, MEMBERS, fields=FIELDS, field_names=FIELD_NAMES,
                      now=NOW, settle=timedelta(minutes=2))


class ResolveOwnerTest(unittest.TestCase):
    def test_owner_field_takes_precedence(self):
        card = item(**{FIELDS.owner: "bob", "alice 2026": "W48"})
        self.assertEqual(resolve_owner(card, FIELDS, ["alice 2026"]), "bob")

    def test_falls_back_to_lane(self):
        card = item(**{"alice 2026": "W48"})
        self.assertEqual(resolve_owner(card, FIELDS, ["alice 2026", "bob 2026"]), "alice")

    def test_unknown_when_nothing_set(self):
        self.assertIsNone(resolve_owner(item(), FIELDS, ["alice 2026"]))


class BuildPlanTest(unittest.TestCase):
    def test_new_draft_is_converted_and_fields_filled(self):
        plan = plan_for(item(**{"alice 2026": "W48"}))
        [action] = plan.actions
        self.assertIs(action.kind, Kind.CONVERT)
        self.assertEqual(action.member.repository, "team-a")
        self.assertTrue(action.fill_owner)
        self.assertTrue(action.fill_team)

    def test_existing_fields_are_not_overwritten(self):
        plan = plan_for(item(**{FIELDS.owner: "bob", FIELDS.team: "RPA"}))
        [action] = plan.actions
        self.assertFalse(action.fill_owner)
        self.assertFalse(action.fill_team)

    def test_recently_edited_draft_waits(self):
        plan = plan_for(item(minutes_ago=1, **{FIELDS.owner: "alice"}))
        self.assertEqual(plan.actions, [])
        self.assertEqual(plan.settling, 1)

    def test_recently_created_draft_gets_its_owner_right_away(self):
        card = Item(id="new", kind=DRAFT, content_id="content", creator="bob-gh",
                    updated_at=NOW - timedelta(minutes=1), assignees=frozenset(), values={})
        plan = plan_for(card)
        [action] = plan.actions
        self.assertEqual((action.kind, action.member.name, action.fill_owner), (Kind.OWNER, "bob", True))
        self.assertEqual(plan.settling, 1)

    def test_draft_by_someone_off_the_roster_gets_no_owner(self):
        card = Item(id="new", kind=DRAFT, content_id="content", creator="stranger",
                    updated_at=NOW - timedelta(minutes=1), assignees=frozenset(), values={})
        self.assertEqual(plan_for(card).actions, [])

    def test_imported_issue_is_left_alone(self):
        plan = plan_for(item(ISSUE, **{FIELDS.owner: "alice", FIELDS.imported: "notion-1"}))
        self.assertEqual(plan.actions, [])

    def test_imported_draft_from_a_past_week_becomes_a_closed_issue(self):
        card = item(**{FIELDS.owner: "alice", FIELDS.imported: "notion-1", "alice 2026": "2026-11-20"})
        [action] = plan_for(card).actions
        self.assertEqual((action.kind, action.repository, action.close), (Kind.CONVERT, "team-a", True))

    def test_card_of_the_current_week_stays_open(self):
        card = item(**{FIELDS.owner: "alice", FIELDS.week: "2026-11-27"})
        [action] = plan_for(card).actions
        self.assertFalse(action.close)

    def test_owner_from_draft_creator(self):
        card = Item(id="x", kind=DRAFT, content_id="c", updated_at=NOW - timedelta(minutes=10),
                    assignees=frozenset(), values={FIELDS.week: "2026-11-27"}, creator="bob-gh")
        [action] = plan_for(card).actions
        self.assertEqual((action.member.name, action.fill_owner), ("bob", True))

    def test_bar_draft_moves_to_bars_repository(self):
        bar = item(**{FIELDS.owner: "alice", FIELDS.imported: "wbs:0123456789abcdef:00000000"})
        self.assertEqual(plan_for(bar).actions, [])
        plan = build_plan([bar], MEMBERS, fields=FIELDS, field_names=FIELD_NAMES, now=NOW,
                          settle=timedelta(minutes=2), bars_repository="bars")
        [action] = plan.actions
        self.assertEqual((action.member, action.repository, action.close), (None, "bars", False))

    def test_unlisted_people_are_left_alone(self):
        plan = plan_for(item(**{FIELDS.owner: "carol"}))
        self.assertEqual(plan.actions, [])

    def test_unassigned_issue_gets_assignee(self):
        plan = plan_for(item(ISSUE, **{FIELDS.owner: "bob"}))
        [action] = plan.actions
        self.assertIs(action.kind, Kind.ASSIGN)
        self.assertEqual(action.member.login, "bob-gh")

    def test_assigned_issue_is_untouched(self):
        plan = plan_for(item(ISSUE, assignees=["bob-gh"], **{FIELDS.owner: "bob"}))
        self.assertEqual(plan.actions, [])



def issue(*, author="bob-gh", repository="inbox", owner="org", assignees=(), **values):
    return Item(id="issue", kind=ISSUE, content_id="issue-content",
                updated_at=NOW - timedelta(minutes=10), assignees=frozenset(assignees),
                values=values, author=author, repository=repository, repository_owner=owner)


def claim_plan(card, **kwargs):
    kwargs.setdefault("inbox_repositories", ("inbox",))
    return build_plan([card], MEMBERS, fields=FIELDS, field_names=FIELD_NAMES, now=NOW,
                      settle=timedelta(minutes=2), organization="org", **kwargs)


class ClaimIssueTest(unittest.TestCase):
    """Weekly cards made with "create issue" (e.g. in the shared repository) instead of as drafts."""

    def test_weekly_issue_without_owner_goes_to_its_authors_team(self):
        [action] = claim_plan(issue(**{FIELDS.week: "2026-11-27"})).actions
        self.assertEqual((action.kind, action.member.name, action.repository), (Kind.CLAIM, "bob", "team-b"))
        self.assertTrue(action.fill_owner)
        self.assertTrue(action.fill_team)

    def test_issue_already_in_its_team_repository_stays(self):
        [action] = claim_plan(issue(repository="team-b", **{FIELDS.week: "2026-11-27"})).actions
        self.assertEqual((action.kind, action.repository), (Kind.CLAIM, ""))

    def test_existing_team_is_kept(self):
        [action] = plan_for(issue(**{FIELDS.week: "2026-11-27", FIELDS.team: "AI"})).actions
        self.assertFalse(action.fill_team)

    def test_issue_without_week_is_left_alone(self):
        # Backlog issues in a repository are not weekly cards.
        self.assertEqual(plan_for(issue()).actions, [])

    def test_author_off_the_roster_is_left_alone(self):
        self.assertEqual(plan_for(issue(author="stranger", **{FIELDS.week: "2026-11-27"})).actions, [])

    def test_issue_with_owner_is_not_claimed(self):
        card = issue(assignees=["bob-gh"], **{FIELDS.week: "2026-11-27", FIELDS.owner: "alice"})
        self.assertEqual(plan_for(card).actions, [])

    def test_imported_issue_is_not_claimed(self):
        card = issue(**{FIELDS.week: "2026-11-27", FIELDS.imported: "notion-1"})
        self.assertEqual(plan_for(card).actions, [])

    def test_bar_repository_is_never_left(self):
        card = issue(repository="bars", **{FIELDS.week: "2026-11-27"})
        [action] = claim_plan(card, bars_repository="bars").actions
        self.assertEqual(action.repository, "")

    def test_wrong_team_repository_stays_unless_listed(self):
        card = issue(repository="team-a", **{FIELDS.week: "2026-11-27"})
        [action] = claim_plan(card).actions
        self.assertEqual(action.repository, "")
        [action] = claim_plan(card, inbox_repositories=("team-a",)).actions
        self.assertEqual(action.repository, "team-b")

    def test_unlisted_repository_is_not_moved_but_fields_are_filled(self):
        [action] = claim_plan(issue(repository="secret", **{FIELDS.week: "2026-11-27"})).actions
        self.assertEqual((action.kind, action.repository, action.fill_owner), (Kind.CLAIM, "", True))

    def test_repository_of_another_organisation_is_not_moved(self):
        [action] = claim_plan(issue(owner="elsewhere", **{FIELDS.week: "2026-11-27"})).actions
        self.assertEqual(action.repository, "")

    def test_nothing_moves_without_the_organisation(self):
        [action] = plan_for(issue(**{FIELDS.week: "2026-11-27"})).actions
        self.assertEqual(action.repository, "")


if __name__ == "__main__":
    unittest.main()
