"""Ask GitHub Models which task a card title belongs to.

Runs inside GitHub Actions with the workflow token (``models: read``). Only card
titles and the task list are sent; nothing is logged beyond counts.
"""
from __future__ import annotations

import json
import logging
import urllib.request
from typing import Mapping, Sequence

from .classify import AREAS, Suggestion

log = logging.getLogger(__name__)

ENDPOINT = "https://models.github.ai/inference/chat/completions"
MODEL = "openai/gpt-4.1-mini"
BATCH = 40

_SYSTEM = """You file weekly work-log card titles (Korean, sometimes English) into a team's task list.
For each numbered title answer with one of:
- {"task": "<exact task name from the list>"} when it clearly belongs to that task;
- {"new": {"area": <area number>, "name": "<short Korean topic, 2-12 chars>"}} when it is real, specific
  work (a client, product or project) that no task covers;
- {"task": "<the 기타 task from the list>"} when the title is meaningless, a placeholder, a typo or too vague.
Never invent task names for "task". Reply with a single JSON object mapping each number to its answer."""


class GitHubModelsAdvisor:
    def __init__(self, token: str, *, model: str = MODEL, timeout: float = 45) -> None:
        self._token = token
        self._model = model
        self._timeout = timeout
        self.calls = 0

    def __call__(self, titles: Sequence[str], options: Sequence[str]) -> Mapping[str, Suggestion]:
        result: dict[str, Suggestion] = {}
        for start in range(0, len(titles), BATCH):
            chunk = list(titles[start:start + BATCH])
            result.update(self._ask(chunk, options))
        return result

    def _ask(self, titles: list[str], options: Sequence[str]) -> dict[str, Suggestion]:
        areas = ", ".join(f"{number} {label}" for number, (label, _) in AREAS.items())
        prompt = (f"Areas: {areas}\nTasks:\n" + "\n".join(f"- {name}" for name in options)
                  + "\n\nTitles:\n" + "\n".join(f"{i}. {title}" for i, title in enumerate(titles)))
        body = json.dumps({
            "model": self._model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": prompt}],
        }).encode()
        request = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self.calls += 1
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            payload = json.load(response)
        answers = json.loads(payload["choices"][0]["message"]["content"])
        return {titles[int(key)]: _suggestion(value) for key, value in answers.items()
                if str(key).isdigit() and int(key) < len(titles) and isinstance(value, dict)}


def _suggestion(value: dict) -> Suggestion:
    new = value.get("new")
    if isinstance(new, dict):
        try:
            area = int(new.get("area"))
        except (TypeError, ValueError):
            area = None
        name = str(new.get("name") or "").strip()[:20] or None
        return Suggestion(new_area=area, new_name=name)
    task = value.get("task")
    return Suggestion(task=str(task) if task else None)
