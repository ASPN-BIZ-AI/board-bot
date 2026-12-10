"""Apply a plan to the board."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from .board import Board
from .client import GraphQLError, RateLimited
from .config import Settings
from .planner import Action, Kind, Plan

log = logging.getLogger(__name__)


@dataclass
class Report:
    converted: int = 0
    assigned: int = 0
    claimed: int = 0
    owners: int = 0
    failed: int = 0
    deferred: int = 0
    settling: int = 0

    def summary(self) -> str:
        return (f"converted {self.converted}, assigned {self.assigned}, claimed {self.claimed}, "
                f"owners filled {self.owners}, "
                f"failed {self.failed}, deferred {self.deferred}, settling {self.settling}")


class Synchronizer:
    def __init__(self, board: Board, settings: Settings, *, dry_run: bool = True) -> None:
        self._board = board
        self._settings = settings
        self._dry_run = dry_run

    def run(self, plan: Plan) -> Report:
        report = Report(settling=plan.settling)
        started = time.monotonic()
        conversions = 0

        for index, action in enumerate(plan.actions):
            remaining = len(plan.actions) - index
            if time.monotonic() - started > self._settings.time_budget:
                log.info("time budget reached, leaving %d item(s) for the next run", remaining)
                report.deferred += remaining
                break
            if action.kind is Kind.CONVERT and conversions >= self._settings.max_conversions:
                report.deferred += 1
                continue

            log.info("%s %s", action.kind.value, action.item.id)
            if self._dry_run:
                continue
            try:
                if action.kind is Kind.CONVERT:
                    self._convert(action)
                    conversions += 1
                    report.converted += 1
                elif action.kind is Kind.CLAIM:
                    self._claim(action)
                    report.claimed += 1
                elif action.kind is Kind.OWNER:
                    if self._board.option_id(self._settings.fields.owner, action.member.name):
                        self._board.set_single_select(action.item.id, self._settings.fields.owner,
                                                      action.member.name)
                        report.owners += 1
                else:
                    self._board.add_assignees(action.item.content_id,
                                              frozenset({action.member.login}))
                    report.assigned += 1
            except RateLimited:
                log.warning("rate limited, leaving %d item(s) for the next run", remaining)
                report.deferred += remaining
                break
            except GraphQLError as exc:
                report.failed += 1
                log.error("failed on %s: %s", action.item.id, exc)
        return report

    def _claim(self, action: Action) -> None:
        board, fields, member = self._board, self._settings.fields, action.member
        # Values first: they live on the board item, which survives the transfer.
        if board.option_id(fields.owner, member.name):
            board.set_single_select(action.item.id, fields.owner, member.name)
        if action.fill_team and board.option_id(fields.team, member.team):
            board.set_single_select(action.item.id, fields.team, member.team)
        if not action.item.assignees:
            board.add_assignees(action.item.content_id, frozenset({member.login}))
        if action.repository:
            board.transfer_issue(action.item.content_id, action.repository)

    def _convert(self, action: Action) -> None:
        board, fields, member = self._board, self._settings.fields, action.member
        if member is not None:
            if action.fill_owner and board.option_id(fields.owner, member.name):
                board.set_single_select(action.item.id, fields.owner, member.name)
            if action.fill_team and board.option_id(fields.team, member.team):
                board.set_single_select(action.item.id, fields.team, member.team)
            if member.login not in action.item.assignees:
                board.set_draft_assignees(action.item.content_id,
                                          action.item.assignees | {member.login})

        issue = board.convert(action.item.id, action.repository)
        # Draft assignees normally carry over; make sure they did.
        if member is not None and member.login not in issue.assignees:
            board.add_assignees(issue.id, frozenset({member.login}))
        if action.close:
            board.close_issue(issue.id)
