"""One roadmap bar per author and task instead of one per weekly card.

For the roadmap we fold the weekly cards of one author under one task into a
single "rollup" draft that spans the consecutive weeks they cover (a pause of
more than two weeks starts a new bar), so a week never shows the same person
twice in a task. Rollups are owned by
the bot: they are created, stretched, retitled and removed as the weekly cards
change, and are recognised by an ``wbs:<key>`` marker in the imported-id field,
which also keeps the draft-to-issue conversion away from them.

Rollups carry the author, task and dates but no team and no week lane, so the
per-person boards and team views (which filter on those) do not show them.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Iterable, Sequence

from .schedule import OPTION, Row, ScheduleFields, effort_days, span, week_of

MARKER = "wbs:"
WINDOW = timedelta(weeks=26)
MAX_GAP = timedelta(weeks=2)  # a pause longer than this starts a new bar


@dataclass(frozen=True)
class Rollup:
    key: str
    title: str
    owner: str
    task: str | None
    start: str
    end: str
    body: str = ""

    @property
    def marker(self) -> str:
        """Key plus a short signature of the body, so content changes are cheap to spot."""
        return f"{self.key}:{hashlib.sha1(self.body.encode()).hexdigest()[:8]}"


@dataclass
class RollupPlan:
    create: list[Rollup] = field(default_factory=list)
    update: list[tuple[Row, dict[str, str]]] = field(default_factory=list)
    delete: list[Row] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.create) + len(self.update) + len(self.delete)


def marker_key(marker: str) -> str:
    return ":".join(marker.split(":")[:2])


def is_rollup(row: Row, fields: ScheduleFields) -> bool:
    marker = row.values.get(fields.imported)
    return isinstance(marker, str) and marker.startswith(MARKER)


def normalise(title: str) -> str:
    first_line = title.strip().splitlines()[0] if title.strip() else ""
    return re.sub(r"\s+", " ", first_line).strip().lower()


def task_identity(task: str) -> str:
    """Stable part of a task name: its WBS code ("3.2"), so renaming a task keeps its bars."""
    parts = OPTION.match(task)
    return f"code:{parts['code']}" if parts else f"name:{task}"


def _key(owner: str, task: str, first_week: date) -> str:
    identity = task_identity(task)
    digest = hashlib.sha1(f"{owner}|{identity}|{first_week.isoformat()}".encode()).hexdigest()
    return MARKER + digest[:16]


UNTITLED = {"", "제목 없음", "untitled"}


def desired_rollups(rows: Iterable[Row], *, lanes: Sequence[str], fields: ScheduleFields,
                    today: date) -> dict[str, Rollup]:
    """One bar per author, task and stretch of consecutive weeks."""
    cards: dict[tuple[str, str], list[tuple[date, Row]]] = {}
    for row in rows:
        owner = row.values.get(fields.owner)
        if not owner or is_rollup(row, fields):
            continue
        week = week_of(row, lanes)
        if not week or normalise(row.title) in UNTITLED or week < today - WINDOW:
            continue
        task = str(row.values.get(fields.task) or "")
        cards.setdefault((str(owner), task), []).append((week, row))

    wanted: dict[str, Rollup] = {}
    for (owner, task), entries in cards.items():
        entries.sort(key=lambda entry: (entry[0], entry[1].id))
        run: list[tuple[date, Row]] = []
        for entry in entries:
            if run and entry[0] - run[-1][0] > MAX_GAP:
                rollup = _fold(owner, task, run, fields)
                wanted[rollup.key] = rollup
                run = []
            run.append(entry)
        rollup = _fold(owner, task, run, fields)
        wanted[rollup.key] = rollup
    return wanted


def _first_line(title: str) -> str:
    return title.strip().splitlines()[0].strip() if title.strip() else ""


def _fold(owner: str, task: str, run: list[tuple[date, Row]], fields: ScheduleFields) -> Rollup:
    spans = [span(week, effort_days(row, fields)) for week, row in run]
    latest = _first_line(run[-1][1].title)
    others = len({normalise(row.title) for _, row in run} - {normalise(latest)})
    title = f"{latest} 외 {others}건" if others else latest
    return Rollup(key=_key(owner, task, run[0][0]), title=title, owner=owner, task=task or None,
                  start=min(s for s, _ in spans), end=max(e for _, e in spans),
                  body=_body(owner, task, run, fields))


def _body(owner: str, task: str, run: list[tuple[date, Row]], fields: ScheduleFields) -> str:
    efforts = [effort_days(row, fields) for _, row in run]
    total = sum(e for e in efforts if e is not None)
    weeks: dict[date, list[tuple[Row, float | None]]] = {}
    for (week, row), effort in zip(run, efforts):
        weeks.setdefault(week, []).append((row, effort))
    lines = [f"**{owner}** · {task or '과제 미분류'}",
             f"주간 카드 {len(run)}장 · {len(weeks)}주 · 소요 {total:g}일", ""]
    for week in sorted(weeks, reverse=True):
        known = [e for _, e in weeks[week] if e is not None]
        lines.append(f"**{week.isoformat()} 주**" + (f" · {sum(known):g}일" if known else ""))
        for row, effort in weeks[week]:
            lines.append(f"- {_first_line(row.title)}" + ("" if effort is None else f" ({effort:g}일)"))
        lines.append("")
    lines.append("봇이 같은 사람·같은 과제의 주간 카드를 묶어 만든 막대입니다. 주간 카드를 고치면 10분 안에 따라 바뀝니다.")
    return "\n".join(lines)


def plan_rollups(rows: Sequence[Row], *, lanes: Sequence[str], fields: ScheduleFields,
                 now: datetime) -> RollupPlan:
    wanted = desired_rollups(rows, lanes=lanes, fields=fields, today=now.date())
    plan = RollupPlan()
    seen: set[str] = set()
    for row in rows:
        if not is_rollup(row, fields):
            continue
        marker = str(row.values[fields.imported])
        key = marker_key(marker)
        rollup = wanted.get(key)
        if rollup is None or key in seen:
            plan.delete.append(row)
            continue
        seen.add(key)
        changes = {}
        if row.title != rollup.title:
            changes["title"] = rollup.title
        if marker != rollup.marker:
            changes["body"] = rollup.body
            changes[fields.imported] = rollup.marker
        for name, value in ((fields.owner, rollup.owner), (fields.task, rollup.task),
                            (fields.start, rollup.start), (fields.end, rollup.end)):
            if value is not None and row.values.get(name) != value:
                changes[name] = value
        if changes:
            plan.update.append((row, changes))
    plan.create = [rollup for key, rollup in sorted(wanted.items()) if key not in seen]
    return plan
