"""Polls all TOphDO lists in one go."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import TophDoAuthError, TophDoClient, TophDoError
from .const import DOMAIN, DONE_VISIBLE, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type TophDoConfigEntry = ConfigEntry[TophDoCoordinator]


@dataclass
class TophDoData:
    """One consistent state of all lists."""

    lists: dict[str, dict[str, Any]]
    # List id -> tasks in display order.
    tasks: dict[str, list[dict[str, Any]]]
    # List id -> section name -> section id.
    sections: dict[str, dict[str, str]]


def arrange(
    lists: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
) -> TophDoData:
    """Group tasks by list: without section first, then section by section."""
    position = {section["id"]: index for index, section in enumerate(sections)}
    grouped: dict[str, list[dict[str, Any]]] = {item["id"]: [] for item in lists}
    # sorted() is stable, so the server's order within a section is kept.
    for task in sorted(tasks, key=lambda t: position.get(t["section_id"], -1)):
        if task["list_id"] in grouped:
            grouped[task["list_id"]].append(task)
    names: dict[str, dict[str, str]] = {}
    for section in sections:
        names.setdefault(section["list_id"], {}).setdefault(
            section["name"], section["id"]
        )
    return TophDoData({item["id"]: item for item in lists}, grouped, names)


class TophDoCoordinator(DataUpdateCoordinator[TophDoData]):
    """Fetch lists, sections and tasks."""

    config_entry: TophDoConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: TophDoConfigEntry, client: TophDoClient
    ) -> None:
        """Set up polling."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client

    async def _async_update_data(self) -> TophDoData:
        try:
            lists = await self.client.fetch_lists()
            sections = await self.client.fetch_sections()
            tasks = await self.client.fetch_tasks(dt_util.utcnow() - DONE_VISIBLE)
        except TophDoAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except TophDoError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        return arrange(lists, sections, tasks)
