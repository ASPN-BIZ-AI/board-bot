"""Command line entry point: ``python -m boardbot [--apply]``."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timezone

from . import __version__
from .board import Board
from .client import GitHubClient, GraphQLError, RateLimited
from .config import ConfigError, load_settings
from .notices import open_once, warn_if_token_expiring
from .planner import Kind, build_plan
from .meeting import MeetingReport, sync_meetings
from .presence import PresenceReport, reset_presence
from .scheduler import ScheduleReport, sync_schedule
from .sync import Report, Synchronizer
from .weekly import WeeklyReport, sync_weeks

log = logging.getLogger("boardbot")


def _write_summary(report: Report, schedule: ScheduleReport, weeks: WeeklyReport, applied: bool) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    mode = "applied" if applied else "dry run"
    with open(path, "a", encoding="utf-8") as summary:
        summary.write(f"### Board sync ({mode})\n\n{report.summary()}\n\n{weeks.summary()}\n\n{schedule.summary()}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="boardbot", description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="write changes (default is a dry run)")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)-7s %(message)s")
    try:
        settings = load_settings()
    except ConfigError as exc:
        log.error("configuration: %s", exc)
        return 2

    client = GitHubClient(settings.token)
    try:
        board = Board(client, settings.organization, settings.project_number)
        candidates = board.scan(settings.fields.imported, settings.backfill_limit,
                                bars=bool(settings.bars_repository),
                                owner_field=settings.fields.owner, week_field=settings.fields.week)
        plan = build_plan(board.items(candidates), settings.members,
                          fields=settings.fields, field_names=board.field_names,
                          now=datetime.now(timezone.utc), settle=settings.settle,
                          bars_repository=settings.bars_repository,
                          organization=settings.organization,
                          inbox_repositories=settings.inbox_repositories)
    except RateLimited:
        log.warning("rate limited while reading the board; will retry next run")
        return 0
    except GraphQLError as exc:
        log.error("could not read the board: %s", exc)
        return 1

    log.info("%d candidate(s): %d to convert, %d to assign, %d to claim, %d settling (%d owner to fill)",
             len(candidates), plan.count(Kind.CONVERT), plan.count(Kind.ASSIGN), plan.count(Kind.CLAIM),
             plan.settling, plan.count(Kind.OWNER))
    report = Synchronizer(board, settings, dry_run=not args.apply).run(plan)
    log.info(report.summary())

    # Week columns first, so cards added under a 주간 column have their 주차 before the schedule reads it.
    try:
        notify = None
        if settings.notice_repository:
            def notify(title: str, body: str) -> None:
                open_once(client, settings.notice_repository, title, body, settings.notice_assignee)
        weeks = sync_weeks(board, now=datetime.now(timezone.utc), days_off=settings.days_off,
                           dry_run=not args.apply, notify=notify)
    except RateLimited:
        log.warning("rate limited while syncing week columns; will retry next run")
        weeks = WeeklyReport(deferred=1)
    except (GraphQLError, RuntimeError) as exc:
        log.error("could not sync week columns: %s", exc)
        weeks = WeeklyReport(failed=1)
    log.info(weeks.summary())

    try:
        schedule = sync_schedule(board, settings, now=datetime.now(timezone.utc), dry_run=not args.apply)
    except RateLimited:
        log.warning("rate limited while reading the schedule; will retry next run")
        schedule = ScheduleReport(skipped=True)
    except GraphQLError as exc:
        log.error("could not update the schedule: %s", exc)
        schedule = ScheduleReport(failed=1)
    log.info(schedule.summary())
    _write_summary(report, schedule, weeks, args.apply)

    presence = PresenceReport(skipped=True)
    if settings.presence_project:
        try:
            presence = reset_presence(client, settings.organization, settings.presence_project,
                                      now=datetime.now(timezone.utc), dry_run=not args.apply)
        except RateLimited:
            log.warning("rate limited while resetting the in/out board; will retry next run")
        except (GraphQLError, RuntimeError) as exc:
            log.error("could not reset the in/out board: %s", exc)
            presence = PresenceReport(failed=1)
        log.info(presence.summary())

    meetings = MeetingReport(skipped=True)
    if settings.meeting_project:
        try:
            meetings = sync_meetings(client, settings.organization, settings.meeting_project,
                                     people={m.login: m.name for m in settings.members.values()},
                                     now=datetime.now(timezone.utc), dry_run=not args.apply,
                                     notify=notify if args.apply else None)
        except RateLimited:
            log.warning("rate limited while updating the meeting board; will retry next run")
        except (GraphQLError, RuntimeError) as exc:
            log.error("could not update the meeting board: %s", exc)
            meetings = MeetingReport(failed=1)
        log.info(meetings.summary())

    try:
        warn_if_token_expiring(client, settings.notice_repository, settings.notice_assignee)
    except GraphQLError as exc:
        log.warning("token check skipped: %s", exc)

    return 1 if report.failed or schedule.failed or weeks.failed or presence.failed or meetings.failed else 0


if __name__ == "__main__":
    sys.exit(main())
