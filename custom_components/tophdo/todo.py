"""One to-do entity per TOphDO list."""

from __future__ import annotations

from collections.abc import Awaitable
from datetime import date, datetime, time
from typing import Any

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import TophDoError
from .const import DOMAIN, TIME_ZONE
from .coordinator import TophDoConfigEntry, TophDoCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TophDoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an entity for every list, also for lists that are shared later."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new_lists() -> None:
        new = [list_id for list_id in coordinator.data.lists if list_id not in known]
        known.update(new)
        if new:
            async_add_entities(TophDoListEntity(coordinator, i) for i in new)

    add_new_lists()
    entry.async_on_unload(coordinator.async_add_listener(add_new_lists))


def to_item(task: dict[str, Any]) -> TodoItem:
    """Translate a task for Home Assistant."""
    due: date | datetime | None = None
    if task["due_date"]:
        due = date.fromisoformat(task["due_date"])
        if task["due_time"]:
            due = datetime.combine(
                due, time.fromisoformat(task["due_time"]), tzinfo=TIME_ZONE
            )
    done = task["done_at"]
    return TodoItem(
        uid=task["id"],
        summary=task["title"],
        status=TodoItemStatus.COMPLETED if done else TodoItemStatus.NEEDS_ACTION,
        due=due,
        description=task["notes"] or None,
        completed=dt_util.parse_datetime(done) if done else None,
    )


def due_fields(due: date | datetime | None) -> dict[str, str | None]:
    """Translate a due date for TOphDO."""
    if isinstance(due, datetime):
        local = (
            due.astimezone(TIME_ZONE) if due.tzinfo else due.replace(tzinfo=TIME_ZONE)
        )
        return {
            "due_date": local.date().isoformat(),
            "due_time": local.strftime("%H:%M:%S"),
        }
    return {"due_date": due.isoformat() if due else None, "due_time": None}


def changed_fields(old: TodoItem, new: TodoItem) -> dict[str, Any]:
    """Return only the columns that differ, so nothing else is overwritten."""
    fields: dict[str, Any] = {}
    if new.summary and new.summary != old.summary:
        fields["title"] = new.summary
    if (new.description or "") != (old.description or ""):
        fields["notes"] = new.description or ""
    if due_fields(new.due) != due_fields(old.due):
        fields |= due_fields(new.due)
    return fields


class TophDoListEntity(CoordinatorEntity[TophDoCoordinator], TodoListEntity):
    """A TOphDO list."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
        | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
        | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
        | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
    )

    def __init__(self, coordinator: TophDoCoordinator, list_id: str) -> None:
        """Remember which list this is."""
        super().__init__(coordinator)
        account = coordinator.config_entry.unique_id
        self._list_id = list_id
        self._attr_unique_id = f"{account}_{list_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(account))},
            name="TOphDO",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._read()

    def _read(self) -> None:
        """Take over name and items from the last poll."""
        data = self.coordinator.data
        if item := data.lists.get(self._list_id):
            self._attr_name = item["name"]
            tasks = data.tasks[self._list_id]
            # Open tasks first, completed ones below.
            self._attr_todo_items = [
                to_item(t) for t in sorted(tasks, key=lambda t: bool(t["done_at"]))
            ]

    @callback
    def _handle_coordinator_update(self) -> None:
        self._read()
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """A list that was deleted or left is unavailable."""
        return super().available and self._list_id in self.coordinator.data.lists

    async def _write(self, *calls: Awaitable[Any]) -> None:
        """Run changes in order, then read the new state from the server."""
        pending = list(calls)
        try:
            while pending:
                await pending.pop(0)
        except TophDoError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        finally:
            for call in pending:
                call.close()  # type: ignore[attr-defined]
            await self.coordinator.async_refresh()

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add a task; shopping lists get new items on top, like in the app."""
        data = self.coordinator.data
        sorts = [task["sort"] for task in data.tasks.get(self._list_id, [])]
        shopping = data.lists[self._list_id]["kind"] == "einkauf"
        await self._write(
            self.coordinator.client.create_task(
                {
                    "list_id": self._list_id,
                    "title": item.summary,
                    "notes": item.description or "",
                    "source": "ha",
                    "sort": min(sorts, default=1) - 1
                    if shopping
                    else max(sorts, default=0) + 1,
                    **due_fields(item.due),
                }
            )
        )

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Change a task; completing goes through the server's own function."""
        old = next((i for i in self.todo_items or [] if i.uid == item.uid), None)
        if old is None or item.uid is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_found"
            )
        client = self.coordinator.client
        calls: list[Awaitable[Any]] = []
        if fields := changed_fields(old, item):
            calls.append(client.update_task(item.uid, fields))
        if item.status is not None and item.status != old.status:
            if item.status == TodoItemStatus.COMPLETED:
                calls.append(client.complete_task(item.uid))
            else:
                calls.append(client.reopen_task(item.uid))
        if calls:
            await self._write(*calls)

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Delete tasks."""
        if uids:
            await self._write(self.coordinator.client.delete_tasks(uids))
