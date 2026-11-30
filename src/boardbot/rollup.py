"""One roadmap bar per piece of work instead of one per weekly card.

People log the same work week after week under the same title. For the roadmap
we fold consecutive weekly cards of one author with the same (normalised) title
into a single "rollup" draft that spans all of those weeks. Rollups are owned by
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

from .schedule import Row, ScheduleFields, effort_days, span, week_of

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


@dataclass
class RollupPlan:
    create: list[Rollup] = field(default_factory=list)
    update: list[tuple[Row, dict[str, str]]] = field(default_factory=list)
    delete: list[Row] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.create) + len(self.update) + len(self.delete)


def is_rollup(row: Row, fields: ScheduleFields) -> bool:
    marker = row.values.get(fields.imported)
    return isinstance(marker, str) and marker.startswith(MARKER)


def normalise(title: str) -> str:
    first_line = title.strip().splitlines()[0] if title.strip() else ""
    return re.sub(r"\s+", " ", first_line).strip().lower()


def _key(owner: str, title: str, first_week: date) -> str:
    digest = hashlib.sha1(f"{owner}|{title}|{first_week.isoformat()}".encode()).hexdigest()
    return MARKER + digest[:16]


def desired_rollups(rows: Iterable[Row], *, lanes: Sequence[str], fields: ScheduleFields,
                    today: date) -> dict[str, Rollup]:
    cards: dict[tuple[str, str], list[tuple[date, Row]]] = {}
    for row in rows:
        owner = row.values.get(fields.owner)
        if not owner or is_rollup(row, fields):
            continue
        week = week_of(row, lanes)
        title = normalise(row.title)
        if not week or not title or week < today - WINDOW:
            continue
        cards.setdefault((str(owner), title), []).append((week, row))

    wanted: dict[str, Rollup] = {}
    for (owner, title), entries in cards.items():
        entries.sort(key=lambda entry: entry[0])
        run: list[tuple[date, Row]] = []
        for entry in entries:
            if run and entry[0] - run[-1][0] > MAX_GAP:
                rollup = _fold(owner, title, run, fields)
                wanted[rollup.key] = rollup
                run = []
            run.append(entry)
        rollup = _fold(owner, title, run, fields)
        wanted[rollup.key] = rollup
    return wanted


def _fold(owner: str, title: str, run: list[tuple[date, Row]], fields: ScheduleFields) -> Rollup:
    spans = [span(week, effort_days(row, fields)) for week, row in run]
    tasks = Counter(str(row.values[fields.task]) for _, row in run if row.values.get(fields.task))
    latest_task = next((str(row.values[fields.task]) for _, row in reversed(run)
                        if row.values.get(fields.task)), None)
    best = max(tasks.values(), default=0)
    task = latest_task if latest_task and tasks[latest_task] == best else (
        tasks.most_common(1)[0][0] if tasks else None)
    display = run[-1][1].title.strip().splitlines()[0].strip()
    return Rollup(key=_key(owner, title, run[0][0]), title=display, owner=owner, task=task,
                  start=min(s for s, _ in spans), end=max(e for _, e in spans))


def plan_rollups(rows: Sequence[Row], *, lanes: Sequence[str], fields: ScheduleFields,
                 now: datetime) -> RollupPlan:
    wanted = desired_rollups(rows, lanes=lanes, fields=fields, today=now.date())
    plan = RollupPlan()
    seen: set[str] = set()
    for row in rows:
        if not is_rollup(row, fields):
            continue
        key = str(row.values[fields.imported])
        rollup = wanted.get(key)
        if rollup is None or key in seen:
            plan.delete.append(row)
            continue
        seen.add(key)
        changes = {}
        if row.title != rollup.title:
            changes["title"] = rollup.title
        for name, value in ((fields.owner, rollup.owner), (fields.task, rollup.task),
                            (fields.start, rollup.start), (fields.end, rollup.end)):
            if value is not None and row.values.get(name) != value:
                changes[name] = value
        if changes:
            plan.update.append((row, changes))
    plan.create = [rollup for key, rollup in sorted(wanted.items()) if key not in seen]
    return plan
