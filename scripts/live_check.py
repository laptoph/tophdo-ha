"""Run the integration in a real Home Assistant against a real TOphDO server.

Creates its own list, works only in that list and deletes it at the end. Cookidoo is
replaced by a small stand-in, so the real Cookidoo account is never touched.
Needs TOPHDO_URL, TOPHDO_KEY, TOPHDO_EMAIL and TOPHDO_PASSWORD in the environment.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import tempfile
from typing import Any

from homeassistant import auth, bootstrap, config_entries, loader
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

ROOT = Path(__file__).resolve().parent.parent

NAME = "HA-Test (automatisch)"

# Stand-in for the Cookidoo integration: two lists and a client with one recipe.
FAKE_INIT = """
from types import SimpleNamespace as N

class Client:
    async def get_shopping_list_recipes(self):
        return [N(name="Testkuchen", ingredients=[N(name="Mehl", description="500 g")])]

async def async_setup_entry(hass, entry):
    entry.runtime_data = N(cookidoo=Client(), lists=[])
    await hass.config_entries.async_forward_entry_setups(entry, ["todo"])
    return True
"""
FAKE_TODO = """
from homeassistant.components.todo import (
    TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
)

class FakeList(TodoListEntity):
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM
    _attr_should_poll = False

    def __init__(self, name):
        self._attr_name = self._attr_unique_id = name
        self._attr_todo_items = []

    def put(self, uid, name, amount="", done=False):
        status = TodoItemStatus.COMPLETED if done else TodoItemStatus.NEEDS_ACTION
        self._attr_todo_items = [i for i in self._attr_todo_items if i.uid != uid] + [
            TodoItem(uid=uid, summary=name, description=amount, status=status)
        ]

    async def async_update_todo_item(self, item):
        next(i for i in self._attr_todo_items if i.uid == item.uid).status = item.status

async def async_setup_entry(hass, entry, async_add_entities):
    entry.runtime_data.lists = [FakeList("ingredients"), FakeList("additional")]
    async_add_entities(entry.runtime_data.lists)
"""
FAKE_FLOW = """
from homeassistant.config_entries import ConfigFlow

class Flow(ConfigFlow, domain="cookidoo"):
    async def async_step_user(self, user_input=None):
        return self.async_create_entry(title="Cookidoo (fake)", data={})
"""
FAKE_MANIFEST = """{"domain": "cookidoo", "name": "Cookidoo (fake)", "version": "0.0.1",
"codeowners": [], "config_flow": true, "documentation": "", "iot_class": "calculated",
"requirements": []}"""


def add_components(config_dir: str) -> None:
    """Put the integration and the stand-in into the configuration folder."""
    folder = Path(config_dir) / "custom_components"
    fake = folder / "cookidoo"
    fake.mkdir(parents=True)
    (folder / "__init__.py").touch()
    (folder / "tophdo").symlink_to(ROOT / "custom_components" / "tophdo")
    for name, text in {
        "__init__.py": FAKE_INIT,
        "todo.py": FAKE_TODO,
        "config_flow.py": FAKE_FLOW,
        "manifest.json": FAKE_MANIFEST,
    }.items():
        (fake / name).write_text(text)


def check(label: str, ok: bool, detail: Any = "") -> None:
    """Print one result and stop at the first failure."""
    print("ok  " if ok else "FAIL", label, "" if ok else detail)
    if not ok:
        raise SystemExit(1)


async def check_sync(hass: HomeAssistant, entry: Any, admin: Any, list_id: str) -> None:
    """Sync the test list with the stand-in."""
    flow = await hass.config_entries.flow.async_init(
        "cookidoo", context={"source": "user"}
    )
    await hass.async_block_till_done()
    ingredients = flow["result"].runtime_data.lists[0]
    ingredients.put("live-1", "Mehl", "500 g")
    ingredients.put("live-2", "Eier", "3")
    own = await admin.create_task({"list_id": list_id, "title": "Eier", "source": "ha"})

    async def mode(value: str) -> None:
        options = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            options["flow_id"], {"next_step_id": "cookidoo"}
        )
        await hass.config_entries.options.async_configure(
            options["flow_id"], {"cookidoo": value}
        )
        await hass.async_block_till_done()

    async def tasks() -> dict[str, dict[str, Any]]:
        rows = await admin._request(
            "GET", "tasks", params={"list_id": f"eq.{list_id}", "deleted_at": "is.null"}
        )
        return {row["title"]: row for row in rows}

    async def sync() -> None:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    async def sections() -> list[str]:
        return [
            s["name"] for s in await admin.fetch_sections() if s["list_id"] == list_id
        ]

    await mode("check")
    check("check only changes nothing", list(await tasks()) == ["Eier"])
    await mode("on")
    now = await tasks()
    flour = now["Mehl"]
    check(
        "ingredient added",
        (flour["source"], flour["external_ref"], flour["notes"], flour["labels"])
        == ("cookidoo", "cookidoo:live-1", "500 g", ["Testkuchen"]),
        flour,
    )
    check("recipe section", await sections() == ["Testkuchen"] and flour["section_id"])
    check(
        "own entry linked",
        (now["Eier"]["id"], now["Eier"]["external_ref"], now["Eier"]["source"])
        == (own["id"], "cookidoo:live-2", "ha"),
        now["Eier"],
    )
    await admin.complete_task(own["id"])
    await sync()
    eggs = next(i for i in ingredients.todo_items if i.uid == "live-2")
    check("completed in TOphDO ticks Cookidoo", eggs.status == "completed")
    await admin.reopen_task(own["id"])
    ingredients.put("live-1", "Mehl", "500 g", done=True)
    await sync()
    now = await tasks()
    check("ticked in Cookidoo completes the task", bool(now["Mehl"]["done_at"]))
    check("reopened entry stays open", not now["Eier"]["done_at"])
    check("empty section archived", await sections() == [])
    ingredients.put("live-3", "Salz")
    await sync()
    await admin.delete_tasks([(await tasks())["Salz"]["id"]])
    await sync()
    salt = next(i for i in ingredients.todo_items if i.uid == "live-3")
    check("deleted in TOphDO ticks Cookidoo", salt.status == "completed")
    await sync()
    check("deleted entry does not come back", "Salz" not in await tasks())


async def run(config_dir: str) -> None:
    """Set up, use and remove the integration."""
    data = {
        k: os.environ[f"TOPHDO_{k.upper()}"]
        for k in ("url", "key", "email", "password")
    }
    add_components(config_dir)
    hass = HomeAssistant(config_dir)
    hass.config.skip_pip = True
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    await bootstrap.async_load_base_functionality(hass)
    hass.auth = await auth.auth_manager_from_config(hass, [], [])
    check(
        "Home Assistant " + __version__,
        await async_setup_component(hass, "homeassistant", {}),
    )

    # The shared HTTP session needs to know the network adapters.
    check("network", await async_setup_component(hass, "network", {}))

    from custom_components.tophdo.api import TophDoClient
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    admin = TophDoClient(async_get_clientsession(hass), *data.values())
    made = await admin._request(
        "POST",
        "lists",
        json={"name": NAME, "kind": "einkauf"},
        prefer="return=representation",
    )
    list_id = made[0]["id"]
    try:
        flow = await hass.config_entries.flow.async_init(
            "tophdo", context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], data)
        check("setup dialog", result["type"] == "create_entry", result.get("errors"))
        await hass.async_block_till_done()
        entry = result["result"]
        check("entry loaded", entry.state.value == "loaded", entry.reason)
        entity = er.async_get(hass).async_get_entity_id(
            "todo", "tophdo", f"{entry.unique_id}_{list_id}"
        )
        check(f"entity {entity}", entity is not None)

        async def act(action: str, **values: Any) -> None:
            await hass.services.async_call(
                "todo", action, values, target={"entity_id": entity}, blocking=True
            )

        async def items() -> dict[str, dict[str, str]]:
            answer = await hass.services.async_call(
                "todo",
                "get_items",
                {"status": ["needs_action", "completed"]},
                target={"entity_id": entity},
                blocking=True,
                return_response=True,
            )
            return {i["summary"]: i for i in answer[entity]["items"]}

        await act("add_item", item="Milch", description="2 l")
        await act("add_item", item="Anruf", due_datetime="2027-01-04T09:30:00+01:00")
        now = await items()
        check("create, newest on top", list(now) == ["Anruf", "Milch"], now)
        check("note", now["Milch"]["description"] == "2 l", now)
        check("due time", now["Anruf"]["due"] == "2027-01-04T09:30:00+01:00", now)
        await act("update_item", item="Milch", rename="Hafermilch")
        await act("update_item", item="Anruf", due_date="2027-01-05")
        now = await items()
        check("rename keeps note", now["Hafermilch"]["description"] == "2 l", now)
        check("due date", now["Anruf"]["due"] == "2027-01-05", now)
        await act("update_item", item="Hafermilch", status="completed")
        check("complete", (await items())["Hafermilch"]["status"] == "completed")
        await act("update_item", item="Hafermilch", status="needs_action")
        check("reopen", (await items())["Hafermilch"]["status"] == "needs_action")

        uid = (await items())["Anruf"]["uid"]
        await admin.update_task(uid, {"recurrence": "FREQ=WEEKLY;BYDAY=TU"})
        await entry.runtime_data.async_refresh()
        await act("update_item", item="Anruf", status="completed")
        now = await items()
        check(
            "recurring task jumps",
            (now["Anruf"]["status"], now["Anruf"]["due"])
            == ("needs_action", "2027-01-12"),
            now,
        )
        await act("remove_item", item=["Hafermilch", "Anruf"])
        check("delete", await items() == {})

        async def join(code: str) -> Any:
            options = await hass.config_entries.options.async_init(entry.entry_id)
            await hass.config_entries.options.async_configure(
                options["flow_id"], {"next_step_id": "join"}
            )
            answer = await hass.config_entries.options.async_configure(
                options["flow_id"], {"code": code}
            )
            hass.config_entries.options.async_abort(options["flow_id"])
            return answer["errors"]

        invite = await admin._request(
            "POST", "rpc/create_list_invite", json={"p_list_id": list_id}
        )
        code = (invite[0] if isinstance(invite, list) else invite)["code"]
        check("own list", await join(code) == {"code": "already_member"})
        check("wrong code", await join("00000000") == {"code": "invalid_code"})

        await check_sync(hass, entry, admin, list_id)
        check("unload", await hass.config_entries.async_unload(entry.entry_id))
    finally:
        await admin._request("DELETE", "lists", params={"id": f"eq.{list_id}"})
        left = [i for i in await admin.fetch_lists() if i["id"] == list_id]
        print("test list deleted" if not left else "TEST LIST STILL EXISTS")
        await hass.async_stop(force=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(run(folder))
