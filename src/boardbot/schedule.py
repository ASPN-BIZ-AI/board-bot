"""Keep roadmap dates and the task field in step with each card's week lane.

The numeric effort field mirrors the effort picked in the card panel so that
project charts can sum it.

A card sits in a week lane (``<name> <year>`` or ``<year>년``) whose option is the
date of that week, e.g. ``2026-11-27``. From that and the card's effort we derive
the roadmap bar: it starts on the Monday of the week and runs for the number of
working days spent (a full week when the effort is unknown).

The task field is only ever filled when it is empty. Keywords come from the board
itself: the part of each option name after ``·`` (``3.2 세무 · 원천세`` -> ``원천세``;
a ``공통`` task also matches its area, ``세무``), an optional ``키워드: a, b`` in the
option description, and optional aliases keyed by WBS code from configuration.
The repository itself carries no client or project names.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Mapping, Sequence

WEEK = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EFFORT = re.compile(r"(\d+(?:\.\d+)?)\s*일")
KEYWORDS = re.compile(r"키워드\s*:\s*(.+)$")
# "3.2 세무 · 원천세"; a spaced "-" or "|" also works because "·" is awkward to type.
OPTION = re.compile(r"^(?P<code>\d+(?:\.\d+)*)\s+(?P<area>.+?)\s*(?:·|\s-\s|\s\|\s)\s*(?P<task>.+)$")
COMMON = "공통"
ARCHIVE = re.compile(r"^\d{4}년(?:\s.+)?$")  # "2025년", "2026년 상반기"
WORK_DAYS = 5


@dataclass(frozen=True)
class ScheduleFields:
    owner: str = "작성자"
    start: str = "Start date"    # organisation issue fields, shown on the board
    end: str = "Target date"
    week: str = "주차"           # iteration field the weekly boards are columned by
    task: str = "과제"
    effort: str = "소요 기간"
    days: str = "소요일"
    imported: str = "이관 ID"


@dataclass(frozen=True)
class Row:
    id: str
    title: str
    updated_at: datetime | None
    values: Mapping[str, object] = field(default_factory=dict)
    content_id: str = ""
    kind: str = ""        # DRAFT_ISSUE or ISSUE
    closed: bool = False
    repository: str = ""  # an issue's repository


@dataclass(frozen=True)
class Update:
    item_id: str
    field: str
    value: str
    content_id: str = ""   # the issue, for issue-level writes (dates, closing)


DATES = "dates"   # pseudo field: "start end" written to the issue's date fields together
CLOSE = "close"   # pseudo field: close the issue


@dataclass(frozen=True)
class TaskRule:
    option: str
    keywords: tuple[str, ...]
    broad: tuple[str, ...] = ()  # area words of a ``공통`` task; weaker than specific keywords


def is_week_lane(name: str, lane_pattern: re.Pattern[str]) -> bool:
    return bool(lane_pattern.match(name) or ARCHIVE.match(name))


def week_of(row: Row, lanes: Sequence[str]) -> date | None:
    for lane in lanes:
        value = row.values.get(lane)
        if isinstance(value, str) and WEEK.match(value):
            return date.fromisoformat(value)
    return None


def effort_days(row: Row, fields: ScheduleFields) -> float | None:
    """Effort picked in the card panel wins over the imported numeric field."""
    label = row.values.get(fields.effort)
    if isinstance(label, str) and (match := EFFORT.search(label)):
        return float(match[1])
    number = row.values.get(fields.days)
    return float(number) if isinstance(number, (int, float)) else None


def span(week: date, days: float | None) -> tuple[str, str]:
    monday = week - timedelta(days=week.weekday())
    length = WORK_DAYS if days is None else min(WORK_DAYS, max(1, math.ceil(days)))
    return monday.isoformat(), (monday + timedelta(days=length - 1)).isoformat()


def task_rules(options: Iterable[tuple[str, str | None]],
               aliases: Mapping[str, Sequence[str]] | None = None) -> list[TaskRule]:
    rules = []
    for name, description in options:
        words: list[str] = []
        broad: list[str] = []
        if parts := OPTION.match(name):
            task = parts["task"].strip()
            (broad if COMMON in task else words).append(parts["area"].strip() if COMMON in task else task)
            words += (aliases or {}).get(parts["code"], [])
        if match := KEYWORDS.search(description or ""):
            words += match[1].split(",")
        specific = _clean(words)
        general = tuple(w for w in _clean(broad) if w not in specific)
        if specific or general:
            rules.append(TaskRule(name, specific, general))
    return rules


def _clean(words: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(w.strip().lower() for w in words if w.strip()))


TAG = re.compile(r"^\s*\[([^\]]+)\]")


def guess_task(title: str, rules: Sequence[TaskRule]) -> str | None:
    """Pick the task a person would: a specific keyword beats an area word, a match
    inside the leading ``[tag]`` beats one in the rest of the title, and a longer
    keyword beats a shorter one. Remaining ties go to the rule with fewer
    keywords, then to the earlier option."""
    tag_match = TAG.match(title)
    tag = tag_match[1].lower() if tag_match else ""
    text = title.lower()
    best: tuple | None = None
    choice = None
    for order, rule in enumerate(rules):
        for specific, words in ((1, rule.keywords), (0, rule.broad)):
            for word in words:
                if word in text:
                    score = (specific, word in tag, len(word), -len(rule.keywords), -order)
                    if best is None or score > best:
                        best, choice = score, rule.option
    return choice


def plan_schedule(rows: Iterable[Row], *, lanes: Sequence[str], rules: Sequence[TaskRule],
                  fields: ScheduleFields, now: datetime, settle: timedelta,
                  guess: Callable[[str], str | None] | None = None,
                  closable: frozenset[str] | None = None) -> list[Update]:
    """``closable``: repositories whose weekly-card issues may be closed (None: any)."""
    pick = guess or (lambda title: guess_task(title, rules))
    updates: list[Update] = []
    this_monday = now.date() - timedelta(days=now.date().weekday())
    for row in rows:
        # Cards without an author are not weekly reports (older team items); leave them be.
        if not row.values.get(fields.owner):
            continue
        if row.updated_at and now - row.updated_at < settle:
            continue
        week = week_of(row, lanes)
        # Dates live on the issue, so a draft gets them once it has been converted.
        if week and row.kind == "ISSUE":
            start, end = span(week, effort_days(row, fields))
            if row.values.get(fields.start) != start or row.values.get(fields.end) != end:
                updates.append(Update(row.id, DATES, f"{start} {end}", row.content_id))
            if (not row.closed and week - timedelta(days=week.weekday()) < this_monday
                    and (closable is None or row.repository in closable)):
                updates.append(Update(row.id, CLOSE, "", row.content_id))
        label = row.values.get(fields.effort)
        if isinstance(label, str) and (match := EFFORT.search(label)):
            days = float(match[1])
            current = row.values.get(fields.days)
            # Imported cards keep the number they came with; only fill it when missing.
            if current is None or (current != days and not row.values.get(fields.imported)):
                updates.append(Update(row.id, fields.days, f"{days:g}"))
        if not row.values.get(fields.task) and (task := pick(row.title)):
            updates.append(Update(row.id, fields.task, task))
    return updates
