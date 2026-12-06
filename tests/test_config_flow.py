"""Tests for the Aqualisa config flow."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.aqualisa.api import AqualisaApi, AqualisaAuthError, AqualisaConnectionError
from custom_components.aqualisa.const import CONF_REGION, DOMAIN

USER_INPUT = {CONF_USERNAME: "User@Example.com", CONF_PASSWORD: "secret", CONF_REGION: "uk"}
SIGNED_IN = {"accessToken": "access"}
NEEDS_MFA = {"mfaDetails": {"bEnabled": True, "mfaToken": "mfa", "enabledMfaChallengeTypes": ["Email"]}}


@pytest.fixture(autouse=True)
def no_setup():
    with patch("custom_components.aqualisa.async_setup_entry", return_value=True):
        yield


async def start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_password_is_kept_without_mfa(hass: HomeAssistant) -> None:
    flow = await start(hass)
    with patch.object(AqualisaApi, "login", AsyncMock(return_value=SIGNED_IN)):
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PASSWORD] == "secret"
    assert result["result"].unique_id == "user@example.com"


async def test_password_is_not_kept_with_mfa(hass: HomeAssistant) -> None:
    flow = await start(hass)
    with (
        patch.object(AqualisaApi, "login", AsyncMock(return_value=NEEDS_MFA)),
        patch.object(AqualisaApi, "mfa_challenge", AsyncMock(return_value={})),
    ):
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], USER_INPUT)
    assert result["step_id"] == "mfa_code"

    with patch.object(AqualisaApi, "mfa_login", AsyncMock(return_value=SIGNED_IN)):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"mfa_code": "123456"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_PASSWORD not in result["data"]


async def test_the_same_account_cannot_be_added_twice(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id="user@example.com").add_to_hass(hass)
    flow = await start(hass)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(("error", "shown"), [
    (AqualisaConnectionError("down"), "cannot_connect"),
    (AqualisaAuthError("no", [{"messageCode": "username_or_password_incorrect"}]), "invalid_auth"),
    (AqualisaAuthError("no", [{"messageCode": "account_locked"}]), "account_locked"),
])
async def test_login_errors(hass: HomeAssistant, error, shown) -> None:
    flow = await start(hass)
    with patch.object(AqualisaApi, "login", AsyncMock(side_effect=error)):
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": shown}


async def test_mfa_code_network_error(hass: HomeAssistant) -> None:
    flow = await start(hass)
    with (
        patch.object(AqualisaApi, "login", AsyncMock(return_value=NEEDS_MFA)),
        patch.object(AqualisaApi, "mfa_challenge", AsyncMock(return_value={})),
    ):
        await hass.config_entries.flow.async_configure(flow["flow_id"], USER_INPUT)
    with patch.object(AqualisaApi, "mfa_login", AsyncMock(side_effect=AqualisaConnectionError("down"))):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"mfa_code": "123456"}
        )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_updates_the_entry(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="user@example.com",
        data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: "old", CONF_REGION: "uk"},
    )
    entry.add_to_hass(hass)
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == "reauth_confirm"
    with patch.object(AqualisaApi, "login", AsyncMock(return_value=SIGNED_IN)):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_PASSWORD: "new"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"


async def test_signing_out_forgets_the_password_and_session(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="user@example.com",
        data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret", CONF_REGION: "uk",
              "token_data": {"access_token": "access"}},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "signed_out"
    assert CONF_PASSWORD not in entry.data
    assert "token_data" not in entry.data
    assert entry.data[CONF_USERNAME] == "user@example.com"  # the account is still known
    reload.assert_called_once_with(entry.entry_id)
