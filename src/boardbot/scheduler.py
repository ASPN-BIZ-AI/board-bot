"""Apply roadmap date and task updates to the board."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime

from .board import Board
from .client import GraphQLError, RateLimited
from .config import Settings
from .planner import LANE
from .classify import classify, fallback_task
from .rollup import Rollup, is_rollup, plan_rollups

MASS_DELETE_FLOOR = 40     # weekly churn when the 26-week window moves is well below this
MASS_DELETE_RATIO = 0.25
from .schedule import (CLOSE, DATES, ScheduleFields, Update, guess_task, is_week_lane, plan_schedule,
                       task_rules)

log = logging.getLogger(__name__)


@dataclass
class ScheduleReport:
    dated: int = 0
    tasked: int = 0
    measured: int = 0
    bars: int = 0
    new_tasks: int = 0
    closed: int = 0
    sources: str = ""
    failed: int = 0
    deferred: int = 0
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "schedule skipped (fields missing)"
        return (f"dates {self.dated}, tasks {self.tasked} ({self.sources or '-'}), new tasks {self.new_tasks}, "
                f"effort {self.measured}, closed {self.closed}, bars {self.bars}, "
                f"failed {self.failed}, deferred {self.deferred}")


def sync_schedule(board: Board, settings: Settings, *, now: datetime,
                  dry_run: bool = True, fields: ScheduleFields = ScheduleFields()) -> ScheduleReport:
    report = ScheduleReport()
    names = set(board.field_names)
    if not {fields.start, fields.end, fields.task, fields.days} <= names:
        report.skipped = True
        return report

    lanes = [name for name in board.field_names if is_week_lane(name, LANE) or name == fields.week]
    wanted = [fields.owner, fields.start, fields.end, fields.task, fields.effort, fields.days, fields.imported, *lanes]
    rows = list(board.rows([n for n in wanted if n in names]))
    rules = task_rules(board.options(fields.task), settings.task_aliases)
    guess, moves = _classify(board, rows, rules=rules, fields=fields, settings=settings, now=now,
                             dry_run=dry_run, report=report)
    updates = plan_schedule(rows, lanes=lanes, rules=rules, fields=fields, now=now,
                            settle=settings.settle, guess=guess,
                            closable=frozenset(m.repository for m in settings.members.values())) + moves

    started = time.monotonic()
    for index, update in enumerate(updates):
        remaining = len(updates) - index
        if index >= settings.max_schedule_updates or time.monotonic() - started > settings.time_budget:
            log.info("schedule: leaving %d update(s) for the next run", remaining)
            report.deferred += remaining
            break
        kind = {fields.task: "task", DATES: "dates", CLOSE: "close", fields.days: "effort"}[update.field]
        log.info("set %s on %s", kind, update.item_id)
        if dry_run:
            continue
        try:
            _apply(board, update, fields)
        except RateLimited:
            log.warning("rate limited, leaving %d update(s) for the next run", remaining)
            report.deferred += remaining
            break
        except GraphQLError as exc:
            report.failed += 1
            log.error("failed on %s: %s", update.item_id, exc)
            continue
        if update.field == fields.task:
            report.tasked += 1
        elif update.field == fields.days:
            report.measured += 1
        elif update.field == CLOSE:
            report.closed += 1
        else:
            report.dated += 1

    if not report.deferred:
        logins = {name: member.login for name, member in settings.members.items()}
        _sync_rollups(board, rows, lanes=lanes, fields=fields, now=now, dry_run=dry_run, logins=logins,
                      report=report, limit=settings.max_rollup_changes,
                      deadline=started + settings.time_budget, repository=settings.bars_repository)
    return report


def _classify(board: Board, rows: list, *, rules, fields: ScheduleFields, settings: Settings,
              now: datetime, dry_run: bool, report: ScheduleReport):
    """Work out a task for every card that lacks one; may add new task options."""
    def needs_task(row) -> bool:
        return (bool(row.values.get(fields.owner)) and not row.values.get(fields.task)
                and not is_rollup(row, fields)
                and not (row.updated_at and now - row.updated_at < settings.settle))

    options = [name for name, _ in board.options(fields.task)]
    other = fallback_task(options)
    # Cards the bot parked under 기타 (imported history stays as it was).
    parked = [row for row in rows if other and row.values.get(fields.task) == other
              and row.values.get(fields.owner) and not row.values.get(fields.imported)]
    # A task added since a card was parked claims it as soon as its name matches the title.
    rematched = [Update(row.id, fields.task, task) for row in parked
                 if (task := guess_task(row.title, rules)) and task != other]
    if rematched:
        report.sources = f"rematched {len(rematched)}"
    titles = [row.title for row in rows if needs_task(row) and row.title.strip()]
    if not titles:
        return None, rematched
    examples = [(row.title, str(row.values[fields.task])) for row in rows
                if row.values.get(fields.task) and not is_rollup(row, fields)]
    moved_ids = {update.item_id for update in rematched}
    still_parked = [row for row in parked if row.id not in moved_ids]
    outcome = classify(titles, rules=rules, options=options, examples=examples,
                       parked=[row.title for row in still_parked])
    moves = rematched + [Update(row.id, fields.task, outcome.moved[row.title])
                         for row in still_parked if row.title in outcome.moved]
    if rematched:
        outcome.source["rematched"] = len(rematched)
    report.sources = ", ".join(f"{key} {value}" for key, value in sorted(outcome.source.items()))
    if outcome.new:
        log.info("adding %d new task option(s)", len(outcome.new))
        if dry_run:
            return outcome.tasks.get, moves
        try:
            board.add_options(fields.task, [(task.name, task.color) for task in outcome.new])
            report.new_tasks += len(outcome.new)
        except (GraphQLError, RuntimeError) as exc:
            log.error("could not add task options: %s", exc)
            report.failed += 1
            new_names = {task.name for task in outcome.new}
            return lambda title: None if outcome.tasks.get(title) in new_names else outcome.tasks.get(title), rematched
    return outcome.tasks.get, moves


def _sync_rollups(board: Board, rows: list, *, lanes: list[str], fields: ScheduleFields, now: datetime,
                  dry_run: bool, logins: dict[str, str], report: ScheduleReport, limit: int, deadline: float,
                  repository: str | None = None) -> None:
    plan = plan_rollups(rows, lanes=lanes, fields=fields, now=now)
    existing = sum(1 for row in rows if is_rollup(row, fields))
    if len(plan.delete) > max(MASS_DELETE_FLOOR, existing * MASS_DELETE_RATIO):
        # A partial board read or a renamed lane field looks exactly like "everything ended".
        log.error("bars: refusing to delete %d of %d bars in one run; check the board and lane fields",
                  len(plan.delete), existing)
        report.failed += 1
        return
    work = ([("delete", row) for row in plan.delete] + [("update", item) for item in plan.update]
            + [("create", rollup) for rollup in plan.create])
    for index, (kind, payload) in enumerate(work):
        remaining = len(work) - index
        if index >= limit or time.monotonic() > deadline:
            log.info("bars: leaving %d change(s) for the next run", remaining)
            report.deferred += remaining
            return
        log.info("bar %s %s", kind, payload.id if kind == "delete" else
                 payload[0].id if kind == "update" else payload.key)
        if dry_run:
            continue
        try:
            if kind == "delete":
                _delete_bar(board, payload, repository)
            elif kind == "update":
                _update_bar(board, *payload, fields=fields, logins=logins)
            else:
                _create_bar(board, payload, fields, logins, repository)
        except RateLimited:
            log.warning("rate limited, leaving %d bar change(s) for the next run", remaining)
            report.deferred += remaining
            return
        except GraphQLError as exc:
            report.failed += 1
            log.error("bar %s failed: %s", kind, exc)
            continue
        report.bars += 1


def _assignees(owner: str | None, logins: dict[str, str]) -> frozenset[str]:
    return frozenset({logins[owner]}) if owner in logins else frozenset()


def _create_bar(board: Board, rollup: Rollup, fields: ScheduleFields, logins: dict[str, str],
                repository: str | None = None) -> None:
    assignees = _assignees(rollup.owner, logins)
    if repository:
        item, issue = board.create_issue(repository, rollup.title, rollup.body, assignees)
    else:
        item, issue = board.add_draft(rollup.title, rollup.body, assignees)[0], None
    try:
        board.set_text(item, fields.imported, rollup.marker)
    except Exception:
        # Without its marker the bar would be an unmanaged stray; take it back out.
        if issue:
            board.close_issue(issue)
        board.delete_item(item)
        raise
    # From here on the bar is recognised, so the next run repairs anything left unset.
    values = [(fields.owner, board.option_value(fields.owner, rollup.owner))]
    if rollup.task:
        values.append((fields.task, board.option_value(fields.task, rollup.task)))
    board.set_values(item, values)
    if issue:
        board.set_issue_dates(issue, {fields.start: rollup.start, fields.end: rollup.end})


def _update_bar(board: Board, row, changes: dict[str, str], *, fields: ScheduleFields,
                logins: dict[str, str]) -> None:
    is_issue = row.kind == "ISSUE"
    if "title" in changes or "body" in changes:
        owner = changes.get(fields.owner) or row.values.get(fields.owner)
        assignees = _assignees(owner, logins) if "body" in changes else None
        update = board.update_issue if is_issue else board.update_draft
        update(row.content_id, title=changes.get("title"), body=changes.get("body"), assignees=assignees)
    dates = {name: changes[name] for name in (fields.start, fields.end) if name in changes}
    if dates and is_issue:
        dates = {fields.start: changes.get(fields.start) or row.values.get(fields.start),
                 fields.end: changes.get(fields.end) or row.values.get(fields.end)}
        board.set_issue_dates(row.content_id, {k: v for k, v in dates.items() if v})
    for name, value in changes.items():
        if name in ("title", "body", fields.start, fields.end):
            continue
        if name in (fields.owner, fields.task):
            board.set_single_select(row.id, name, value)
        elif name == fields.imported:
            board.set_text(row.id, name, value)


def _delete_bar(board: Board, row, repository: str | None) -> None:
    # Issues cannot be deleted with a project token; a finished bar is closed and taken off the board.
    # Only issues in the bars repository are closed: the marker is an editable field.
    if row.kind == "ISSUE" and not row.closed and repository and row.repository == repository:
        board.close_issue(row.content_id)
    board.delete_item(row.id)


def _apply(board: Board, update: Update, fields: ScheduleFields) -> None:
    if update.field == DATES:
        start, end = update.value.split()
        board.set_issue_dates(update.content_id, {fields.start: start, fields.end: end})
    elif update.field == CLOSE:
        board.close_issue(update.content_id)
    elif update.field == fields.task:
        board.set_single_select(update.item_id, update.field, update.value)
    elif update.field == fields.days:
        board.set_number(update.item_id, update.field, float(update.value))
    else:
        board.set_date(update.item_id, update.field, update.value)
