"""Pick a task for cards that have none, and add tasks for genuinely new work.

Layers, cheapest and most certain first:

1. Task names and aliases (``schedule.guess_task``).
2. What the board already says: a leading ``[tag]`` that people (or earlier
   runs) consistently filed under one task maps to that task.
3. GitHub Models, when available, reads the titles against the task list.
4. A tag that still matches nothing but keeps coming back becomes a new task,
   named and placed by the model when it can, otherwise under area 9 (신규).
5. Anything left (placeholders, typos, one-offs) goes to the 기타 task.

Only cards without a task are ever touched.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Sequence

from .schedule import OPTION, TAG, TaskRule, guess_task

log = logging.getLogger(__name__)

# WBS area number -> (label used in new task names, option colour)
AREAS: Mapping[int, tuple[str, str]] = {
    1: ("AAA", "BLUE"), 2: ("AI", "ORANGE"), 3: ("세무", "GREEN"), 4: ("변리", "YELLOW"),
    5: ("고객사", "PURPLE"), 6: ("SAP", "RED"), 7: ("사내", "GRAY"), 8: ("휴가", "GRAY"), 9: ("신규", "GRAY"),
}
NEW_AREA = 9
MIN_CARDS_FOR_NEW_TASK = 2
LEARN_MIN_CARDS = 2
LEARN_MIN_SHARE = 0.6
OPTION_LIMIT = 50
OPTION_HEADROOM = 3


def tag_of(title: str) -> str | None:
    match = TAG.match(title)
    if not match:
        return None
    tag = re.sub(r"\s+", " ", match[1]).strip().lower()
    return tag or None


def learn_tags(examples: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Map a leading [tag] to the task it is (nearly) always filed under."""
    seen: dict[str, Counter] = defaultdict(Counter)
    for title, task in examples:
        if (tag := tag_of(title)) and task:
            seen[tag][task] += 1
    learned = {}
    for tag, tasks in seen.items():
        task, count = tasks.most_common(1)[0]
        total = sum(tasks.values())
        if total >= LEARN_MIN_CARDS and count / total >= LEARN_MIN_SHARE:
            learned[tag] = task
    return learned


@dataclass(frozen=True)
class NewTask:
    name: str
    color: str
    tag: str


@dataclass
class Suggestion:
    """What a model said about one title: an existing task, a new one, or nothing."""
    task: str | None = None
    new_area: int | None = None
    new_name: str | None = None


Advisor = Callable[[Sequence[str], Sequence[str]], Mapping[str, Suggestion]]


@dataclass
class Outcome:
    tasks: dict[str, str] = field(default_factory=dict)   # title -> task
    new: list[NewTask] = field(default_factory=list)
    source: Counter = field(default_factory=Counter)


def next_name(area: int, topic: str, existing: Sequence[str]) -> str:
    numbers = [int(parts["code"].split(".")[1]) for name in existing
               if (parts := OPTION.match(name)) and parts["code"].split(".")[0] == str(area)
               and "." in parts["code"]]
    label = AREAS.get(area, AREAS[NEW_AREA])[0]
    return f"{area}.{max(numbers, default=0) + 1} {label} - {topic.strip()}"


def fallback_task(options: Sequence[str]) -> str | None:
    """The catch-all task ("7.2 사내 · 기타") that meaningless titles go to."""
    return next((name for name in options if (parts := OPTION.match(name)) and parts["task"].strip() == "기타"),
                None)


def classify(titles: Sequence[str], *, rules: Sequence[TaskRule], options: Sequence[str],
             examples: Iterable[tuple[str, str]], advisor: Advisor | None = None) -> Outcome:
    outcome = Outcome()
    learned = learn_tags(examples)
    pending: list[str] = []
    for title in dict.fromkeys(titles):
        if task := guess_task(title, rules):
            outcome.tasks[title] = task
            outcome.source["names"] += 1
        elif (tag := tag_of(title)) and tag in learned:
            outcome.tasks[title] = learned[tag]
            outcome.source["learned"] += 1
        else:
            pending.append(title)

    advice: Mapping[str, Suggestion] = {}
    if pending and advisor is not None:
        try:
            advice = advisor(pending, options)
        except Exception as exc:  # the model is a bonus, never a dependency
            log.warning("task advisor unavailable: %s", type(exc).__name__)
    known = set(options)
    still: list[str] = []
    for title in pending:
        suggestion = advice.get(title)
        if suggestion and suggestion.task in known:
            outcome.tasks[title] = suggestion.task
            outcome.source["model"] += 1
        else:
            still.append(title)

    # Recurring unknown work becomes a task of its own.
    by_tag: dict[str, list[str]] = defaultdict(list)
    for title in still:
        if tag := tag_of(title):
            by_tag[tag].append(title)
    room = OPTION_LIMIT - OPTION_HEADROOM - len(options)
    names = list(options)
    for tag, group in sorted(by_tag.items(), key=lambda item: -len(item[1])):
        if len(group) < MIN_CARDS_FOR_NEW_TASK:
            continue
        if room <= 0:
            outcome.source["no_room"] += len(group)
            continue
        hint = next((advice[t] for t in group if t in advice and advice[t].new_area), None)
        area = hint.new_area if hint and hint.new_area in AREAS else NEW_AREA
        topic = (hint.new_name if hint and hint.new_name else TAG.match(group[0])[1]).strip()
        name = next_name(area, topic, names)
        names.append(name)
        room -= 1
        outcome.new.append(NewTask(name=name, color=AREAS[area][1], tag=tag))
        for title in group:
            outcome.tasks[title] = name
        outcome.source["new"] += len(group)

    # Whatever is left is either meaningless or a one-off: file it under 기타.
    if other := fallback_task(options):
        for title in still:
            if title not in outcome.tasks:
                outcome.tasks[title] = other
                outcome.source["other"] += 1
    return outcome
