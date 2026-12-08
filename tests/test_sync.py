"""The decisions of the Cookidoo sync, ported from dtoph."""

from __future__ import annotations

from typing import Any

from custom_components.tophdo.sync import (
    SEVERAL,
    Item,
    Plan,
    Recipe,
    plan_items,
    recipe_labels,
    recipe_names,
    target_section,
)

from .conftest import task


def own(uid: str, title: str = "Zwiebeln", **extra: Any) -> dict[str, Any]:
    """Return a task created by the sync."""
    return task(
        f"t{uid}", title, external_ref=f"cookidoo:{uid}", source="cookidoo", **extra
    )


def linked(uid: str, title: str = "Zwiebeln") -> dict[str, Any]:
    """Return the user's own task that was linked."""
    return own(uid, title) | {"source": "app"}


def plan(
    items: list[Item],
    tasks: list[dict[str, Any]],
    other: dict[str, bool] | None = None,
    paired: set[str] | None = None,
    gone: set[str] | None = None,
) -> Plan:
    """Call the planner with defaults."""
    return plan_items(items, tasks, other or {}, paired, gone or set())


def test_new_is_created_or_linked_by_name() -> None:
    """The same name is not added twice."""
    result = plan([Item("1", "Zwiebeln"), Item("2", "Milch")], [task("t9", "milch ")])
    assert [i.uid for i in result.create] == ["1"]
    assert [(i.uid, t["id"]) for i, t in result.link] == [("2", "t9")]


def test_link_respects_amounts() -> None:
    """2 l of milk are not 1 l of milk, but fit a milk without amount."""
    one, none = task("t1", "Milch", notes="1 l"), task("t0", "Milch")
    two = Item("2", "Milch", "2 l")
    assert plan([two], [one]).create == [two]
    assert plan([two], [one, none]).link == [(two, none)]
    assert plan([Item("1", "Milch", "1 L")], [none, one]).link[0][1] == one
    assert plan([Item("3", "Milch")], [one]).link[0][1] == one


def test_one_task_is_linked_only_once() -> None:
    """Two equal items need two tasks; a task with a reference is taken."""
    items = [Item("1", "Butter", "150 g"), Item("2", "Butter", "150 g")]
    result = plan(items, [task("t", "Butter")])
    assert [i.uid for i, _ in result.link] == ["1"]
    assert [i.uid for i in result.create] == ["2"]
    assert plan(items, [own("1", "Butter", notes="150 g")]).create == [items[1]]
    other = task("t", "Butter", external_ref="dtoph:1")
    assert not plan([items[0]], [other]).link


def test_closed_in_tophdo_ticks_cookidoo() -> None:
    """Completed or deleted tasks are not created again."""
    item = Item("1", "Zwiebeln")
    assert plan([item], [], {"1": True}) == Plan(tick=[item])
    # The task exists and is open, just not among the top-level tasks.
    assert plan([item], [], {"1": False}) == Plan()


def test_done_in_cookidoo_completes_only_own_tasks() -> None:
    """The user's own entries are never completed."""
    items = [Item("1", "A", done=True), Item("2", "B", done=True)]
    assert plan(items, [own("1", "A"), linked("2", "B")]) == Plan(
        complete=[own("1", "A")]
    )


def test_missing_counts_only_when_confirmed() -> None:
    """An item that is merely absent changes nothing yet."""
    assert plan([], [own("1")]) == Plan()
    assert plan([], [own("1")], gone={"1"}).complete == [own("1")]


def test_task_reopened_in_the_app_stays_open() -> None:
    """Only items that were open on both sides are completed."""
    items = [Item("1", "Zwiebeln", done=True)]
    assert plan(items, [own("1")], paired=set()) == Plan()
    assert plan(items, [own("1")], paired={"1"}).complete == [own("1")]


def test_nothing_changed() -> None:
    """Equal sides need no steps."""
    assert plan([Item("1", "Zwiebeln")], [own("1")]) == Plan()


def test_recipe_by_name_and_amount_else_name() -> None:
    """The amount decides between recipes with the same ingredient."""
    recipes = [
        Recipe("Zimtschnecken", (("Vanillezucker", "1 TL"), ("Butter", "150 g"))),
        Recipe("Kekse", (("Vanillezucker", "1 Pck."), ("Butter", "150 g"))),
    ]
    both = ["Zimtschnecken", "Kekse"]
    assert recipe_names(Item("1", "Vanillezucker", "1 Pck."), recipes) == ["Kekse"]
    assert recipe_names(Item("2", "butter", "150 g"), recipes) == both
    assert recipe_names(Item("3", "Vanillezucker", "2 Pck."), recipes) == both
    assert recipe_names(Item("4", "Salz"), recipes) == []


def test_labels_and_sections() -> None:
    """Short labels, full section names."""
    assert recipe_labels(["Herzchen-Waffeln"]) == ["Herzchen-Waffeln"]
    assert recipe_labels(["Zimtschnecken (schwedisch), mit Kardamom"]) == [
        "Zimtschnecken"
    ]
    assert len(recipe_labels(["Donaudampfschifffahrtskuchen"])[0]) == 20
    assert recipe_labels(["Kekse fein", "Kekse grob", ""]) == ["Kekse"]
    assert target_section([]) is None
    assert target_section(["Kekse fein"]) == "Kekse fein"
    assert target_section(["A", "B"]) == SEVERAL
    assert len(target_section(["x" * 150]) or "") == 100
