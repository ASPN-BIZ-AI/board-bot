"""Runtime configuration.

Everything organisation-specific comes from the environment so that the
repository itself carries no member data. See README for the variables.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import timedelta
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


@dataclass(frozen=True)
class Settings:
    token: str
    organization: str
    project_number: int
    members: Mapping[str, Member]
    fields: Fields = field(default_factory=Fields)
    task_aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    models_token: str | None = None
    notice_repository: str | None = None
    notice_assignee: str | None = None
    settle: timedelta = timedelta(minutes=2)
    max_conversions: int = 100
    max_schedule_updates: int = 300
    max_rollup_changes: int = 60
    time_budget: float = 300.0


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
        models_token=env.get("MODELS_TOKEN") or None,
        notice_repository=env.get("BOARD_NOTICE_REPO") or None,
        notice_assignee=env.get("BOARD_NOTICE_ASSIGNEE") or None,
    )
