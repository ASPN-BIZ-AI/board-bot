"""Runtime configuration.

Everything organisation-specific comes from the environment so that the
repository itself carries no member data. See README for the variables.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Mapping


class ConfigError(Exception):
    """Raised when required configuration is missing or malformed."""


@dataclass(frozen=True)
class Member:
    name: str
    login: str
    team: str
    repository: str


@dataclass(frozen=True)
class Fields:
    owner: str = "작성자"
    team: str = "팀"
    imported: str = "이관 ID"
    week: str = "주차"


@dataclass(frozen=True)
class Settings:
    token: str
    organization: str
    project_number: int
    members: Mapping[str, Member]
    fields: Fields = field(default_factory=Fields)
    task_aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    notice_repository: str | None = None
    notice_assignee: str | None = None
    settle: timedelta = timedelta(minutes=2)
    max_conversions: int = 100
    max_schedule_updates: int = 300
    max_rollup_changes: int = 60
    time_budget: float = 300.0
    # Old drafts (imported weekly cards, roadmap bars) converted per run; 0 leaves them as they are.
    backfill_limit: int = 0
    # Repository that holds the roadmap bars as issues; unset keeps bars as drafts.
    bars_repository: str | None = None
    # Company days off on top of weekends and public holidays (week columns use the last working day).
    days_off: tuple[date, ...] = ()
    # In/out board (separate project) reset every night; unset disables it.
    presence_project: int | None = None
    # Meeting board (separate project) kept filled in; unset disables it.
    meeting_project: int | None = None
    # Shared repositories a weekly card may be opened in by mistake; claimed issues there are
    # moved to the author's team repository. Team repositories are always allowed as sources.
    inbox_repositories: tuple[str, ...] = ()


def parse_members(raw: str) -> dict[str, Member]:
    """Parse ``{"name": {"login": ..., "team": ..., "repository": ...}}``."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"BOARD_MEMBERS is not valid JSON: {exc.msg}") from None
    if not isinstance(data, dict) or not data:
        raise ConfigError("BOARD_MEMBERS must be a non-empty object")

    members: dict[str, Member] = {}
    for name, entry in data.items():
        try:
            members[name] = Member(
                name=name,
                login=entry["login"],
                team=entry["team"],
                repository=entry["repository"],
            )
        except (KeyError, TypeError):
            raise ConfigError(
                "each BOARD_MEMBERS entry needs login, team and repository"
            ) from None
    return members


def parse_aliases(raw: str) -> dict[str, tuple[str, ...]]:
    """Parse ``{"2.2": ["alias", ...]}`` (WBS code -> extra keywords)."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"BOARD_TASK_KEYWORDS is not valid JSON: {exc.msg}") from None
    if not isinstance(data, dict) or not all(
            isinstance(v, list) and all(isinstance(w, str) for w in v) for v in data.values()):
        raise ConfigError('BOARD_TASK_KEYWORDS must look like {"2.2": ["word", ...]}')
    return {str(code): tuple(words) for code, words in data.items()}


def _require(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is not set")
    return value


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    try:
        project_number = int(_require(env, "BOARD_PROJECT_NUMBER"))
    except ValueError:
        raise ConfigError("BOARD_PROJECT_NUMBER must be an integer") from None

    return Settings(
        token=_require(env, "BOARD_TOKEN"),
        organization=_require(env, "BOARD_ORG"),
        project_number=project_number,
        members=parse_members(_require(env, "BOARD_MEMBERS")),
        task_aliases=parse_aliases(env.get("BOARD_TASK_KEYWORDS", "")),
        notice_repository=env.get("BOARD_NOTICE_REPO") or None,
        notice_assignee=env.get("BOARD_NOTICE_ASSIGNEE") or None,
        backfill_limit=_int(env, "BOARD_BACKFILL_LIMIT"),
        bars_repository=env.get("BOARD_BARS_REPO") or None,
        days_off=parse_days(env.get("BOARD_DAYS_OFF", "")),
        presence_project=_int(env, "BOARD_PRESENCE_PROJECT_NUMBER") or None,
        meeting_project=_int(env, "BOARD_MEETING_PROJECT_NUMBER") or None,
        inbox_repositories=tuple(name.strip() for name in env.get("BOARD_INBOX_REPOS", "").split(",")
                                 if name.strip()),
    )


def parse_days(raw: str) -> tuple[date, ...]:
    """Parse ISO dates separated by commas, spaces or new lines."""
    days = []
    for token in raw.replace(",", " ").split():
        try:
            days.append(date.fromisoformat(token))
        except ValueError:
            raise ConfigError(f"BOARD_DAYS_OFF has an invalid date: {token!r}") from None
    return tuple(sorted(set(days)))


def _int(env: Mapping[str, str], name: str) -> int:
    raw = env.get(name, "").strip() or "0"
    try:
        return max(0, int(raw))
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
