"""Tests for setting up and running the Aqualisa integration."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.aqualisa.api import (
    AqualisaApiError,
    AqualisaAuthError,
    AqualisaConnectionError,
)
from custom_components.aqualisa.const import DOMAIN

from .conftest import (
    DRENCHER_ID,
    DURATION,
    FLOW_SELECT,
    HANDSET_ID,
    ONLINE,
    OUTLET_SELECT,
    SHOWER,
    SHOWER_ID,
    SWITCH,
    WATER_HEATER,
    FakeFcmPushClient,
    push,
)


def reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> list:
    return list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_setup_follows_the_last_usage(hass: HomeAssistant, setup_integration) -> None:
    assert setup_integration.state is ConfigEntryState.LOADED
    water_heater = hass.states.get(WATER_HEATER)
    assert water_heater.state == STATE_OFF
    assert water_heater.attributes["temperature"] == 39
    assert hass.states.get(FLOW_SELECT).state == "Max"
    assert hass.states.get(OUTLET_SELECT).state == "Drencher"
    assert hass.states.get(SWITCH).state == STATE_OFF


@pytest.mark.parametrize("error", [AqualisaConnectionError("down"), AqualisaApiError("odd")])
async def test_network_trouble_at_setup_is_retried(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: SimpleNamespace, error
) -> None:
    mock_api.get_all_showers.side_effect = error
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_rejected_credentials_at_setup_ask_to_sign_in(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: SimpleNamespace
) -> None:
    mock_api.ensure_token.side_effect = AqualisaAuthError("rejected")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert reauth_flows(hass, config_entry)


async def test_switch_starts_with_the_water_heater_temperature(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    await hass.services.async_call(
        "water_heater", "set_temperature",
        {"entity_id": WATER_HEATER, "temperature": 41}, blocking=True,
    )
    mock_api.update_shower.assert_not_awaited()  # not running

    await hass.services.async_call("switch", "turn_on", {"entity_id": SWITCH}, blocking=True)
    mock_api.start_shower.assert_awaited_once_with(SHOWER_ID, DRENCHER_ID, 2, 41.0, 600)
    assert hass.states.get(SWITCH).state == STATE_ON
    assert hass.states.get(WATER_HEATER).state == STATE_ON


async def test_temperature_change_keeps_the_running_flow_and_outlet(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    # Started from the panel: Min flow on the handset.
    push(setup_integration, live_on_off=1, request_on_off=1, request_flow=0,
         request_outlet=2, request_temperature=38)
    await hass.async_block_till_done()
    assert hass.states.get(FLOW_SELECT).state == "Min"
    assert hass.states.get(OUTLET_SELECT).state == "Handset"

    await hass.services.async_call(
        "water_heater", "set_temperature",
        {"entity_id": WATER_HEATER, "temperature": 40}, blocking=True,
    )
    mock_api.update_shower.assert_awaited_once_with(SHOWER_ID, HANDSET_ID, 0, 40.0)


@pytest.mark.parametrize("temperature", [70, 5])
async def test_out_of_range_temperatures_are_refused(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace, temperature
) -> None:
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "water_heater", "set_temperature",
            {"entity_id": WATER_HEATER, "temperature": temperature}, blocking=True,
        )
    assert hass.states.get(WATER_HEATER).attributes["temperature"] == 39


async def test_next_start_uses_what_the_selects_show(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    # A Min shower on the handset from the panel, now finished.
    push(setup_integration, live_on_off=0, request_on_off=0, request_flow=0,
         request_outlet=2, request_temperature=37)
    await hass.async_block_till_done()
    assert hass.states.get(FLOW_SELECT).state == "Min"

    await hass.services.async_call("switch", "turn_on", {"entity_id": SWITCH}, blocking=True)
    mock_api.start_shower.assert_awaited_once_with(SHOWER_ID, HANDSET_ID, 0, 37.0, 600)


async def test_a_poll_does_not_undo_a_choice(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    await hass.services.async_call(
        "select", "select_option", {"entity_id": FLOW_SELECT, "option": "Min"}, blocking=True,
    )
    await setup_integration.runtime_data._async_poll()
    await hass.async_block_till_done()
    assert hass.states.get(FLOW_SELECT).state == "Min"


async def test_changing_a_select_changes_the_running_shower(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    push(setup_integration, live_on_off=1, request_on_off=1, request_flow=2,
         request_outlet=1, request_temperature=39)
    await hass.services.async_call(
        "select", "select_option", {"entity_id": FLOW_SELECT, "option": "Med"}, blocking=True,
    )
    mock_api.update_shower.assert_awaited_once_with(SHOWER_ID, DRENCHER_ID, 1, 39.0)
    assert hass.states.get(FLOW_SELECT).state == "Med"


async def test_a_failed_change_keeps_the_old_setting(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    push(setup_integration, live_on_off=1, request_on_off=1, request_flow=2)
    mock_api.update_shower.side_effect = AqualisaConnectionError("down")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "select", "select_option", {"entity_id": FLOW_SELECT, "option": "Min"},
            blocking=True,
        )
    assert hass.states.get(FLOW_SELECT).state == "Max"


async def test_a_failed_start_is_reported(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    mock_api.start_shower.side_effect = AqualisaConnectionError("down")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("switch", "turn_on", {"entity_id": SWITCH}, blocking=True)
    assert hass.states.get(SWITCH).state == STATE_OFF


async def test_duration_is_used_and_restored(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": DURATION, "value": 300}, blocking=True,
    )
    await hass.services.async_call("switch", "turn_on", {"entity_id": SWITCH}, blocking=True)
    assert mock_api.start_shower.await_args.args[-1] == 300

    await hass.config_entries.async_reload(setup_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(DURATION).state == "300"


async def test_rejected_credentials_at_runtime_ask_to_sign_in(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    mock_api.get_all_showers.side_effect = AqualisaAuthError("rejected")
    await setup_integration.runtime_data._async_poll()
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == STATE_UNAVAILABLE
    assert reauth_flows(hass, setup_integration)


async def test_entities_come_back_after_an_outage(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    coordinator = setup_integration.runtime_data
    mock_api.get_all_showers.side_effect = AqualisaConnectionError("down")
    await coordinator._async_poll()
    assert hass.states.get(WATER_HEATER).state == STATE_UNAVAILABLE

    mock_api.get_all_showers.side_effect = lambda: [dict(SHOWER)]
    await coordinator._async_poll()
    assert hass.states.get(WATER_HEATER).state == STATE_OFF


async def test_a_new_shower_reloads_the_entry(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    second = {**SHOWER, "appliancesId": 102, "location": "En-suite"}
    mock_api.get_all_showers.side_effect = lambda: [dict(SHOWER), dict(second)]
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        await setup_integration.runtime_data._async_poll()
    schedule_reload.assert_called_once_with(setup_integration.entry_id)


@pytest.mark.parametrize(("last_seen", "expected"), [
    ("2026-07-01T12:45:00", STATE_ON),   # 11:45 UTC: 15 minutes ago
    ("2026-07-01T12:20:00", STATE_OFF),  # 11:20 UTC: 40 minutes ago
])
async def test_online_reads_last_seen_as_uk_time(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: SimpleNamespace,
    showers: list[dict], freezer: FrozenDateTimeFactory, last_seen, expected,
) -> None:
    # British Summer Time: UK clocks read 13:00 at 12:00 UTC.
    freezer.move_to("2026-07-01T12:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    showers[0]["lastSeen"] = last_seen
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ONLINE).state == expected
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_a_refused_push_registration_is_retried(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    coordinator = setup_integration.runtime_data
    # The watchdog registered the token at setup; start again from a new token.
    coordinator._fcm_token = "new-token"
    mock_api.register_push.reset_mock()
    mock_api.register_push.side_effect = AqualisaApiError("refused")
    await coordinator._async_register_push_token()
    assert coordinator._registered_token != "new-token"

    mock_api.register_push.side_effect = None
    coordinator._next_registration = 0
    await coordinator._async_register_push_token()
    assert coordinator._registered_token == "new-token"
    assert mock_api.register_push.await_count == 2


async def test_unload_stops_a_client_that_is_reconnecting(
    hass: HomeAssistant, setup_integration
) -> None:
    client = FakeFcmPushClient.instances[-1]
    client.connected = False  # resetting: is_started() is False
    await hass.config_entries.async_unload(setup_integration.entry_id)
    assert client.stopped


async def test_push_identity_moves_to_the_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: SimpleNamespace, hass_storage
) -> None:
    legacy = {"credentials": {"fcm": "old"}, "installation_id": "installation-1"}
    hass_storage[f"{DOMAIN}_fcm_credentials"] = {"version": 1, "key": f"{DOMAIN}_fcm_credentials", "data": legacy}
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}_fcm_credentials" not in hass_storage
    assert hass_storage[f"{DOMAIN}_fcm_credentials_{config_entry.entry_id}"]["data"] == legacy
    assert config_entry.runtime_data._installation_id == "installation-1"
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_old_entries_get_a_unique_id(
    hass: HomeAssistant, mock_api: SimpleNamespace, config_entry: MockConfigEntry
) -> None:
    old = MockConfigEntry(domain=DOMAIN, data=dict(config_entry.data))
    old.add_to_hass(hass)
    await hass.config_entries.async_setup(old.entry_id)
    await hass.async_block_till_done()
    assert old.unique_id == "user@example.com"
    await hass.config_entries.async_unload(old.entry_id)


async def test_signing_out_asks_to_sign_in_again(
    hass: HomeAssistant, setup_integration, mock_api: SimpleNamespace
) -> None:
    entry = setup_integration
    api = entry.runtime_data.api
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    # Standing in for the real client, which cannot authenticate once the
    # password and the session are gone.
    mock_api.ensure_token.side_effect = AqualisaAuthError("signed out")
    result = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done()

    assert result["reason"] == "signed_out"
    assert CONF_PASSWORD not in entry.data
    assert "token_data" not in entry.data
    assert entry.data[CONF_USERNAME] == "user@example.com"  # who to ask for the password
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert reauth_flows(hass, entry)

    # The client the coordinator was using cannot put the session back.
    api._store_tokens({"accessToken": "new", "expiresIn": 3600})
    assert "token_data" not in entry.data
