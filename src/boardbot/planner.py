"""Decide what to do with each board item. Pure functions, no I/O."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Iterable, Mapping

from .board import DRAFT, ISSUE, Item
from .config import Fields, Member
from .rollup import MARKER
from .schedule import ARCHIVE, WEEK

# Per-person board lanes are single-select fields named like "<name> 2026".
LANE = re.compile(r"^(?P<owner>\S+) \d{4}$")


class Kind(Enum):
    CONVERT = "convert"
    ASSIGN = "assign"
    OWNER = "owner"            # fill 작성자 on a draft still being typed, so it shows under its person


@dataclass(frozen=True)
class Action:
    kind: Kind
    item: Item
    member: Member | None      # None for roadmap bars
    fill_owner: bool = False
    fill_team: bool = False
    repository: str = ""       # where a converted draft goes
    close: bool = False        # the card's week is over: close the issue once converted


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    settling: int = 0

    def count(self, kind: Kind) -> int:
        return sum(action.kind is kind for action in self.actions)


def resolve_owner(item: Item, fields: Fields, lane_fields: Iterable[str],
                  members: Mapping[str, Member] | None = None) -> str | None:
    """Owner field wins; then the person lane the card sits in; then whoever created the draft."""
    if owner := item.values.get(fields.owner):
        return owner
    for name in lane_fields:
        if item.values.get(name) and (match := LANE.match(name)):
            return match["owner"]
    if item.creator and members:
        return next((name for name, member in members.items() if member.login == item.creator), None)
    return None


def week_of_item(item: Item, fields: Fields, field_names: Iterable[str]) -> date | None:
    for name in [fields.week, *field_names]:
        if name == fields.week or LANE.match(name) or ARCHIVE.match(name):
            value = item.values.get(name)
            if isinstance(value, str) and WEEK.match(value):
                return date.fromisoformat(value)
    return None


def is_past(week: date | None, today: date) -> bool:
    """True once the card's week (Monday to Sunday) is over."""
    if week is None:
        return False
    return week - timedelta(days=week.weekday()) < today - timedelta(days=today.weekday())


def build_plan(items: Iterable[Item], members: Mapping[str, Member], *, fields: Fields,
               field_names: Iterable[str], now: datetime, settle: timedelta,
               bars_repository: str | None = None) -> Plan:
    field_names = list(field_names)
    lanes = [name for name in field_names if LANE.match(name)]
    today = now.date()
    plan = Plan()
    for item in items:
        imported = item.values.get(fields.imported) or ""
        if imported.startswith(MARKER):
            # A roadmap bar still kept as a draft: move it to the bars repository as it is.
            if item.kind == DRAFT and bars_repository:
                plan.actions.append(Action(Kind.CONVERT, item, None, repository=bars_repository))
            continue
        member = members.get(resolve_owner(item, fields, lanes, members) or "")
        if member is None:
            continue
        past = is_past(week_of_item(item, fields, field_names), today)

        if item.kind == DRAFT:
            # Leave cards alone while someone is still typing.
            if not imported and item.updated_at and now - item.updated_at < settle:
                plan.settling += 1
                # Filling 작성자 does not disturb the typing, and without it the card
                # drops out of the person's slice until the conversion.
                if not item.values.get(fields.owner):
                    plan.actions.append(Action(Kind.OWNER, item, member, fill_owner=True))
                continue
            plan.actions.append(Action(
                Kind.CONVERT, item, member,
                fill_owner=not item.values.get(fields.owner),
                fill_team=not item.values.get(fields.team),
                repository=member.repository,
                close=past,
            ))
        elif item.kind == ISSUE and not item.assignees and not imported:
            plan.actions.append(Action(Kind.ASSIGN, item, member))
    return plan
