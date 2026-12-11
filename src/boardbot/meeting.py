"""Meeting board upkeep.

The meeting board is a separate project with one card per meeting: columns by
weekday (``요일``), swimlanes by person (``이름``), filtered to a week
(``주차``). People add a card in a weekday column and fill in the start time,
end time and place. This module fills in what can be inferred:

* ``이름`` from the member who created the card;
* ``주차`` for cards that have a weekday but no week: this week, or next week when
  the weekday has already passed (only after the card has settled, so a week
  picked by hand is not raced);
* ``종료`` one hour after ``시작`` when left empty;
* ``날짜`` (text, bot owned) as ``12/17 (목)`` from the week and weekday.

Only empty fields are filled; a value set by a person is kept. ``날짜`` follows
the card when it is moved to another day or week.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterable, Mapping

from .client import GitHubClient

log = logging.getLogger(__name__)

LOCAL = timezone(timedelta(hours=9))
WEEKDAYS = ("월", "화", "수", "목", "금", "토", "일")
DEFAULT_LENGTH = timedelta(hours=1)
# Raise a notice when fewer weeks than this are left in the week field.
WEEKS_WARNING = 8
WEEKS_NOTICE_TITLE = "[board-bot] 미팅 일정 보드 주차 연장 필요"


@dataclass(frozen=True)
class MeetingFields:
    person: str = "이름"
    week: str = "주차"
    weekday: str = "요일"
    start: str = "시작"
    end: str = "종료"
    day: str = "날짜"
    end_prefix: str = "~"          # end options read "~11:30" on the card


@dataclass(frozen=True)
class Card:
    item: str
    creator: str | None
    updated: datetime
    person: str | None = None
    week: date | None = None       # start date of the week iteration
    weekday: str | None = None
    start: str | None = None
    end: str | None = None
    day: str | None = None


@dataclass(frozen=True)
class Change:
    field: str
    value: str | date              # option name, text, or week start date


@dataclass
class MeetingReport:
    updated: int = 0
    failed: int = 0
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "meeting board: skipped"
        return f"meeting board: {self.updated} updated, {self.failed} failed"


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
    """Changes for one card. ``people`` maps GitHub login to the 이름 option."""
    changes: list[Change] = []
    if not card.person and card.creator in people:
        changes.append(Change(fields.person, people[card.creator]))

    week = card.week
    if week is None and card.weekday and now - card.updated >= settle:
        week = week_for(card.weekday, now.astimezone(LOCAL).date())
        if week:
            changes.append(Change(fields.week, week))

    if not card.end and card.start:
        end = end_for(card.start, fields.end_prefix)
        if end:
            changes.append(Change(fields.end, end))

    if week and card.weekday:
        text = label(week, card.weekday)
        if text and text != card.day:
            changes.append(Change(fields.day, text))
    return changes


_ITEMS = """
query($org: String!, $number: Int!, $after: String) {
  organization(login: $org) { projectV2(number: $number) {
    id
    fields(first: 50) { nodes {
      ... on ProjectV2FieldCommon { id name }
      ... on ProjectV2SingleSelectField { options { id name } }
      ... on ProjectV2IterationField { configuration {
        iterations { id startDate } completedIterations { id startDate } } }
    } }
    items(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id isArchived updatedAt
        content {
          ... on DraftIssue { creator { login } }
          ... on Issue { author { login } }
        }
        fieldValues(first: 20) { nodes {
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


def _cards(nodes: Iterable[dict], fields: MeetingFields) -> list[Card]:
    cards = []
    for node in nodes:
        if node.get("isArchived"):
            continue
        values: dict[str, str] = {}
        for value in node["fieldValues"]["nodes"]:
            if value and value.get("field"):
                values[value["field"]["name"]] = value.get("name") or value.get("text") or value.get("startDate")
        content = node.get("content") or {}
        creator = (content.get("creator") or content.get("author") or {}).get("login")
        week = values.get(fields.week)
        cards.append(Card(
            item=node["id"], creator=creator,
            updated=datetime.fromisoformat(node["updatedAt"].replace("Z", "+00:00")),
            person=values.get(fields.person), week=date.fromisoformat(week) if week else None,
            weekday=values.get(fields.weekday), start=values.get(fields.start),
            end=values.get(fields.end), day=values.get(fields.day)))
    return cards


def _weeks(field_node: dict) -> dict[date, str]:
    config = field_node.get("configuration") or {}
    return {date.fromisoformat(it["startDate"]): it["id"]
            for it in (config.get("iterations") or []) + (config.get("completedIterations") or [])}


def sync_meetings(client: GitHubClient, organization: str, number: int, *, people: Mapping[str, str],
                  now: datetime, dry_run: bool, settle: timedelta = timedelta(minutes=2),
                  notify: Callable[[str, str], None] | None = None,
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
    missing = [name for name in (fields.person, fields.week, fields.weekday, fields.start, fields.end, fields.day)
               if name not in by_name]
    if missing:
        raise RuntimeError(f"meeting project is missing fields: {', '.join(missing)}")
    options = {name: {o["name"]: o["id"] for o in by_name[name].get("options", [])}
               for name in (fields.person, fields.end)}
    weeks = _weeks(by_name[fields.week])
    known = {login: name for login, name in people.items() if name in options[fields.person]}

    def value(change: Change) -> dict | None:
        if change.field == fields.week:
            week_id = weeks.get(change.value)  # type: ignore[arg-type]
            return {"iterationId": week_id} if week_id else None
        if change.field == fields.day:
            return {"text": change.value}
        option = options[change.field].get(change.value)  # type: ignore[arg-type]
        return {"singleSelectOptionId": option} if option else None

    for card in _cards(nodes, fields):
        changes = plan(card, people=known, now=now, settle=settle, fields=fields)
        if not changes:
            continue
        report.updated += 1
        if dry_run:
            continue
        try:
            for change in changes:
                payload = value(change)
                if payload is None:
                    log.warning("meeting board: no %s value for a card", change.field)
                    continue
                client.execute(_SET, p=project["id"], i=card.item, f=by_name[change.field]["id"], v=payload)
        except Exception as exc:  # keep going; the next run retries
            report.updated -= 1
            report.failed += 1
            log.warning("meeting update failed: %s", exc)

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
