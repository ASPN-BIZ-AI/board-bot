"""Nightly reset of the in/out board.

The in/out board is a separate project with one draft card per person. People
drag their card to a status column (외근, 출장, …) when they leave and back to
the office column when they return. Cards that were left out are reset once a
day: after the cutoff (21:00 KST) a card not touched since the cutoff goes back
to the office column and its trip fields are cleared, unless its end date is
still ahead (multi-day trips and leave stay until the evening of the end date).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable

from .client import GitHubClient

log = logging.getLogger(__name__)

LOCAL = timezone(timedelta(hours=9))
CUTOFF = time(21, 0)


@dataclass(frozen=True)
class PresenceFields:
    status: str = "Status"
    home: str = "사무실"
    end: str = "종료일"
    cleared: tuple[str, ...] = ("행선지", "내용", "복귀", "시작일", "종료일")


@dataclass(frozen=True)
class Card:
    item: str
    status: str | None
    end: date | None
    updated: datetime


@dataclass
class PresenceReport:
    reset: int = 0
    failed: int = 0
    skipped: bool = False

    def summary(self) -> str:
        if self.skipped:
            return "in/out board: skipped"
        return f"in/out board: {self.reset} reset, {self.failed} failed"


def last_cutoff(now: datetime) -> datetime:
    """The most recent nightly cutoff at or before ``now``."""
    local = now.astimezone(LOCAL)
    cutoff = datetime.combine(local.date(), CUTOFF, tzinfo=LOCAL)
    return cutoff if local >= cutoff else cutoff - timedelta(days=1)


def due(card: Card, now: datetime, home: str = PresenceFields.home) -> bool:
    if not card.status or card.status == home:
        return False
    cutoff = last_cutoff(now)
    if card.updated >= cutoff:
        return False
    return not (card.end and card.end > cutoff.date())


_ITEMS = """
query($org: String!, $number: Int!, $after: String) {
  organization(login: $org) { projectV2(number: $number) {
    id
    fields(first: 50) { nodes {
      ... on ProjectV2FieldCommon { id name }
      ... on ProjectV2SingleSelectField { options { id name } }
    } }
    items(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id isArchived updatedAt fieldValues(first: 20) { nodes {
        ... on ProjectV2ItemFieldSingleSelectValue { name field { ... on ProjectV2FieldCommon { name } } }
        ... on ProjectV2ItemFieldDateValue { date field { ... on ProjectV2FieldCommon { name } } }
      } } }
    }
  } }
}"""
_SET = """
mutation($p: ID!, $i: ID!, $f: ID!, $o: String!) {
  updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f,
                                        value: {singleSelectOptionId: $o}}) { clientMutationId }
}"""
_CLEAR = """
mutation($p: ID!, $i: ID!, $f: ID!) {
  clearProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f}) { clientMutationId }
}"""


def _cards(nodes: Iterable[dict], fields: PresenceFields) -> list[Card]:
    cards = []
    for node in nodes:
        if node.get("isArchived"):
            continue
        values = {v["field"]["name"]: v.get("name") or v.get("date")
                  for v in node["fieldValues"]["nodes"] if v and v.get("field")}
        end = values.get(fields.end)
        cards.append(Card(node["id"], values.get(fields.status),
                          date.fromisoformat(end) if end else None,
                          datetime.fromisoformat(node["updatedAt"].replace("Z", "+00:00"))))
    return cards


def reset_presence(client: GitHubClient, organization: str, number: int, *, now: datetime,
                   dry_run: bool, fields: PresenceFields = PresenceFields()) -> PresenceReport:
    report = PresenceReport()
    project, nodes, after = None, [], None
    while True:
        data = client.execute(_ITEMS, org=organization, number=number, after=after)
        project = data["organization"]["projectV2"]
        if project is None:
            raise RuntimeError(f"in/out project {number} not found")
        nodes += project["items"]["nodes"]
        page = project["items"]["pageInfo"]
        if not page["hasNextPage"]:
            break
        after = page["endCursor"]

    ids = {f["name"]: f for f in project["fields"]["nodes"] if f}
    status = ids.get(fields.status)
    home = next((o["id"] for o in (status or {}).get("options", []) if o["name"] == fields.home), None)
    if not status or not home:
        raise RuntimeError(f"in/out project needs field {fields.status!r} with option {fields.home!r}")
    cleared = [ids[name]["id"] for name in fields.cleared if name in ids]

    for card in _cards(nodes, fields):
        if not due(card, now, fields.home):
            continue
        report.reset += 1
        if dry_run:
            continue
        try:
            client.execute(_SET, p=project["id"], i=card.item, f=status["id"], o=home)
            for field_id in cleared:
                client.execute(_CLEAR, p=project["id"], i=card.item, f=field_id)
        except Exception as exc:  # keep going; the next run retries
            report.reset -= 1
            report.failed += 1
            log.warning("in/out reset failed: %s", exc)
    return report
