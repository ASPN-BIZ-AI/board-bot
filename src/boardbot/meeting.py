"""Meeting board upkeep.

The meeting board is a separate project with one card per meeting and person:
columns by weekday (``요일``), swimlanes by person (``이름``), filtered to a week
(``주차``). People add a card in a weekday column and fill in the start time,
end time and place. This module fills in what can be inferred:

* ``이름`` from the member who created the card;
* ``주차`` for cards that have a weekday but no week: this week, or next week when
  the weekday has already passed (only after the card has settled, so a week
  picked by hand is not raced);
* ``종료`` one hour after ``시작`` when left empty;
* ``날짜`` (text, bot owned) as ``12/17 (목)`` from the week and weekday;
* ``팀`` (bot owned) from the card's person, so a view can be sliced by team.

Only empty fields are filled; a value set by a person is kept. ``날짜`` follows
the card when it is moved to another day or week.

Meetings with several people: the assignees of a card are its other attendees.
The bot keeps one copy of the card in each attendee's lane. A copy carries the
original's item id in ``원본`` and mirrors its title, day, week, times and place;
it is created, updated and removed with the original. Every card of a meeting
with more than one attendee shows them all in ``참석``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Callable, Iterable, Mapping, Sequence

from .client import GitHubClient

log = logging.getLogger(__name__)

LOCAL = timezone(timedelta(hours=9))
WEEKDAYS = ("월", "화", "수", "목", "금", "토", "일")
DEFAULT_LENGTH = timedelta(hours=1)
SEPARATOR = "·"
# Raise a notice when fewer weeks than this are left in the week field.
WEEKS_WARNING = 8
WEEKS_NOTICE_TITLE = "[board-bot] 미팅 일정 보드 주차 연장 필요"
# Refuse to delete more copies than this share at once (minimum below): a sign of a partial read.
MAX_DELETE_SHARE = 0.5
MIN_DELETE_GUARD = 20


@dataclass(frozen=True)
class MeetingFields:
    person: str = "이름"
    week: str = "주차"
    weekday: str = "요일"
    start: str = "시작"
    end: str = "종료"
    place: str = "위치"
    day: str = "날짜"
    attendees: str = "참석"
    source: str = "원본"
    team: str = "팀"               # bot owned: the team of the card's person (from 이름 option descriptions)
    end_prefix: str = "~"          # end options read "~11:30" on the card

    def mirrored(self) -> tuple[str, ...]:
        """Fields a copy takes from its original (besides the title)."""
        return (self.weekday, self.week, self.start, self.end, self.place, self.day, self.attendees)


@dataclass(frozen=True)
class Card:
    item: str
    creator: str | None
    updated: datetime
    title: str = ""
    content: str | None = None     # draft issue id, for renaming copies
    assignees: tuple[str, ...] = ()
    values: Mapping[str, object] = field(default_factory=dict)  # field name -> option/text/week date

    def get(self, name: str):
        return self.values.get(name)

    def with_value(self, name: str, value) -> "Card":
        values = dict(self.values)
        values[name] = value
        return replace(self, values=values)


@dataclass(frozen=True)
class Change:
    field: str
    value: str | date | None       # option name, text, or week start date; None clears


class Op(Enum):
    SET = "set"          # set or clear a field on an item
    TITLE = "title"      # rename a copy
    CREATE = "create"    # new copy for an attendee
    DELETE = "delete"    # copy no longer needed


@dataclass(frozen=True)
class Action:
    op: Op
    item: str | None = None
    content: str | None = None
    title: str | None = None
    changes: tuple[Change, ...] = ()


@dataclass
class MeetingReport:
    updated: int = 0
    created: int = 0
    deleted: int = 0
    failed: int = 0
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "meeting board: skipped"
        return (f"meeting board: {self.updated} updated, {self.created} copies created, "
                f"{self.deleted} copies removed, {self.failed} failed")


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_for(weekday: str, today: date) -> date | None:
    """This week's Monday, or next week's when ``weekday`` is already past."""
    if weekday not in WEEKDAYS:
        return None
    this = monday(today)
    return this + timedelta(weeks=1) if WEEKDAYS.index(weekday) < today.weekday() else this


def label(week: date, weekday: str) -> str | None:
    if weekday not in WEEKDAYS:
        return None
    day = week + timedelta(days=WEEKDAYS.index(weekday))
    return f"{day.month}/{day.day} ({weekday})"


def end_for(start: str, prefix: str = MeetingFields.end_prefix) -> str | None:
    try:
        hours, minutes = (int(part) for part in start.split(":"))
    except ValueError:
        return None
    total = hours * 60 + minutes + int(DEFAULT_LENGTH.total_seconds() // 60)
    return f"{prefix}{total // 60:02d}:{total % 60:02d}"


def plan(card: Card, *, people: Mapping[str, str], now: datetime, settle: timedelta,
         fields: MeetingFields = MeetingFields()) -> list[Change]:
    """Fills for one original card. ``people`` maps GitHub login to the 이름 option."""
    changes: list[Change] = []
    if not card.get(fields.person) and card.creator in people:
        changes.append(Change(fields.person, people[card.creator]))

    week = card.get(fields.week)
    weekday = card.get(fields.weekday)
    if week is None and weekday and now - card.updated >= settle:
        week = week_for(weekday, now.astimezone(LOCAL).date())
        if week:
            changes.append(Change(fields.week, week))

    start = card.get(fields.start)
    if not card.get(fields.end) and start:
        end = end_for(start, fields.end_prefix)
        if end:
            changes.append(Change(fields.end, end))

    if week and weekday:
        text = label(week, weekday)
        if text and text != card.get(fields.day):
            changes.append(Change(fields.day, text))
    return changes


def attendees(card: Card, people: Mapping[str, str], order: Sequence[str],
              fields: MeetingFields = MeetingFields()) -> list[str]:
    """Everyone at the meeting, in 이름 option order: the card's person and its assignees."""
    names = {people[login] for login in card.assignees if login in people}
    if card.get(fields.person):
        names.add(card.get(fields.person))
    rank = {name: i for i, name in enumerate(order)}
    return sorted(names, key=lambda name: (rank.get(name, len(rank)), name))


def reconcile(cards: Sequence[Card], *, people: Mapping[str, str], order: Sequence[str],
              now: datetime, settle: timedelta, teams: Mapping[str, str] | None = None,
              fields: MeetingFields = MeetingFields()) -> list[Action]:
    """Actions for the whole board: fills on originals, then copies kept in step."""
    originals = {c.item: c for c in cards if not c.get(fields.source)}
    copies: dict[str, list[Card]] = {}
    for c in cards:
        if c.get(fields.source):
            copies.setdefault(c.get(fields.source), []).append(c)

    teams = teams or {}

    def team_change(card: Card) -> list[Change]:
        team = teams.get(card.get(fields.person))
        return [Change(fields.team, team)] if team and team != card.get(fields.team) else []

    actions: list[Action] = []
    for card in originals.values():
        changes = plan(card, people=people, now=now, settle=settle, fields=fields)
        for change in changes:
            card = card.with_value(change.field, change.value)
        everyone = attendees(card, people, order, fields)
        text = SEPARATOR.join(everyone) if len(everyone) > 1 else None
        if text != card.get(fields.attendees):
            changes.append(Change(fields.attendees, text))
            card = card.with_value(fields.attendees, text)
        changes += team_change(card)
        if changes:
            actions.append(Action(Op.SET, item=card.item, changes=tuple(changes)))
        originals[card.item] = card

        settled = now - card.updated >= settle
        mine = copies.pop(card.item, [])
        if not settled:
            continue
        wanted = [name for name in everyone if name != card.get(fields.person)]
        seen: set[str] = set()
        for copy in mine:
            name = copy.get(fields.person)
            if name not in wanted or name in seen:
                actions.append(Action(Op.DELETE, item=copy.item))
                continue
            seen.add(name)
            diff = tuple(Change(f, card.get(f)) for f in fields.mirrored() if copy.get(f) != card.get(f))
            diff += tuple(team_change(copy))
            if diff:
                actions.append(Action(Op.SET, item=copy.item, changes=diff))
            if copy.title != card.title and copy.content:
                actions.append(Action(Op.TITLE, item=copy.item, content=copy.content, title=card.title))
        for name in wanted:
            if name in seen:
                continue
            values = [Change(fields.person, name), Change(fields.source, card.item)]
            values += [Change(f, card.get(f)) for f in fields.mirrored() if card.get(f) is not None]
            values += [Change(fields.team, teams[name])] if name in teams else []
            actions.append(Action(Op.CREATE, title=card.title, changes=tuple(values)))

    for orphans in copies.values():  # original deleted (or no longer on the board)
        actions += [Action(Op.DELETE, item=copy.item) for copy in orphans]
    return actions


def delete_guard(actions: Sequence[Action], copies: int) -> bool:
    """True when the deletions look sane."""
    deletes = sum(1 for a in actions if a.op is Op.DELETE)
    return deletes <= max(MIN_DELETE_GUARD, int(copies * MAX_DELETE_SHARE))


_ITEMS = """
query($org: String!, $number: Int!, $after: String) {
  organization(login: $org) { projectV2(number: $number) {
    id
    fields(first: 50) { nodes {
      ... on ProjectV2FieldCommon { id name }
      ... on ProjectV2SingleSelectField { options { id name description } }
      ... on ProjectV2IterationField { configuration {
        iterations { id startDate } completedIterations { id startDate } } }
    } }
    items(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id isArchived updatedAt
        content {
          ... on DraftIssue { id title creator { login } assignees(first: 20) { nodes { login } } }
          ... on Issue { title author { login } assignees(first: 20) { nodes { login } } }
        }
        fieldValues(first: 30) { nodes {
          ... on ProjectV2ItemFieldSingleSelectValue { name field { ... on ProjectV2FieldCommon { name } } }
          ... on ProjectV2ItemFieldTextValue { text field { ... on ProjectV2FieldCommon { name } } }
          ... on ProjectV2ItemFieldIterationValue { startDate field { ... on ProjectV2FieldCommon { name } } }
        } }
      }
    }
  } }
}"""
_SET = """
mutation($p: ID!, $i: ID!, $f: ID!, $v: ProjectV2FieldValue!) {
  updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f, value: $v}) { clientMutationId }
}"""
_CLEAR = """
mutation($p: ID!, $i: ID!, $f: ID!) {
  clearProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f}) { clientMutationId }
}"""
_CREATE = """
mutation($p: ID!, $t: String!) {
  addProjectV2DraftIssue(input: {projectId: $p, title: $t}) { projectItem { id } }
}"""
_RENAME = """
mutation($d: ID!, $t: String!) {
  updateProjectV2DraftIssue(input: {draftIssueId: $d, title: $t}) { draftIssue { id } }
}"""
_DELETE = """
mutation($p: ID!, $i: ID!) {
  deleteProjectV2Item(input: {projectId: $p, itemId: $i}) { deletedItemId }
}"""


def _cards(nodes: Iterable[dict], week_field: str) -> list[Card]:
    cards = []
    for node in nodes:
        if node.get("isArchived"):
            continue
        values: dict[str, object] = {}
        for value in node["fieldValues"]["nodes"]:
            if value and value.get("field"):
                name = value["field"]["name"]
                raw = value.get("name") or value.get("text") or value.get("startDate")
                values[name] = date.fromisoformat(raw) if name == week_field and raw else raw
        content = node.get("content") or {}
        creator = (content.get("creator") or content.get("author") or {}).get("login")
        assignees = tuple(a["login"] for a in (content.get("assignees") or {}).get("nodes", []) if a)
        cards.append(Card(
            item=node["id"], creator=creator,
            updated=datetime.fromisoformat(node["updatedAt"].replace("Z", "+00:00")),
            title=content.get("title") or "", content=content.get("id") if "creator" in content else None,
            assignees=assignees, values=values))
    return cards


def _weeks(field_node: dict) -> dict[date, str]:
    config = field_node.get("configuration") or {}
    return {date.fromisoformat(it["startDate"]): it["id"]
            for it in (config.get("iterations") or []) + (config.get("completedIterations") or [])}


def sync_meetings(client: GitHubClient, organization: str, number: int, *, people: Mapping[str, str],
                  now: datetime, dry_run: bool, settle: timedelta = timedelta(minutes=2),
                  notify: Callable[[str, str], None] | None = None, max_actions: int = 200,
                  fields: MeetingFields = MeetingFields()) -> MeetingReport:
    report = MeetingReport()
    project, nodes, after = None, [], None
    while True:
        data = client.execute(_ITEMS, org=organization, number=number, after=after)
        project = data["organization"]["projectV2"]
        if project is None:
            raise RuntimeError(f"meeting project {number} not found")
        nodes += project["items"]["nodes"]
        page = project["items"]["pageInfo"]
        if not page["hasNextPage"]:
            break
        after = page["endCursor"]

    by_name = {f["name"]: f for f in project["fields"]["nodes"] if f}
    needed = (fields.person, fields.week, fields.weekday, fields.start, fields.end, fields.place,
              fields.day, fields.attendees, fields.source)
    missing = [name for name in needed if name not in by_name]
    if missing:
        raise RuntimeError(f"meeting project is missing fields: {', '.join(missing)}")
    if fields.person not in {n for n, f in by_name.items() if f.get("options") is not None}:
        raise RuntimeError(f"meeting project field {fields.person!r} must be a single select")
    options = {name: {o["name"]: o["id"] for o in node["options"]}
               for name, node in by_name.items() if node.get("options") is not None}
    order = list(options[fields.person])
    # 이름 option descriptions carry the team, when the board has a 팀 field with that option.
    teams = {o["name"]: o["description"] for o in by_name[fields.person]["options"]
             if fields.team in options and o.get("description") in options[fields.team]}
    weeks = _weeks(by_name[fields.week])
    known = {login: name for login, name in people.items() if name in options[fields.person]}

    cards = _cards(nodes, fields.week)
    actions = reconcile(cards, people=known, order=order, now=now, settle=settle, teams=teams, fields=fields)
    if not delete_guard(actions, sum(1 for c in cards if c.get(fields.source))):
        log.error("meeting board: refusing to remove that many copies at once; nothing removed")
        actions = [a for a in actions if a.op is not Op.DELETE]
        report.failed += 1
    actions = actions[:max_actions]

    def payload(change: Change) -> dict | None:
        if change.field == fields.week:
            week_id = weeks.get(change.value)  # type: ignore[arg-type]
            return {"iterationId": week_id} if week_id else None
        if change.field in options:
            option = options[change.field].get(change.value)  # type: ignore[arg-type]
            return {"singleSelectOptionId": option} if option else None
        return {"text": change.value}

    def apply(item: str, changes: Iterable[Change]) -> None:
        for change in changes:
            field_id = by_name[change.field]["id"]
            if change.value is None:
                client.execute(_CLEAR, p=project["id"], i=item, f=field_id)
                continue
            value = payload(change)
            if value is None:
                log.warning("meeting board: no %s value for a card", change.field)
                continue
            client.execute(_SET, p=project["id"], i=item, f=field_id, v=value)

    for action in actions:
        counter = {Op.CREATE: "created", Op.DELETE: "deleted"}.get(action.op, "updated")
        setattr(report, counter, getattr(report, counter) + 1)
        if dry_run:
            continue
        try:
            if action.op is Op.SET:
                apply(action.item, action.changes)
            elif action.op is Op.TITLE:
                client.execute(_RENAME, d=action.content, t=action.title)
            elif action.op is Op.CREATE:
                item = client.execute(_CREATE, p=project["id"], t=action.title or "미팅")[
                    "addProjectV2DraftIssue"]["projectItem"]["id"]
                apply(item, action.changes)
            elif action.op is Op.DELETE:
                client.execute(_DELETE, p=project["id"], i=action.item)
        except Exception as exc:  # keep going; the next run retries
            setattr(report, counter, getattr(report, counter) - 1)
            report.failed += 1
            log.warning("meeting %s failed: %s", action.op.value, exc)

    _check_weeks(weeks, now, notify)
    return report


def _check_weeks(weeks: Mapping[date, str], now: datetime,
                 notify: Callable[[str, str], None] | None) -> None:
    last = max(weeks, default=None)
    this = monday(now.astimezone(LOCAL).date())
    left = (last - this).days // 7 + 1 if last else 0
    if left >= WEEKS_WARNING:
        return
    log.warning("meeting board: %d week(s) left in the week field", max(left, 0))
    if notify:
        notify(WEEKS_NOTICE_TITLE, _WEEKS_BODY.format(last=last, left=max(left, 0)))


_WEEKS_BODY = """\
미팅 일정 보드의 `주차` 필드가 **{last}** 주까지만 있습니다(이번 주 포함 {left}주 남음).
주차가 없으면 새 미팅 카드에 주차를 채울 수 없습니다.

1. 미팅 일정 보드 → 오른쪽 위 `⋯` → **Settings** → 왼쪽 `주차`
2. 아래 **Add iteration** 을 눌러 필요한 만큼(예: 52주) 추가 → Save
3. 이 이슈를 닫습니다.
"""
