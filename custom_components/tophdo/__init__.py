"""TOphDO lists in Home Assistant."""

from __future__ import annotations

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import TophDoClient
from .const import CONF_COOKIDOO, CONF_KEY, MODE_OFF, MODE_ON
from .cookidoo import CookidooSync, storage
from .coordinator import TophDoConfigEntry, TophDoCoordinator

PLATFORMS = [Platform.TODO]


async def async_setup_entry(hass: HomeAssistant, entry: TophDoConfigEntry) -> bool:
    """Set up TOphDO from a config entry."""
    client = TophDoClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        entry.data[CONF_KEY],
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
    )
    coordinator = TophDoCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    mode = entry.options.get(CONF_COOKIDOO, MODE_OFF)
    if mode != MODE_ON:
        # Something else may sync from now on, so do not trust the old state later.
        store = storage(hass, entry)
        if (saved := await store.async_load()) and saved.get("paired") is not None:
            await store.async_save({**saved, "paired": None})
    if mode != MODE_OFF:
        await CookidooSync(hass, entry, coordinator, mode).async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TophDoConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: TophDoConfigEntry) -> None:
    """Forget what the sync remembered."""
    await storage(hass, entry).async_remove()
