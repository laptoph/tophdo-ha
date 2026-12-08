"""Decides what the Cookidoo sync has to do. No network, no Home Assistant.

Ported from dtoph (cookidoo_sync.py). A task belongs to a Cookidoo item through its
external_ref "cookidoo:<uid>"; tasks with source "cookidoo" were created by the sync,
all others were only linked and are never completed by it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import re
from typing import Any

REF = "cookidoo:"
SOURCE = "cookidoo"
SEVERAL = "Mehrere Rezepte"
# The app shows the first line of the notes as amount if it is at most this long.
AMOUNT_MAX = 24
LABEL_MAX = 20
SECTION_MAX = 100

type Task = dict[str, Any]


@dataclass(frozen=True)
class Item:
    """An item on the Cookidoo shopping list."""

    uid: str
    name: str
    amount: str = ""
    entity_id: str = ""
    done: bool = False


@dataclass(frozen=True)
class Recipe:
    """A recipe on the shopping list with (name, amount) of its ingredients."""

    name: str
    ingredients: tuple[tuple[str, str], ...]


@dataclass
class Plan:
    """Steps for both sides."""

    create: list[Item] = field(default_factory=list)
    link: list[tuple[Item, Task]] = field(default_factory=list)
    # Completed or deleted in TOphDO, still open in Cookidoo.
    tick: list[Item] = field(default_factory=list)
    # Completed or removed in Cookidoo, still open in TOphDO.
    complete: list[Task] = field(default_factory=list)


def norm(text: str | None) -> str:
    """Compare names without case and extra spaces."""
    return " ".join((text or "").lower().split())


def task_amount(task: Task) -> str:
    """Return the amount of a shopping task the way the app shows it."""
    first = (task["notes"] or "").split("\n", 1)[0].strip()
    return first if len(first) <= AMOUNT_MAX else ""


def task_uid(task: Task) -> str | None:
    """Return the Cookidoo uid a task belongs to."""
    ref = task["external_ref"] or ""
    return ref[len(REF) :] if ref.startswith(REF) else None


def find_match(item: Item, tasks: Iterable[Task]) -> Task | None:
    """Find a task for the same thing: same amount, or one side has none."""
    same = [t for t in tasks if norm(t["title"]) == norm(item.name)]
    amount = norm(item.amount)
    for task in same:
        if norm(task_amount(task)) == amount:
            return task
    for task in same:
        if not amount or not task_amount(task):
            return task
    return None


def plan_items(
    items: list[Item],
    open_tasks: list[Task],
    other_refs: Mapping[str, bool],
    paired: set[str] | None,
    gone: set[str],
) -> Plan:
    """Compare both sides.

    other_refs: uid -> "is closed" for tasks that are not in open_tasks.
    paired: uids that were open on both sides after the last run. Only these may be
        completed in TOphDO, so a task reopened in the app stays open. None: no run yet.
    gone: uids that have been missing in Cookidoo long enough to be believed.
    """
    plan = Plan()
    by_uid = {uid: t for t in open_tasks if (uid := task_uid(t))}
    # A task with any reference already belongs to something else.
    free = [t for t in open_tasks if not t["external_ref"]]
    for item in items:
        if item.done or item.uid in by_uid:
            continue
        if item.uid in other_refs:
            if other_refs[item.uid]:
                plan.tick.append(item)
        elif match := find_match(item, free):
            free.remove(match)
            plan.link.append((item, match))
        else:
            plan.create.append(item)
    finished = {i.uid for i in items if i.done} | gone
    plan.complete = [
        task
        for uid, task in by_uid.items()
        if task["source"] == SOURCE
        and uid in finished
        and (paired is None or uid in paired)
    ]
    return plan


def recipe_names(item: Item, recipes: Iterable[Recipe]) -> list[str]:
    """Return the recipes an item belongs to.

    Cookidoo's ingredient ids are the same in every recipe, so name and amount decide,
    or the name alone if no amount fits.
    """
    exact: list[str] = []
    by_name: list[str] = []
    for recipe in recipes:
        for name, amount in recipe.ingredients:
            if norm(name) != norm(item.name):
                continue
            if recipe.name not in by_name:
                by_name.append(recipe.name)
            if norm(amount) == norm(item.amount) and recipe.name not in exact:
                exact.append(recipe.name)
    return exact or by_name


def recipe_labels(names: Iterable[str]) -> list[str]:
    """Return short labels: the first word of each recipe."""
    labels: list[str] = []
    for name in names:
        word = re.split(r"[\s,;:()/]+", name.strip())[0]
        label = word.strip("-.!?\"'")[:LABEL_MAX]
        if label and label not in labels:
            labels.append(label)
    return labels


def target_section(names: list[str]) -> str | None:
    """Return the section for an item."""
    if not names:
        return None
    return SEVERAL if len(names) > 1 else names[0].strip()[:SECTION_MAX].strip() or None
