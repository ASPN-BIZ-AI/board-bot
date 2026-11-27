"""Operational notices raised as issues in a (private) repository."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from .client import GitHubClient

log = logging.getLogger(__name__)

TOKEN_WARNING_DAYS = 30
TOKEN_NOTICE_TITLE = "[board-bot] BOARD_TOKEN 만료 임박"

_FIND_OPEN = """
query($q: String!) {
  search(type: ISSUE, query: $q, first: 5) { nodes { ... on Issue { title } } }
}"""
_REPOSITORY = """
query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { id } }"""
_USER = "query($login: String!) { user(login: $login) { id } }"
_CREATE = """
mutation($input: CreateIssueInput!) { createIssue(input: $input) { issue { url } } }"""

_TOKEN_BODY = """\
`BOARD_TOKEN` 이 **{expires:%Y-%m-%d}** 에 만료됩니다 ({days}일 남음).

1. github.com → 프로필 → Settings → Developer settings → Personal access tokens →
   Fine-grained tokens → `board-bot` → **Regenerate token**
2. `board-bot` 저장소 → Settings → Secrets and variables → Actions → `BOARD_TOKEN` → Update
3. 이 이슈를 닫습니다.
"""


def days_until(moment: datetime, now: datetime | None = None) -> int:
    return (moment - (now or datetime.now(timezone.utc))).days


def warn_if_token_expiring(client: GitHubClient, repository: str | None,
                           assignee: str | None) -> None:
    expires = client.token_expires_at
    if expires is None:
        return
    days = days_until(expires)
    log.info("token expires in %d day(s)", days)
    if days > TOKEN_WARNING_DAYS or not repository:
        return
    open_once(client, repository, TOKEN_NOTICE_TITLE,
              _TOKEN_BODY.format(expires=expires, days=days), assignee)


def open_once(client: GitHubClient, repository: str, title: str, body: str,
              assignee: str | None) -> None:
    query = f'repo:{repository} is:issue is:open in:title "{title}"'
    found = client.execute(_FIND_OPEN, q=query)["search"]["nodes"]
    if any(node and node.get("title") == title for node in found):
        return

    owner, name = repository.split("/", 1)
    payload = {
        "repositoryId": client.execute(_REPOSITORY, owner=owner, name=name)["repository"]["id"],
        "title": title,
        "body": body,
    }
    if assignee:
        payload["assigneeIds"] = [client.execute(_USER, login=assignee)["user"]["id"]]
    client.execute(_CREATE, input=payload)
    log.info("opened notice in %s", repository)
