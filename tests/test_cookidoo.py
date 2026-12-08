"""The Cookidoo sync inside Home Assistant, with a fake Cookidoo integration."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_fire_time_changed,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from custom_components.tophdo.api import TophDoConnectionError, TophDoError
from custom_components.tophdo.const import DOMAIN
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .conftest import FakeClient

OPEN, DONE = TodoItemStatus.NEEDS_ACTION, TodoItemStatus.COMPLETED


class FakeList(TodoListEntity):
    """One of Cookidoo's two lists."""

    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM
    _attr_should_poll = False

    def __init__(self, name: str) -> None:
        """Start empty."""
        self._attr_name = f"Cookidoo {name}"
        self._attr_unique_id = name
        self._attr_todo_items = []

    def put(self, uid: str, name: str, amount: str = "", status: Any = OPEN) -> None:
        """Add or replace an item."""
        self.drop(uid)
        self._attr_todo_items.append(
            TodoItem(uid=uid, summary=name, description=amount, status=status)
        )

    def drop(self, uid: str) -> None:
        """Remove an item."""
        self._attr_todo_items = [i for i in self._attr_todo_items if i.uid != uid]

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Change the status only, like Cookidoo."""
        old = next(i for i in self._attr_todo_items if i.uid == item.uid)
        old.status = item.status


class FakeCookidoo:
    """Lists and the client inside the integration."""

    def __init__(self) -> None:
        """Start with one recipe and no items."""
        self.ingredients = FakeList("ingredients")
        self.additional = FakeList("additional")
        self.recipes = [
            SimpleNamespace(
                name="Zwiebelkuchen",
                ingredients=[SimpleNamespace(name="Zwiebeln", description="500 g")],
            )
        ]
        self.recipe_calls = 0
        self.recipe_error: Exception | None = None
        self.entry = MockConfigEntry(domain="cookidoo")

    async def get_shopping_list_recipes(self) -> list[Any]:
        """Return the recipes."""
        self.recipe_calls += 1
        if self.recipe_error:
            raise self.recipe_error
        return self.recipes


@pytest.fixture
async def cookidoo(hass: HomeAssistant) -> AsyncGenerator[FakeCookidoo]:
    """Set up the fake integration."""
    fake = FakeCookidoo()

    async def setup(hass: HomeAssistant, entry: ConfigEntry) -> bool:
        entry.runtime_data = SimpleNamespace(cookidoo=fake)
        await hass.config_entries.async_forward_entry_setups(entry, ["todo"])
        return True

    async def add(hass: Any, entry: Any, async_add_entities: Any) -> None:
        async_add_entities([fake.ingredients, fake.additional])

    mock_integration(hass, MockModule("cookidoo", async_setup_entry=setup))
    mock_platform(hass, "cookidoo.config_flow")
    mock_platform(hass, "cookidoo.todo", MockPlatform(async_setup_entry=add))
    fake.entry.add_to_hass(hass)
    with mock_config_flow("cookidoo", ConfigFlow):
        assert await hass.config_entries.async_setup(fake.entry.entry_id)
        await hass.async_block_till_done()
        yield fake


@pytest.fixture
def shop(client: FakeClient) -> FakeClient:
    """Keep only the shopping list with one task of the user."""
    client.sections = []
    client.tasks = [t for t in client.tasks if t["id"] == "b"]
    return client


async def start(hass: HomeAssistant, entry: MockConfigEntry, mode: str = "on") -> None:
    """Set up TOPhDo with the sync."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"cookidoo": mode})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, times: int = 1
) -> None:
    """Let a minute pass."""
    for _ in range(times):
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def titles(client: FakeClient) -> list[str]:
    """Return the open tasks."""
    return sorted(t["title"] for t in client.tasks if not t["done_at"])


def find(client: FakeClient, title: str) -> dict[str, Any]:
    """Return a task by title."""
    return next(t for t in client.tasks if t["title"] == title)


async def test_off_does_nothing(
    hass: HomeAssistant, cookidoo: FakeCookidoo, shop: FakeClient, entry: Any
) -> None:
    """The default is off."""
    cookidoo.ingredients.put("1", "Zwiebeln")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert shop.calls == []


async def test_new_items(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ingredients get recipe and section; a known name is linked; nothing repeats."""
    cookidoo.ingredients.put("1", "Zwiebeln", "500 g")
    cookidoo.additional.put("2", "milch")
    await start(hass, entry)
    assert shop.calls == [
        ("section", "Zwiebelkuchen"),
        (
            "upsert",
            "cookidoo:1",
            {
                "title": "Zwiebeln",
                "notes": "500 g",
                "labels": ["Zwiebelkuchen"],
                "section_id": "S-Zwiebelkuchen",
                "source": "cookidoo",
            },
        ),
        ("update", "b", {"external_ref": "cookidoo:2"}),
    ]
    await poll(hass, freezer, 3)
    assert len(shop.calls) == 3
    assert cookidoo.recipe_calls == 1


async def test_both_directions(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Completing works both ways, the user's own task is left alone."""
    for uid, name in (("1", "Zwiebeln"), ("2", "Milch"), ("3", "Salz"), ("4", "Mehl")):
        cookidoo.ingredients.put(uid, name)
    await start(hass, entry)
    await shop.complete_task(find(shop, "Salz")["id"])
    await shop.delete_tasks([find(shop, "Mehl")["id"]])
    cookidoo.ingredients.put("1", "Zwiebeln", status=DONE)
    cookidoo.ingredients.put("2", "Milch", status=DONE)
    await poll(hass, freezer)
    assert titles(shop) == ["Milch"]
    assert {i.status for i in cookidoo.ingredients.todo_items} == {DONE}
    # The section is empty now, and only the sync had filled it.
    assert ("archive", "S-Zwiebelkuchen") in shop.calls


async def test_reopened_in_the_app_stays_open(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Taking back a tick in the app holds, also after a restart."""
    cookidoo.ingredients.put("1", "Zwiebeln")
    await start(hass, entry)
    await poll(hass, freezer)
    await shop.complete_task(find(shop, "Zwiebeln")["id"])
    await poll(hass, freezer)
    assert cookidoo.ingredients.todo_items[0].status == DONE
    await shop.reopen_task(find(shop, "Zwiebeln")["id"])
    await poll(hass, freezer, 2)
    assert "Zwiebeln" in titles(shop)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await poll(hass, freezer, 2)
    assert "Zwiebeln" in titles(shop)


async def test_empty_answer_must_last(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A short empty answer completes nothing, an emptied list does after a while."""
    cookidoo.ingredients.put("1", "Zwiebeln")
    await start(hass, entry)
    cookidoo.ingredients.drop("1")
    await poll(hass, freezer, 3)
    assert "Zwiebeln" in titles(shop)
    cookidoo.ingredients.put("1", "Zwiebeln")
    await poll(hass, freezer)
    cookidoo.ingredients.drop("1")
    await poll(hass, freezer, 4)
    assert "Zwiebeln" in titles(shop)
    await poll(hass, freezer, 2)
    assert titles(shop) == ["Milch"]


@pytest.mark.parametrize("side", ["cookidoo", "tophdo", "unloaded", "disabled"])
async def test_outage(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
    side: str,
) -> None:
    """While one side is away nothing happens, and waiting starts over afterwards."""
    cookidoo.ingredients.put("1", "Zwiebeln")
    await start(hass, entry)
    calls = len(shop.calls)
    cookidoo.ingredients.drop("1")
    if side == "cookidoo":
        cookidoo.ingredients._attr_available = False
        cookidoo.ingredients.async_write_ha_state()
    elif side == "tophdo":
        shop.fail = TophDoConnectionError("away")
    elif side == "unloaded":
        assert await hass.config_entries.async_unload_platforms(
            cookidoo.entry, ["todo"]
        )
    else:
        er.async_get(hass).async_update_entity(
            cookidoo.ingredients.entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
        await hass.async_block_till_done()
    await poll(hass, freezer, 10)
    assert len(shop.calls) == calls
    if side == "tophdo":
        shop.fail = None
        # The coordinator needs a poll to notice that the server is back.
        await poll(hass, freezer, 3)
        assert "Zwiebeln" in titles(shop)


async def test_no_single_shopping_list(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two shopping lists: do not guess, say so once."""
    shop.lists.append({"id": "L3", "name": "Party", "kind": "einkauf", "sort": 3})
    cookidoo.ingredients.put("1", "Zwiebeln")
    await start(hass, entry)
    await poll(hass, freezer, 4)
    assert shop.calls == []
    assert caplog.text.count("exactly one shopping list") == 1


async def test_check_only(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Everything is written to the log once, nothing is changed."""
    cookidoo.ingredients.put("1", "Zwiebeln", "500 g")
    cookidoo.ingredients.put("2", "Milch")
    await start(hass, entry, "check")
    await poll(hass, freezer, 3)
    assert shop.calls == []
    assert {i.status for i in cookidoo.ingredients.todo_items} == {OPEN}
    line = "would add to TOPhDo: Zwiebeln (500 g) in section Zwiebelkuchen"
    assert caplog.text.count(line) == 1
    assert caplog.text.count("would link with existing task: Milch") == 1


async def test_recipes_fail(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without recipes the item still comes; the section follows later."""
    cookidoo.recipe_error = RuntimeError("login of me@example.test failed")
    cookidoo.ingredients.put("1", "Zwiebeln", "500 g")
    await start(hass, entry)
    assert find(shop, "Zwiebeln")["section_id"] is None
    assert "me@example.test" not in caplog.text
    assert not ir.async_get(hass).issues
    await poll(hass, freezer, 5)
    assert cookidoo.recipe_calls == 1
    cookidoo.recipe_error = None
    freezer.tick(timedelta(hours=1))
    await poll(hass, freezer)
    assert find(shop, "Zwiebeln")["section_id"] == "S-Zwiebelkuchen"


async def test_cookidoo_changed_inside(
    hass: HomeAssistant, cookidoo: FakeCookidoo, shop: FakeClient, entry: Any
) -> None:
    """A changed Cookidoo integration is reported in the repairs."""
    cookidoo.entry.runtime_data = SimpleNamespace()
    cookidoo.ingredients.put("1", "Zwiebeln", "500 g")
    await start(hass, entry)
    assert "Zwiebeln" in titles(shop)
    assert ir.async_get(hass).async_get_issue(DOMAIN, "cookidoo_recipes")


async def test_refused_step_does_not_stop_the_rest(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One refused item is logged once; the others go through."""
    upsert = shop.upsert_external_task

    async def picky(list_id: str, ref: str, fields: dict[str, Any]) -> dict[str, Any]:
        if ref == "cookidoo:1":
            raise TophDoError("too long", "23514")
        return await upsert(list_id, ref, fields)

    shop.upsert_external_task = picky  # type: ignore[method-assign]
    cookidoo.ingredients.put("1", "Zwiebeln")
    cookidoo.ingredients.put("2", "Salz")
    await start(hass, entry)
    await poll(hass, freezer, 3)
    assert titles(shop) == ["Milch", "Salz"]
    assert caplog.text.count("too long") == 1


async def test_options_and_memory(
    hass: HomeAssistant,
    cookidoo: FakeCookidoo,
    shop: FakeClient,
    entry: Any,
    hass_storage: dict[str, Any],
) -> None:
    """The dialog switches the sync; turning it off forgets the old state."""
    cookidoo.ingredients.put("1", "Zwiebeln")
    await start(hass, entry, "off")
    assert shop.calls == []

    async def choose(mode: str) -> None:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"next_step_id": "cookidoo"}
        )
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"cookidoo": mode}
        )
        await hass.async_block_till_done()

    key = f"{DOMAIN}.{entry.entry_id}"
    await choose("on")
    assert "Zwiebeln" in titles(shop)
    assert hass_storage[key]["data"]["paired"] == ["1"]
    await choose("off")
    assert hass_storage[key]["data"]["paired"] is None
    assert hass_storage[key]["data"]["sections"]
    await hass.config_entries.async_remove(entry.entry_id)
    assert key not in hass_storage
