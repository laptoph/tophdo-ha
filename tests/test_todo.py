"""Entity tests through Home Assistant's own to-do actions."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tophdo.api import TophDoAuthError, TophDoConnectionError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import FakeClient, task

SHOP = "todo.tophdo_einkauf"
HOUSE = "todo.tophdo_haus"


@pytest.fixture(autouse=True)
async def _setup(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def act(hass: HomeAssistant, action: str, entity: str, **data: Any) -> None:
    """Call a to-do action."""
    await hass.services.async_call(
        "todo", action, data, target={"entity_id": entity}, blocking=True
    )


async def items(hass: HomeAssistant, entity: str) -> list[dict[str, str]]:
    """Return all items of a list."""
    answer = await hass.services.async_call(
        "todo",
        "get_items",
        {"status": ["needs_action", "completed"]},
        target={"entity_id": entity},
        blocking=True,
        return_response=True,
    )
    return answer[entity]["items"]


async def test_lists_and_order(hass: HomeAssistant) -> None:
    """Without section first, then sections, completed last."""
    assert hass.states.get(SHOP).state == "2"
    assert [i["summary"] for i in await items(hass, SHOP)] == [
        "Milch",
        "Brokkoli",
        "Brot",
    ]
    assert (await items(hass, HOUSE))[0]["due"] == "2026-12-09T07:30:00+01:00"


async def test_create(hass: HomeAssistant, client: FakeClient) -> None:
    """Shopping items go to the top, tasks to the end; times are Berlin time."""
    await act(hass, "add_item", SHOP, item="Eier", description="10")
    fields = client.calls[-1][1]
    assert (fields["title"], fields["notes"], fields["source"], fields["sort"]) == (
        "Eier",
        "10",
        "ha",
        -1.0,
    )
    await act(
        hass, "add_item", HOUSE, item="Anruf", due_datetime="2026-07-01T08:00:00+00:00"
    )
    fields = client.calls[-1][1]
    assert (fields["due_date"], fields["due_time"]) == ("2026-07-01", "10:00:00")
    assert fields["sort"] == 2.0


async def test_update_sends_only_changes(
    hass: HomeAssistant, client: FakeClient
) -> None:
    """Untouched columns are never written."""
    await act(hass, "update_item", SHOP, item="Milch", rename="Hafermilch")
    assert client.calls == [("update", "b", {"title": "Hafermilch"})]
    await act(hass, "update_item", HOUSE, item="Müll", due_date="2026-12-10")
    assert client.calls[-1] == (
        "update",
        "d",
        {"due_date": "2026-12-10", "due_time": None},
    )


async def test_complete_and_reopen(hass: HomeAssistant, client: FakeClient) -> None:
    """Both use the server functions; repeating the same state does nothing."""
    await act(hass, "update_item", SHOP, item="b", status="completed")
    await act(hass, "update_item", SHOP, item="b", status="completed")
    await act(hass, "update_item", SHOP, item="c", status="needs_action")
    assert client.calls == [("complete", "b"), ("reopen", "c")]


async def test_recurring_task_stays_open(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """Completing moves it to the next date."""
    client.tasks[3]["recurrence"] = "FREQ=WEEKLY;BYDAY=WE"
    await act(hass, "update_item", HOUSE, item="d", status="completed")
    item = (await items(hass, HOUSE))[0]
    assert (item["status"], item["due"]) == (
        "needs_action",
        "2026-12-16T07:30:00+01:00",
    )


async def test_delete(hass: HomeAssistant, client: FakeClient) -> None:
    """One item, then all completed ones."""
    await act(hass, "remove_item", SHOP, item=["Milch"])
    await act(hass, "remove_completed_items", SHOP)
    assert client.calls == [("delete", ["b"]), ("delete", ["c"])]


async def test_refused_change_is_reported(
    hass: HomeAssistant, client: FakeClient
) -> None:
    """The user sees an error instead of a silent loss."""
    client.fail = TophDoConnectionError("down")
    with pytest.raises(HomeAssistantError):
        await act(hass, "update_item", SHOP, item="b", rename="x", status="completed")
    assert client.calls == [("update", "b", {"title": "x"})]


async def test_outage_and_recovery(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """During an outage the list is unavailable, not empty."""
    client.fail = TophDoConnectionError("down")
    await entry.runtime_data.async_refresh()
    assert hass.states.get(SHOP).state == "unavailable"
    client.fail = None
    await entry.runtime_data.async_refresh()
    assert hass.states.get(SHOP).state == "2"


async def test_lists_come_and_go(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """Shared lists appear by themselves; left lists become unavailable."""
    gone = client.lists.pop(0)
    client.lists.append({"id": "L3", "name": "Garten", "kind": "normal", "sort": 3})
    client.tasks.append(task("g", "Gießen", "L3"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("todo.tophdo_garten").state == "1"
    assert hass.states.get(SHOP).state == "unavailable"
    client.lists.append(gone)
    await entry.runtime_data.async_refresh()
    assert hass.states.get(SHOP).state == "2"


async def test_wrong_password_asks_again_and_unload(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """A refused sign-in opens the dialog; unloading is clean."""
    client.fail = TophDoAuthError("no")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert [f["step_id"] for f in hass.config_entries.flow.async_progress()] == [
        "reauth_confirm"
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
