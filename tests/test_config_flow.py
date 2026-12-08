"""Setup dialog tests."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tophdo.api import (
    TophDoAuthError,
    TophDoConnectionError,
    TophDoError,
)
from custom_components.tophdo.config_flow import clean_url
from custom_components.tophdo.const import DOMAIN
from homeassistant.core import HomeAssistant

from .conftest import DATA, FakeClient


def test_clean_url() -> None:
    """Only https is accepted, paths are dropped."""
    assert clean_url(" https://a.test/rest/v1/ ") == "https://a.test"
    assert clean_url("http://a.test") is None
    assert clean_url("a.test") is None


async def test_setup_after_errors(hass: HomeAssistant, client: FakeClient) -> None:
    """Every mistake can be corrected in the same dialog."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})

    async def send(data: dict[str, str]) -> dict:
        return await hass.config_entries.flow.async_configure(flow["flow_id"], data)

    assert (await send({**DATA, "url": "http://x.test"}))["errors"] == {
        "url": "invalid_url"
    }
    client.fail = TophDoAuthError("no")
    assert (await send(DATA))["errors"] == {"base": "invalid_auth"}
    client.fail = TophDoConnectionError("down")
    assert (await send(DATA))["errors"] == {"base": "cannot_connect"}
    client.fail = None
    result = await send(DATA)
    assert result["type"] == "create_entry"
    assert result["data"] == DATA
    assert result["result"].unique_id == "user-1"
    await hass.async_block_till_done()


async def test_same_user_twice(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """One entry per user."""
    entry.add_to_hass(hass)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], DATA)
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("user", ["user-1", "other"])
async def test_reauth(
    hass: HomeAssistant,
    client: FakeClient,
    entry: MockConfigEntry,
    user: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new password is stored, but only for the same user."""
    entry.add_to_hass(hass)

    async def login() -> str:
        return user

    monkeypatch.setattr(client, "login", login)
    flow = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"password": "new"}
    )
    await hass.async_block_till_done()
    same = user == "user-1"
    assert result["reason"] == ("reauth_successful" if same else "unique_id_mismatch")
    assert entry.data["password"] == ("new" if same else "secret")


async def test_join_list(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """A code adds a list at once and leaves the sync setting alone."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"cookidoo": "check"})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["menu_options"] == ["join", "cookidoo"]
    assert flow["description_placeholders"] == {"lists": "Einkauf, Haus"}

    async def send(data: dict[str, str]) -> dict:
        return await hass.config_entries.options.async_configure(flow["flow_id"], data)

    form = await send({"next_step_id": "join"})
    assert form["description_placeholders"] == {"lists": "Einkauf, Haus"}
    for error, expected in (
        (TophDoError("no", "TD002"), {"code": "invalid_code"}),
        (TophDoError("no", "TD003"), {"code": "already_member"}),
        (TophDoError("no", "TD004"), {"code": "list_full"}),
        (TophDoError("no", "XX000"), {"base": "unknown"}),
        (TophDoAuthError("no"), {"base": "invalid_auth"}),
        (TophDoConnectionError("down"), {"base": "cannot_connect"}),
    ):
        client.fail = error
        assert (await send({"code": "ABCD2345"}))["errors"] == expected
    client.fail = None
    result = await send({"code": " abcd 2345 "})
    await hass.async_block_till_done()
    assert client.calls[-1] == ("join", "ABCD2345")
    assert (result["type"], result["reason"]) == ("abort", "joined")
    assert result["description_placeholders"] == {"name": "Garten"}
    assert hass.states.get("todo.tophdo_garten")
    assert entry.options == {"cookidoo": "check"}


async def test_join_needs_connection(
    hass: HomeAssistant, client: FakeClient, entry: MockConfigEntry
) -> None:
    """Without a running entry the dialog says so."""
    entry.add_to_hass(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["description_placeholders"] == {"lists": "-"}
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"next_step_id": "join"}
    )
    assert result["reason"] == "not_loaded"
