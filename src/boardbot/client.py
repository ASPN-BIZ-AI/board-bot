"""Minimal GitHub GraphQL client (standard library only)."""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

log = logging.getLogger(__name__)

ENDPOINT = "https://api.github.com/graphql"
_EXPIRY_HEADER = "github-authentication-token-expiration"


class GraphQLError(Exception):
    """The API returned an error for this request."""


class RateLimited(GraphQLError):
    """Primary or secondary rate limit hit; the caller should stop for now."""


class GitHubClient:
    def __init__(self, token: str, *, timeout: float = 30, retries: int = 3,
                 user_agent: str = "board-bot") -> None:
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": user_agent,
        }
        self._timeout = timeout
        self._retries = retries
        self.token_expires_at: datetime | None = None

    def execute(self, query: str, **variables: Any) -> dict[str, Any]:
        payload = json.dumps({"query": query, "variables": variables}).encode()
        for attempt in range(1, self._retries + 1):
            request = urllib.request.Request(ENDPOINT, data=payload, headers=self._headers)
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as response:
                    self._record_expiry(response.headers.get(_EXPIRY_HEADER))
                    body = json.load(response)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:500]
                if exc.code in (403, 429) and "rate limit" in detail.lower():
                    raise RateLimited(f"HTTP {exc.code}") from None
                if exc.code >= 500 and attempt < self._retries:
                    self._backoff(attempt, f"HTTP {exc.code}")
                    continue
                raise GraphQLError(f"HTTP {exc.code}: {detail}") from None
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < self._retries:
                    self._backoff(attempt, str(exc))
                    continue
                raise GraphQLError(f"network error: {exc}") from None

            errors = body.get("errors") or []
            if any(error.get("type") == "RATE_LIMITED" for error in errors):
                raise RateLimited("GraphQL rate limit")
            if errors:
                raise GraphQLError("; ".join(error.get("message", "") for error in errors))
            return body["data"]
        raise AssertionError("unreachable")

    def _backoff(self, attempt: int, reason: str) -> None:
        delay = 2 ** attempt
        log.warning("transient failure (%s), retrying in %ss", reason, delay)
        time.sleep(delay)

    def _record_expiry(self, value: str | None) -> None:
        # e.g. "2027-11-28 01:56:18 UTC" or "2027-11-28 10:56:18 +0900"
        if not value or self.token_expires_at:
            return
        value = value.replace(" UTC", " +0000")
        try:
            self.token_expires_at = datetime.strptime(value, "%Y-%m-%d %H:%M:%S %z")
        except ValueError:
            log.debug("unrecognised token expiry header: %s", value)
