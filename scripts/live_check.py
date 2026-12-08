"""Run the integration in a real Home Assistant against a real TOPhDo server.

Creates its own list, works only in that list and deletes it at the end.
Needs TOPHDO_URL, TOPHDO_KEY, TOPHDO_EMAIL and TOPHDO_PASSWORD in the environment.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from homeassistant import auth, bootstrap, config_entries, loader
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

NAME = "HA-Test (automatisch)"


def check(label: str, ok: bool, detail: Any = "") -> None:
    """Print one result and stop at the first failure."""
    print("ok  " if ok else "FAIL", label, "" if ok else detail)
    if not ok:
        raise SystemExit(1)


async def run(config_dir: str) -> None:
    """Set up, use and remove the integration."""
    data = {
        k: os.environ[f"TOPHDO_{k.upper()}"]
        for k in ("url", "key", "email", "password")
    }
    (Path(config_dir) / "custom_components").symlink_to(ROOT / "custom_components")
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
        check("unload", await hass.config_entries.async_unload(entry.entry_id))
    finally:
        await admin._request("DELETE", "lists", params={"id": f"eq.{list_id}"})
        left = [i for i in await admin.fetch_lists() if i["id"] == list_id]
        print("test list deleted" if not left else "TEST LIST STILL EXISTS")
        await hass.async_stop(force=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(run(folder))
