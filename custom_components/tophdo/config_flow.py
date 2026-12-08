"""Setup dialog for TOphDO."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_CODE, CONF_EMAIL, CONF_PASSWORD, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    TophDoAuthError,
    TophDoClient,
    TophDoConnectionError,
    TophDoError,
)
from .const import CONF_COOKIDOO, CONF_KEY, DOMAIN, MODE_CHECK, MODE_OFF, MODE_ON

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        vol.Required(CONF_KEY): TextSelector(),
        vol.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL)
        ),
        vol.Required(CONF_PASSWORD): PASSWORD,
    }
)
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD})

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_COOKIDOO, default=MODE_OFF): SelectSelector(
            SelectSelectorConfig(
                options=[MODE_OFF, MODE_CHECK, MODE_ON],
                mode=SelectSelectorMode.LIST,
                translation_key="cookidoo_mode",
            )
        )
    }
)

JOIN_SCHEMA = vol.Schema({vol.Required(CONF_CODE): TextSelector()})
# Server error code -> text in the dialog.
JOIN_ERRORS = {
    "TD002": "invalid_code",
    "TD003": "already_member",
    "TD004": "list_full",
}


def clean_url(value: str) -> str | None:
    """Return the server address without path, or None if it is not https."""
    try:
        url = URL(value.strip())
    except ValueError:
        return None
    return str(url.origin()) if url.scheme == "https" and url.host else None


class TophDoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the server and the technical user."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TophDoOptionsFlow:
        """Return the options dialog."""
        return TophDoOptionsFlow()

    async def _check(self, data: Mapping[str, Any]) -> tuple[str, dict[str, str]]:
        """Sign in; return user id and form errors."""
        client = TophDoClient(
            async_get_clientsession(self.hass),
            data[CONF_URL],
            data[CONF_KEY],
            data[CONF_EMAIL],
            data[CONF_PASSWORD],
        )
        try:
            return await client.login(), {}
        except TophDoAuthError:
            return "", {"base": "invalid_auth"}
        except TophDoError:
            return "", {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error during sign-in")
            return "", {"base": "unknown"}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """First setup."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if url := clean_url(user_input[CONF_URL]):
                data = {
                    CONF_URL: url,
                    CONF_KEY: user_input[CONF_KEY].strip(),
                    CONF_EMAIL: user_input[CONF_EMAIL].strip(),
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
                user_id, errors = await self._check(data)
                if not errors:
                    await self.async_set_unique_id(user_id)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title="TOphDO", data=data)
            else:
                errors = {CONF_URL: "invalid_url"}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA,
                {k: v for k, v in (user_input or {}).items() if k != CONF_PASSWORD},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The password no longer works."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            user_id, errors = await self._check({**entry.data, **user_input})
            if not errors:
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=REAUTH_SCHEMA, errors=errors
        )


class TophDoOptionsFlow(OptionsFlowWithReload):
    """Show the connected lists, set the Cookidoo sync or join another list."""

    def _connected(self) -> dict[str, str]:
        """Return the names of the lists for the texts."""
        names: list[str] = []
        if self.config_entry.state is ConfigEntryState.LOADED:
            lists = self.config_entry.runtime_data.data.lists
            names = [item["name"] for item in lists.values()]
        return {"lists": ", ".join(names) or "-"}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["join", "cookidoo"],
            description_placeholders=self._connected(),
        )

    async def async_step_cookidoo(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what the Cookidoo sync may do."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="cookidoo",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )

    async def async_step_join(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Redeem an invitation code from the app."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        if user_input is not None:
            coordinator = self.config_entry.runtime_data
            code = "".join(user_input[CONF_CODE].split()).upper()
            try:
                name = await coordinator.client.join_list(code)
            except TophDoAuthError:
                errors["base"] = "invalid_auth"
            except TophDoConnectionError:
                errors["base"] = "cannot_connect"
            except TophDoError as err:
                if err.code in JOIN_ERRORS:
                    errors[CONF_CODE] = JOIN_ERRORS[err.code]
                else:
                    _LOGGER.error("Joining a list failed: %s", err)
                    errors["base"] = "unknown"
            else:
                await coordinator.async_refresh()
                return self.async_abort(
                    reason="joined", description_placeholders={"name": name}
                )
        return self.async_show_form(
            step_id="join",
            data_schema=self.add_suggested_values_to_schema(JOIN_SCHEMA, user_input),
            errors=errors,
            description_placeholders=self._connected(),
        )
