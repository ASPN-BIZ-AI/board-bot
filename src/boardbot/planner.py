"""Decide what to do with each board item. Pure functions, no I/O."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Iterable, Mapping

from .board import DRAFT, ISSUE, Item
from .config import Fields, Member

# Per-person board lanes are single-select fields named like "<name> 2026".
LANE = re.compile(r"^(?P<owner>\S+) \d{4}$")


class Kind(Enum):
    CONVERT = "convert"
    ASSIGN = "assign"


@dataclass(frozen=True)
class Action:
    kind: Kind
    item: Item
    member: Member
    fill_owner: bool = False
    fill_team: bool = False


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    settling: int = 0

    def count(self, kind: Kind) -> int:
        return sum(action.kind is kind for action in self.actions)


def resolve_owner(item: Item, fields: Fields, lane_fields: Iterable[str]) -> str | None:
    """Owner field wins; otherwise infer it from the lane the card sits in."""
    if owner := item.values.get(fields.owner):
        return owner
    for name in lane_fields:
        if item.values.get(name) and (match := LANE.match(name)):
            return match["owner"]
    return None


def build_plan(items: Iterable[Item], members: Mapping[str, Member], *, fields: Fields,
               field_names: Iterable[str], now: datetime, settle: timedelta) -> Plan:
    lanes = [name for name in field_names if LANE.match(name)]
    plan = Plan()
    for item in items:
        if item.values.get(fields.imported):
            continue
        member = members.get(resolve_owner(item, fields, lanes) or "")
        if member is None:
            continue

        if item.kind == DRAFT:
            # Leave cards alone while someone is still typing.
            if item.updated_at and now - item.updated_at < settle:
                plan.settling += 1
                continue
            plan.actions.append(Action(
                Kind.CONVERT, item, member,
                fill_owner=not item.values.get(fields.owner),
                fill_team=not item.values.get(fields.team),
            ))
        elif item.kind == ISSUE and not item.assignees:
            plan.actions.append(Action(Kind.ASSIGN, item, member))
    return plan
