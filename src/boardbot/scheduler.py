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
from .schedule import ScheduleFields, Update, is_week_lane, plan_schedule, task_rules

log = logging.getLogger(__name__)


@dataclass
class ScheduleReport:
    dated: int = 0
    tasked: int = 0
    measured: int = 0
    failed: int = 0
    deferred: int = 0
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "schedule skipped (fields missing)"
        return (f"dates {self.dated}, tasks {self.tasked}, effort {self.measured}, "
                f"failed {self.failed}, deferred {self.deferred}")


def sync_schedule(board: Board, settings: Settings, *, now: datetime,
                  dry_run: bool = True, fields: ScheduleFields = ScheduleFields()) -> ScheduleReport:
    report = ScheduleReport()
    names = set(board.field_names)
    if not {fields.start, fields.end, fields.task, fields.days} <= names:
        report.skipped = True
        return report

    lanes = [name for name in board.field_names if is_week_lane(name, LANE)]
    wanted = [fields.owner, fields.start, fields.end, fields.task, fields.effort, fields.days, fields.imported, *lanes]
    updates = plan_schedule(board.rows([n for n in wanted if n in names]),
                            lanes=lanes, rules=task_rules(board.options(fields.task), settings.task_aliases),
                            fields=fields, now=now, settle=settings.settle)

    started = time.monotonic()
    for index, update in enumerate(updates):
        remaining = len(updates) - index
        if index >= settings.max_schedule_updates or time.monotonic() - started > settings.time_budget:
            log.info("schedule: leaving %d update(s) for the next run", remaining)
            report.deferred += remaining
            break
        kind = {fields.task: "task", fields.start: "start", fields.end: "end", fields.days: "effort"}[update.field]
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
        else:
            report.dated += 1
    return report


def _apply(board: Board, update: Update, fields: ScheduleFields) -> None:
    if update.field == fields.task:
        board.set_single_select(update.item_id, update.field, update.value)
    elif update.field == fields.days:
        board.set_number(update.item_id, update.field, float(update.value))
    else:
        board.set_date(update.item_id, update.field, update.value)
