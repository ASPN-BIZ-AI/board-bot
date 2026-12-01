"""Pick a task for cards that have none, and add tasks for genuinely new work.

Layers, cheapest and most certain first:

1. Task names and aliases (``schedule.guess_task``).
2. What the board already says: a leading ``[tag]`` that people (or earlier
   runs) consistently filed under one task maps to that task.
3. A tag that still matches nothing but keeps coming back becomes a new task
   under area 9 (신규), named after the tag. Weekly cards arrive one at a time,
   so earlier cards with the same tag that were parked under 기타 count too and
   move to the new task with it.
4. Anything left (placeholders, typos, one-offs) goes to the 기타 task.

Only cards without a task are ever touched.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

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
class Outcome:
    tasks: dict[str, str] = field(default_factory=dict)   # title -> task
    new: list[NewTask] = field(default_factory=list)
    moved: dict[str, str] = field(default_factory=dict)  # parked title -> new task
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
             examples: Iterable[tuple[str, str]], parked: Iterable[str] = ()) -> Outcome:
    """``parked`` are titles of cards currently filed under the 기타 task."""
    outcome = Outcome()
    other = fallback_task(options)
    # 기타 is where unknown work waits, not evidence of where a tag belongs.
    learned = learn_tags((title, task) for title, task in examples if task != other)
    unplaced: list[str] = []
    for title in dict.fromkeys(titles):
        if task := guess_task(title, rules):
            outcome.tasks[title] = task
            outcome.source["names"] += 1
        elif (tag := tag_of(title)) and tag in learned:
            outcome.tasks[title] = learned[tag]
            outcome.source["learned"] += 1
        else:
            unplaced.append(title)

    # Recurring unknown work becomes a task of its own.
    by_tag: dict[str, list[str]] = defaultdict(list)
    for title in unplaced:
        if tag := tag_of(title):
            by_tag[tag].append(title)
    waiting: dict[str, list[str]] = defaultdict(list)
    for title in dict.fromkeys(parked):
        if (tag := tag_of(title)) in by_tag:
            waiting[tag].append(title)
    room = OPTION_LIMIT - OPTION_HEADROOM - len(options)
    names = list(options)
    for tag, group in sorted(by_tag.items(), key=lambda item: -len(item[1]) - len(waiting[item[0]])):
        if len(group) + len(waiting[tag]) < MIN_CARDS_FOR_NEW_TASK:
            continue
        if room <= 0:
            outcome.source["no_room"] += len(group)
            continue
        name = next_name(NEW_AREA, TAG.match((waiting[tag] or group)[0])[1], names)
        names.append(name)
        room -= 1
        outcome.new.append(NewTask(name=name, color=AREAS[NEW_AREA][1], tag=tag))
        for title in group:
            outcome.tasks[title] = name
        outcome.source["new"] += len(group)
        for title in waiting[tag]:
            outcome.moved[title] = name
        outcome.source["moved"] += len(waiting[tag])

    # Whatever is left is either meaningless or a one-off: file it under 기타.
    if other:
        for title in unplaced:
            if title not in outcome.tasks:
                outcome.tasks[title] = other
                outcome.source["other"] += 1
    return outcome
