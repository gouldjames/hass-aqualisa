"""Fixtures for the Aqualisa tests."""

import copy
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from custom_components.aqualisa.api import AqualisaApi
from custom_components.aqualisa.const import CONF_REGION, DOMAIN

SHOWER_ID = 101
DRENCHER_ID = 501
HANDSET_ID = 502

SHOWER = {
    "appliancesId": SHOWER_ID,
    "location": "Bathroom",
    "serialNumber": "SN-1",
    "controllerPartNumber": "Q",
    "firmwareVersion": "1.0",
    "outlets": [
        {"outletsId": DRENCHER_ID, "orderNumber": 1, "name": "Drencher"},
        {"outletsId": HANDSET_ID, "orderNumber": 2, "name": "Handset"},
    ],
    "lastUsageData": {
        "liveOnOff": 0,
        "requestOnOff": 0,
        "requestFlow": 2,
        "requestOutlet": 1,
        "requestTemperature": 39,
        "liveTemperature": 20,
    },
}

WATER_HEATER = "water_heater.aqualisa_bathroom"
SWITCH = "switch.aqualisa_bathroom_shower"
FLOW_SELECT = "select.aqualisa_bathroom_flow_rate"
OUTLET_SELECT = "select.aqualisa_bathroom_outlet"
DURATION = "number.aqualisa_bathroom_max_duration"
ONLINE = "binary_sensor.aqualisa_bathroom_online"


class FakeFcmPushClient:
    """Stands in for firebase_messaging.FcmPushClient."""

    instances: list["FakeFcmPushClient"] = []

    def __init__(self, callback, fcm_config, credentials=None,
                 credentials_updated_callback=None, **kwargs):
        self.callback = callback
        self.started = False
        self.stopped = False
        self.connected = True
        FakeFcmPushClient.instances.append(self)

    async def checkin_or_register(self) -> str:
        return "fake-fcm-token"

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        if not self.started:
            # Like the real client, whose stop() fails before start() has run.
            raise TypeError("client was never started")
        self.stopped = True

    def is_started(self) -> bool:
        return self.started and self.connected and not self.stopped


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components."""
    return


@pytest.fixture(autouse=True)
def fake_fcm() -> type[FakeFcmPushClient]:
    FakeFcmPushClient.instances = []
    with patch("custom_components.aqualisa.coordinator.FcmPushClient", FakeFcmPushClient):
        yield FakeFcmPushClient


@pytest.fixture
def showers() -> list[dict]:
    """What the API's get_all_showers returns; tests may change it."""
    return [copy.deepcopy(SHOWER)]


@pytest.fixture
def mock_api(showers: list[dict]) -> SimpleNamespace:
    """Patch the API calls the integration makes."""
    mocks = SimpleNamespace(
        ensure_token=AsyncMock(),
        get_all_showers=AsyncMock(side_effect=lambda: copy.deepcopy(showers)),
        start_shower=AsyncMock(return_value={}),
        stop_shower=AsyncMock(return_value={}),
        update_shower=AsyncMock(return_value={}),
        register_push=AsyncMock(),
    )
    with patch.multiple(AqualisaApi, **vars(mocks)):
        yield mocks


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="user@example.com",
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_PASSWORD: "secret",
            CONF_REGION: "uk",
            "token_data": {
                "access_token": "access",
                "refresh_token": "refresh",
                "access_token_expires_at": 0,
                "refresh_token_expires_at": 0,
            },
        },
    )


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: SimpleNamespace
) -> AsyncGenerator[MockConfigEntry]:
    """Set the integration up, and unload it at the end of the test."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    yield config_entry
    if config_entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()


def push(entry: MockConfigEntry, **values) -> None:
    """Deliver a push message, as the FCM client would."""
    data = {"appliancesId": str(SHOWER_ID), **{key: str(value) for key, value in values.items()}}
    entry.runtime_data._on_notification({"data": data}, "persistent-id")
