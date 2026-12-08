"""Setup dialog for TOPhDo."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import TophDoAuthError, TophDoClient, TophDoError
from .const import CONF_KEY, DOMAIN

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
                    return self.async_create_entry(title="TOPhDo", data=data)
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
