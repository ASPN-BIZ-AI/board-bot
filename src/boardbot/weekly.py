"""Rolling week columns, newest first.

The iteration field (``주차``) is the record of which week a card belongs to, but a
board grouped by an iteration always lists weeks oldest first, and a single-select
field holds at most 50 options. So single-select "mirror" fields each show a rolling
window of recent weeks with the newest option first:

* ``주간`` – this week, next week and four weeks back (the weekly board);
* ``연간`` – roughly the last year (the year board, filtered to that year).

Rules:

* Options are labelled with the week's report day: Friday, or the last working day
  before it when Friday is a holiday or a day off. Each option's description holds
  the week key (the Friday, ISO date), so a label may change without losing the week.
* Next week's option appears at 06:00 (KST) on this week's report day.
* A hidden text field remembers the week last synced for each card. Whichever field
  moved since then (a mirror first, then ``주차``) wins and the others follow; a week
  outside a mirror's window leaves that mirror empty.
"""
from __future__ import annotations

import logging
import time as clock
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Iterable

from .client import GraphQLError, RateLimited

log = logging.getLogger(__name__)

LOCAL = timezone(timedelta(hours=9))
OPENS_AT = time(6, 0)          # local time on the report day when next week's column appears
COLOR = "GRAY"
MAX_OPTIONS = 50


@dataclass(frozen=True)
class Mirror:
    name: str
    past: int                  # weeks kept before this week


@dataclass(frozen=True)
class WeekFields:
    week: str = "주차"                          # iteration field (the record)
    memo: str = "주간 동기"                     # hidden text field: week key last synced
    mirrors: tuple[Mirror, ...] = (Mirror("주간", 4), Mirror("연간", 47))


@dataclass(frozen=True)
class Week:
    key: str      # Friday of the week, ISO date
    label: str    # report day, ISO date


@dataclass(frozen=True)
class Change:
    item_id: str
    week: str | None = None                       # new 주차 key
    set: tuple[tuple[str, str], ...] = ()         # (mirror, week key)
    clear: tuple[str, ...] = ()                   # mirrors to empty
    memo: str | None = None


@dataclass
class WeeklyReport:
    options: int = 0
    moved: int = 0
    failed: int = 0
    deferred: int = 0
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "weeks skipped (fields missing)"
        return (f"weeks: columns updated {self.options}, cards {self.moved}, "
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
    """Option payload for a mirror field, or None when nothing needs to change.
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


def plan_changes(rows: Iterable, *, fields: WeekFields, mirrors: list[str],
                 keys_by_label: dict[str, str], shown: dict[str, set[str]]) -> list[Change]:
    """Bring 주차 and every mirror in line for each card that has any of them."""
    changes = []
    for row in rows:
        values = row.values
        week = values.get(fields.week)
        memo = values.get(fields.memo) or None
        current = {m: keys_by_label.get(values.get(m)) if values.get(m) else None for m in mirrors}
        if not week and not any(current.values()):
            continue
        moved = [key for key in current.values() if key and key != memo]
        target = moved[0] if moved else week
        if not target:
            continue
        to_set = tuple((m, target) for m in mirrors if target in shown[m] and current[m] != target)
        to_clear = tuple(m for m in mirrors if target not in shown[m] and values.get(m))
        tracked = any(target in shown[m] for m in mirrors)
        change = Change(
            row.id,
            week=target if target != week else None,
            set=to_set,
            clear=to_clear,
            memo=target if tracked and target != memo else None,
        )
        if change.week or change.set or change.clear or change.memo:
            changes.append(change)
    return changes


def sync_weeks(board, *, now: datetime, days_off: Iterable[date] = (), limit: int = 400,
               budget: float = 120.0, dry_run: bool = True,
               fields: WeekFields = WeekFields()) -> WeeklyReport:
    """Sync the mirrors; stops after ``budget`` seconds of card updates and leaves the rest
    for the next run."""
    report = WeeklyReport()
    names = set(board.field_names)
    mirrors = [m for m in fields.mirrors if m.name in names]
    if not mirrors or not {fields.week, fields.memo} <= names:
        report.skipped = True
        return report

    closed = closed_days(days_off)
    labels: dict[str, str] = {}
    shown: dict[str, set[str]] = {}
    for mirror in mirrors:
        weeks = window(now, mirror.past, closed)[:MAX_OPTIONS]
        labels.update((w.key, w.label) for w in weeks)
        shown[mirror.name] = {w.key for w in weeks}
        payload = desired_options(weeks, board.field(mirror.name).get("options", []))
        if payload is not None:
            report.options += 1
            log.info("%s columns: %s .. %s (%d)", mirror.name, weeks[0].label, weeks[-1].label, len(weeks))
            if not dry_run:
                board.replace_options(mirror.name, payload)

    names_needed = [fields.week, fields.memo, *(m.name for m in mirrors)]
    keys_by_label = {label: key for key, label in labels.items()}
    iterations = board.iterations(fields.week)
    changes = plan_changes(board.rows(names_needed), fields=fields, mirrors=[m.name for m in mirrors],
                           keys_by_label=keys_by_label, shown=shown)
    if len(changes) > limit:
        report.deferred = len(changes) - limit
        changes = changes[:limit]
    deadline = clock.monotonic() + budget
    for done, change in enumerate(changes):
        if clock.monotonic() > deadline:
            report.deferred += len(changes) - done
            break
        values = []
        if change.week:
            if change.week not in iterations:
                log.error("no %s iteration for %s", fields.week, change.week)
                report.failed += 1
                continue
            values.append((fields.week, {"iterationId": iterations[change.week]}))
        values += [(m, board.option_value(m, labels[key])) for m, key in change.set]
        if change.memo:
            values.append((fields.memo, {"text": change.memo}))
        if dry_run:
            report.moved += 1
            continue
        try:
            board.set_values(change.item_id, values)
            for mirror in change.clear:
                board.clear_value(change.item_id, mirror)
            report.moved += 1
        except RateLimited:
            report.deferred += 1
            break
        except GraphQLError as exc:  # keep going; the next run retries
            log.error("week sync failed for one card: %s", exc)
            report.failed += 1
    return report
