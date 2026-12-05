"""Aqualisa Smart Shower integration."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AqualisaApi, AqualisaApiError, AqualisaAuthError
from .const import CONF_REGION, DOMAIN, REGION_UK
from .coordinator import AqualisaCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.WATER_HEATER,
    Platform.SENSOR,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Aqualisa from a config entry."""
    username: str = entry.data[CONF_USERNAME]
    _set_unique_id(hass, entry, username)

    api = AqualisaApi(async_get_clientsession(hass), entry.data.get(CONF_REGION, REGION_UK))

    def _persist_tokens(token_data: dict) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "token_data": token_data}
        )

    api.set_token_update_callback(_persist_tokens)

    # An account with MFA has no stored password: it cannot sign in without a
    # code, so once its refresh token runs out it has to be re-authenticated.
    if password := entry.data.get(CONF_PASSWORD):
        api.set_relogin_credentials(username, password)

    token_data = entry.data.get("token_data") or {}
    if token_data.get("access_token"):
        api.restore_tokens(token_data)

    coordinator = AqualisaCoordinator(hass, entry, api)
    try:
        await api.ensure_token()
        await coordinator.async_setup()
    except AqualisaAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except AqualisaApiError as err:
        # Network trouble or an API hiccup: Home Assistant retries the setup
        # with a growing delay, instead of leaving the entry failed.
        raise ConfigEntryNotReady(str(err)) from err

    entry.runtime_data = coordinator
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await coordinator.async_shutdown()
        raise

    return True


def _set_unique_id(hass: HomeAssistant, entry: ConfigEntry, username: str) -> None:
    """Give an entry made before 1.1 its account as unique ID, unless another entry has it."""
    if entry.unique_id is not None:
        return
    unique_id = username.lower()
    if any(
        other.unique_id == unique_id
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        _LOGGER.warning(
            "The Aqualisa account %s is set up more than once; remove the duplicate entry",
            username,
        )
        return
    hass.config_entries.async_update_entry(entry, unique_id=unique_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload Aqualisa config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: AqualisaCoordinator = entry.runtime_data
        await coordinator.async_shutdown()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete a removed entry's push credentials."""
    await AqualisaCoordinator.async_remove_stored_credentials(hass, entry)
