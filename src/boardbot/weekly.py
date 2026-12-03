"""Rolling week columns, newest first.

The iteration field (``주차``) is the record of which week a card belongs to, but a
board grouped by an iteration always lists weeks oldest first, and a single-select
field holds at most 50 options. So single-select "mirror" fields each show a rolling
window of recent weeks with the newest option first:

* ``주간`` – this week, next week and four weeks back (the weekly board);
* ``연간`` – the weeks reported so far this year (the year board); on 1 January it
  starts over and last year's weeks live on in the half-year archives;
* ``YYYY 상반기`` / ``YYYY 하반기`` – fixed archives of a finished half-year (at most 27
  weeks each), created by the bot once the half is over, so past years keep a
  newest-first board after they leave the rolling ``연간`` window.

When a half-year archive is created the bot also adds its board view (filtered to the
archive) and raises a notice asking an admin to pick the archive as the view's column
field, the one step the API cannot do. When the second half ends, the year view
(``YYYY년``) moves on to the new year.

Rules:

* Options are labelled with the week's report day: Friday, or the last working day
  before it when Friday is a holiday or a day off. Each option's description holds
  the week key (the Friday, ISO date), so a label may change without losing the week.
* Next week's option appears at 06:00 (KST) on the working day before this week's
  report day (the report day itself when it is the first working day of the week).
* A hidden text field remembers the week last synced for each card. Whichever field
  moved since then (a mirror first, then ``주차``) wins and the others follow; a week
  outside a mirror's window leaves that mirror empty.
"""
from __future__ import annotations

import logging
import re
import time as clock
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Iterable

from .client import GraphQLError, RateLimited

log = logging.getLogger(__name__)

LOCAL = timezone(timedelta(hours=9))
OPENS_AT = time(6, 0)          # local time on the opening day when next week's column appears
COLOR = "GRAY"
MAX_OPTIONS = 50
MAX_FIELDS = 50                # GitHub's per-project field limit
BATCH = 10                     # cards per request
FIELD_HEADROOM = 1             # keep room for a person to add a field by hand
ARCHIVE = re.compile(r"^(\d{4}) (상반기|하반기)$")
HALVES = ("상반기", "하반기")


@dataclass(frozen=True)
class Mirror:
    name: str
    past: int                  # weeks kept before this week
    this_year: bool = False    # only weeks reported in the current year (capped at the option limit)


@dataclass(frozen=True)
class WeekFields:
    week: str = "주차"                          # iteration field (the record)
    memo: str = "주간 동기"                     # hidden text field: week key last synced
    mirrors: tuple[Mirror, ...] = (Mirror("주간", 4), Mirror("연간", 60, this_year=True))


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
    archived: str = ""
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "weeks skipped (fields missing)"
        archived = f", archived {self.archived}" if self.archived else ""
        return (f"weeks: columns updated {self.options}, cards {self.moved}, "
                f"failed {self.failed}, deferred {self.deferred}{archived}")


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


def opening_day(friday: date, closed: Callable[[date], bool]) -> date:
    """The working day before the week's report day, within the same week; the report day
    itself when no working day comes before it that week."""
    report = report_day(friday, closed)
    day = report - timedelta(days=1)
    while day.weekday() < report.weekday():
        if not closed(day):
            return day
        day -= timedelta(days=1)
    return report


def window(now: datetime, past: int, closed: Callable[[date], bool]) -> list[Week]:
    """Weeks to show, newest first: next week once this week's opening morning has come,
    this week, and ``past`` weeks before it."""
    local = now.astimezone(LOCAL)
    this = friday_of(local.date())
    first = this
    if local >= datetime.combine(opening_day(this, closed), OPENS_AT, LOCAL):
        first = this + timedelta(weeks=1)
    count = (first - this).days // 7 + 1 + past
    return [Week(f.isoformat(), report_day(f, closed).isoformat())
            for f in (first - timedelta(weeks=n) for n in range(count))]


def weeks_reported_between(start: date, end: date, closed: Callable[[date], bool]) -> list[Week]:
    """Weeks whose report day falls in [start, end], newest first. A week belongs to the
    period in which its report is written, so a week whose Friday is New Year's Day
    (reported on 31 December) stays with the old year and no week is split or lost."""
    weeks = []
    friday = friday_of(end) + timedelta(weeks=1)
    while friday >= start - timedelta(weeks=1):
        day = report_day(friday, closed)
        if start <= day <= end:
            weeks.append(Week(friday.isoformat(), day.isoformat()))
        friday -= timedelta(weeks=1)
    return weeks


def half_weeks(year: int, half: str, closed: Callable[[date], bool]) -> list[Week]:
    """Weeks reported in that half-year, newest first."""
    if half == HALVES[0]:
        return weeks_reported_between(date(year, 1, 1), date(year, 6, 30), closed)
    return weeks_reported_between(date(year, 7, 1), date(year, 12, 31), closed)


def last_finished_half(now: datetime) -> tuple[int, str]:
    today = now.astimezone(LOCAL).date()
    return (today.year, HALVES[0]) if today.month >= 7 else (today.year - 1, HALVES[1])


def year_filter(year: int, week_field: str, closed: Callable[[date], bool]) -> str:
    """Filter on the iteration for the weeks reported in ``year``."""
    weeks = weeks_reported_between(date(year, 1, 1), date(year, 12, 31), closed)
    return f'{week_field}:"{weeks[-1].key}".."{weeks[0].key}"'


ARCHIVE_NOTICE = """\
`{name}` 보관 칸을 만들고 보드에 `{name}` 탭을 추가했습니다. 탭의 열 기준만 한 번 정해 주세요.

1. 프로젝트 → `{name}` 탭 → 오른쪽 위 보기 설정(▾) → **Column by** → `{name}`
2. **Slice by** → `작성자`
3. **Save** → 이 이슈를 닫습니다.
{year_note}"""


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
               budget: float = 240.0, dry_run: bool = True, notify: Callable[[str, str], None] | None = None,
               fields: WeekFields = WeekFields()) -> WeeklyReport:
    """Sync the mirrors; stops after ``budget`` seconds of card updates and leaves the rest
    for the next run."""
    report = WeeklyReport()
    names = set(board.field_names)
    if not {fields.week, fields.memo} <= names:
        report.skipped = True
        return report
    closed = closed_days(days_off)

    # Archive the half-year that just ended (only the latest one, never older years).
    year, half = last_finished_half(now)
    archive = f"{year} {half}"
    if archive not in names and len(names) > MAX_FIELDS - FIELD_HEADROOM - 1:
        log.warning("not creating %s: the project has %d of %d fields", archive, len(names), MAX_FIELDS)
        if notify and not dry_run:
            notify(f"[board-bot] {archive} 보관 칸을 만들 자리가 없습니다",
                   f"프로젝트 필드가 {len(names)}개(한도 {MAX_FIELDS})라 `{archive}` 보관 칸을 만들지 않았습니다. "
                   "가장 오래된 `YYYY 상반기/하반기` 칸이나 쓰지 않는 필드를 지우면 다음 실행에서 만듭니다.")
    elif archive not in names:
        weeks = half_weeks(year, half, closed)
        report.archived = archive
        log.info("creating archive %s (%d weeks)", archive, len(weeks))
        if not dry_run:
            board.create_single_select(archive, [{"name": w.label, "color": COLOR, "description": w.key}
                                                 for w in weeks])
            template = board.view_field_ids(f"{year}년") or board.view_field_ids(f"{year + 1}년")
            board.create_view(archive, f"-no:{archive.replace(' ', '-')}", visible=template)
            year_note = ""
            if half == HALVES[1]:
                view = board.view(f"{year}년")
                if view:
                    year_column = next((m.name for m in fields.mirrors if m.this_year), None)
                    board.update_view(view, name=f"{year + 1}년",
                                      filter=f"-no:{year_column}" if year_column else year_filter(year + 1, fields.week, closed))
                    year_note = f"\n`{year}년` 탭은 `{year + 1}년` 탭으로 바뀌었습니다(열 기준 `연간` 그대로)."
            if notify:
                notify(f"[board-bot] {archive} 탭 열 기준 설정", ARCHIVE_NOTICE.format(name=archive, year_note=year_note))
        names = set(board.field_names)

    labels: dict[str, str] = {}
    shown: dict[str, set[str]] = {}
    mirrors: list[str] = []
    for mirror in fields.mirrors:
        if mirror.name in names:
            mirrors.append(mirror.name)
            weeks = window(now, mirror.past, closed)
            if mirror.this_year:
                year = str(now.astimezone(LOCAL).year)
                weeks = [w for w in weeks if w.label.startswith(year)]
            weeks = weeks[:MAX_OPTIONS]
            shown[mirror.name] = {w.key for w in weeks}
            labels.update((w.key, w.label) for w in weeks)
            report.options += _refresh(board, mirror.name, weeks, dry_run)
    for name in sorted(n for n in names if ARCHIVE.match(n)):
        found = ARCHIVE.match(name)
        weeks = half_weeks(int(found.group(1)), found.group(2), closed)
        mirrors.append(name)
        shown[name] = {w.key for w in weeks}
        labels.update((w.key, w.label) for w in weeks)
        report.options += _refresh(board, name, weeks, dry_run)
    if not mirrors:
        report.skipped = True
        return report

    keys_by_label = {label: key for key, label in labels.items()}
    iterations = board.iterations(fields.week)
    changes = plan_changes(board.rows([fields.week, fields.memo, *mirrors]), fields=fields,
                           mirrors=mirrors, keys_by_label=keys_by_label, shown=shown)
    if len(changes) > limit:
        report.deferred = len(changes) - limit
        changes = changes[:limit]
    deadline = clock.monotonic() + budget
    batch: list[tuple[Change, list]] = []
    for done, change in enumerate(changes):
        if clock.monotonic() > deadline:
            report.deferred += len(changes) - done + len(batch)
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
        batch.append((change, values))
        if len(batch) >= BATCH or done == len(changes) - 1:
            if not _flush(board, batch, report, dry_run):
                report.deferred += len(changes) - done - 1
                break
            batch = []
    else:
        if batch:
            _flush(board, batch, report, dry_run)
    return report


def _flush(board, batch: list, report: WeeklyReport, dry_run: bool) -> bool:
    """Write a batch of card changes; returns False when rate limited."""
    if dry_run:
        report.moved += len(batch)
        return True
    try:
        board.set_values_many([(change.item_id, values) for change, values in batch if values])
        for change, _ in batch:
            for mirror in change.clear:
                board.clear_value(change.item_id, mirror)
        report.moved += len(batch)
    except RateLimited:
        report.deferred += len(batch)
        return False
    except GraphQLError as exc:  # the next run retries these cards
        log.error("week sync failed for %d card(s): %s", len(batch), exc)
        report.failed += len(batch)
    return True


def _refresh(board, name: str, weeks: list[Week], dry_run: bool) -> int:
    if not weeks:            # a single-select field needs at least one option; keep what is there
        return 0
    payload = desired_options(weeks, board.field(name).get("options", []))
    if payload is None:
        return 0
    log.info("%s columns: %s .. %s (%d)", name, weeks[0].label, weeks[-1].label, len(weeks))
    if not dry_run:
        board.replace_options(name, payload)
    return 1
