"""Rolling week columns, newest first.

The iteration field (``주차``) is the record of which week a card belongs to, but a
board grouped by an iteration always lists weeks oldest first. A small single-select
field (``주간``) mirrors the most recent weeks with the newest option first, so the
weekly board can show the current week on the left.

* Options are labelled with the week's report day: Friday, or the last working day
  before it when Friday is a holiday or a day off. Each option's description holds
  the week key (the Friday, ISO date), so a label may change without losing the week.
* Next week's option appears on the morning of this week's report day.
* A hidden text field remembers the week last synced for each card; whichever of the
  two week fields moved since then wins, and the other is brought in line.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Iterable

from .client import GraphQLError, RateLimited

log = logging.getLogger(__name__)

LOCAL = timezone(timedelta(hours=9))
OPENS_AT = time(6, 0)          # local time on the report day when next week's column appears
COLOR = "GRAY"


@dataclass(frozen=True)
class WeekFields:
    week: str = "주차"          # iteration field (the record)
    column: str = "주간"        # single-select mirror, newest first
    memo: str = "주간 동기"     # hidden text field: week key last synced


@dataclass(frozen=True)
class Week:
    key: str      # Friday of the week, ISO date
    label: str    # report day, ISO date


@dataclass(frozen=True)
class Change:
    item_id: str
    week: str | None = None          # new 주차 key
    column: str | None = None        # new 주간 key
    clear_column: bool = False
    memo: str | None = None


@dataclass
class WeeklyReport:
    options: bool = False
    moved: int = 0
    failed: int = 0
    deferred: int = 0
    skipped: bool = False
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.skipped:
            return "weeks skipped (fields missing)"
        return (f"weeks: columns {'updated' if self.options else 'unchanged'}, cards {self.moved}, "
                f"failed {self.failed}, deferred {self.deferred}")


def closed_days(extra: Iterable[date] = ()) -> Callable[[date], bool]:
    """Weekends, Korean public holidays (when the ``holidays`` package is present) and ``extra``."""
    off = set(extra)
    try:
        import holidays
        public = holidays.country_holidays("KR")
    except ImportError:          # still usable: weekends and configured days off only
        log.warning("holidays package not installed; using weekends and BOARD_DAYS_OFF only")
        public = {}
    return lambda day: day.weekday() >= 5 or day in off or day in public


def friday_of(day: date) -> date:
    return day - timedelta(days=day.weekday()) + timedelta(days=4)


def report_day(friday: date, closed: Callable[[date], bool]) -> date:
    """Friday, or the last working day of that week before it; Friday when the whole week is off."""
    day = friday
    while closed(day) and day.weekday() > 0:
        day -= timedelta(days=1)
    return friday if closed(day) else day


def window(now: datetime, past: int, closed: Callable[[date], bool]) -> list[Week]:
    """Weeks to show, newest first: next week once this week's report morning has come,
    this week, and ``past`` weeks before it."""
    local = now.astimezone(LOCAL)
    this = friday_of(local.date())
    first = this
    if local >= datetime.combine(report_day(this, closed), OPENS_AT, LOCAL):
        first = this + timedelta(weeks=1)
    count = (first - this).days // 7 + 1 + past
    return [Week(f.isoformat(), report_day(f, closed).isoformat())
            for f in (first - timedelta(weeks=n) for n in range(count))]


def desired_options(weeks: list[Week], current: list[dict]) -> list[dict] | None:
    """Option payload for the column field, or None when nothing needs to change.
    Existing options keep their id when their week key (description) matches."""
    by_key = {(o.get("description") or "").strip(): o for o in current}
    payload = []
    for week in weeks:
        option = by_key.get(week.key)
        entry = {"name": week.label, "color": COLOR, "description": week.key}
        if option:
            entry = {"id": option["id"], "name": week.label, "color": option.get("color") or COLOR,
                     "description": week.key}
        payload.append(entry)
    unchanged = [(o["name"], (o.get("description") or "").strip()) for o in current] == \
                [(p["name"], p["description"]) for p in payload]
    return None if unchanged else payload


def plan_changes(rows: Iterable, *, fields: WeekFields, keys_by_label: dict[str, str],
                 shown: set[str]) -> list[Change]:
    """Bring 주차 and 주간 in line for every card that has either."""
    changes = []
    for row in rows:
        values = row.values
        week = values.get(fields.week)
        label = values.get(fields.column)
        column = keys_by_label.get(label) if label else None
        memo = values.get(fields.memo) or None
        if not week and not column:
            continue
        target = column if column and column != memo else week
        if not target:
            continue
        if target not in shown and not label:
            continue          # older week with no column to keep in line: nothing to remember
        change = Change(
            row.id,
            week=target if target != week else None,
            column=target if target in shown and target != column else None,
            clear_column=bool(label) and target not in shown,
            memo=target if target != memo else None,
        )
        if change.week or change.column or change.clear_column or change.memo:
            changes.append(change)
    return changes


def sync_weeks(board, *, now: datetime, days_off: Iterable[date] = (), past: int = 8,
               limit: int = 300, dry_run: bool = True, fields: WeekFields = WeekFields()) -> WeeklyReport:
    report = WeeklyReport()
    if not {fields.week, fields.column, fields.memo} <= set(board.field_names):
        report.skipped = True
        return report

    weeks = window(now, past, closed_days(days_off))
    payload = desired_options(weeks, board.field(fields.column).get("options", []))
    if payload is not None:
        report.options = True
        log.info("week columns: %s", ", ".join(w.label for w in weeks))
        if not dry_run:
            board.replace_options(fields.column, payload)

    labels = {w.key: w.label for w in weeks}
    keys_by_label = {w.label: w.key for w in weeks}
    rows = list(board.rows([fields.week, fields.column, fields.memo]))
    iterations = board.iterations(fields.week)
    changes = plan_changes(rows, fields=fields, keys_by_label=keys_by_label, shown=set(labels))
    if len(changes) > limit:
        report.deferred = len(changes) - limit
        changes = changes[:limit]
    for change in changes:
        values = []
        if change.week:
            if change.week not in iterations:
                report.notes.append(f"no 주차 iteration for {change.week}")
                report.failed += 1
                continue
            values.append((fields.week, {"iterationId": iterations[change.week]}))
        if change.column:
            values.append((fields.column, board.option_value(fields.column, labels[change.column])))
        if change.memo:
            values.append((fields.memo, {"text": change.memo}))
        if dry_run:
            report.moved += 1
            continue
        try:
            board.set_values(change.item_id, values)
            if change.clear_column:
                board.clear_value(change.item_id, fields.column)
            report.moved += 1
        except RateLimited:
            report.deferred += 1
            break
        except GraphQLError as exc:  # keep going; the next run retries
            log.error("week sync failed for one card: %s", exc)
            report.failed += 1
    return report
