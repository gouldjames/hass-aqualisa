"""Data coordinator for Aqualisa integration."""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable
from datetime import datetime, timedelta, tzinfo

from firebase_messaging import FcmPushClient, FcmPushClientConfig, FcmRegisterConfig

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import AqualisaApi, AqualisaApiError, AqualisaAuthError, AqualisaConnectionError
from .const import (
    DOMAIN,
    DURATION_DEFAULT,
    FCM_API_KEY,
    FCM_APP_ID,
    FCM_PROJECT_ID,
    FCM_SENDER_ID,
    FLOW_MAX,
    FLOW_NAMES,
    KEY_APPLIANCES_ID,
    KEY_LIVE_AT_TEMPERATURE,
    KEY_LIVE_FLOW,
    KEY_LIVE_ON_OFF,
    KEY_LIVE_OUTLET,
    KEY_LIVE_TEMPERATURE,
    KEY_LIVE_TIME_RUN,
    KEY_REQUEST_FLOW,
    KEY_REQUEST_ON_OFF,
    KEY_REQUEST_OUTLET,
    KEY_REQUEST_TEMPERATURE,
    KEY_REQUEST_TIMER,
    KEY_SOURCE,
    KEY_TIMESTAMP,
    KEY_USAGE_AVG_TEMP,
    KEY_USAGE_RUN_TIME,
    ONLINE_TIMEOUT,
    SETTING_DURATION,
    SETTING_FLOW,
    SETTING_OUTLET,
    SETTING_TEMPERATURE,
    SOURCE_POLL,
    SOURCE_PUSH,
    TEMP_DEFAULT,
    TEMP_MAX,
    TEMP_MIN,
    UK_TIME_ZONE,
)
from .fcm_patch import apply_fcm_header_fix, apply_fcm_padding_patch

_LOGGER = logging.getLogger(__name__)

SIGNAL_SHOWER_UPDATE = f"{DOMAIN}_shower_update"

FCM_WATCHDOG_INTERVAL = 60  # seconds between watchdog checks while healthy
FCM_WATCHDOG_MAX_INTERVAL = 1800  # back off to 30 min while the client keeps dying
FCM_STARTUP_RETRIES = 10
# Before 1.1 every config entry shared this store. Each entry now has its own
# (this key plus the entry id), so two entries never load the same push identity.
FCM_CREDENTIALS_STORAGE_KEY = f"{DOMAIN}_fcm_credentials"
FCM_CREDENTIALS_STORAGE_VERSION = 1

# Fallback REST poll. Push is still the primary path; this only exists so that a
# broken push connection degrades to slow updates instead of freezing entities
# at their last known value indefinitely.
POLL_INTERVAL = timedelta(minutes=5)

# The poll returns the shower's last usage data, which can lag behind push. For
# this long after a push, a poll leaves the pushed state alone.
PUSH_GRACE = 120  # seconds

# Push messages older than this replay old state, and are dropped.
PUSH_MAX_AGE = 15  # seconds

# appliancesmodule/view reports live state as camelCase under lastUsageData,
# while push messages use snake_case. Normalise to the push names so entities
# have a single code path for both sources.
REST_TO_PUSH_KEYS = {
    "liveOnOff": KEY_LIVE_ON_OFF,
    "liveAtTemperature": KEY_LIVE_AT_TEMPERATURE,
    "liveFlow": KEY_LIVE_FLOW,
    "liveOutlet": KEY_LIVE_OUTLET,
    "liveTemperature": KEY_LIVE_TEMPERATURE,
    "liveTimeRun": KEY_LIVE_TIME_RUN,
    "requestOnOff": KEY_REQUEST_ON_OFF,
    "requestTemperature": KEY_REQUEST_TEMPERATURE,
    "requestOutlet": KEY_REQUEST_OUTLET,
    "requestFlow": KEY_REQUEST_FLOW,
    "requestTimer": KEY_REQUEST_TIMER,
    "usageRunTime": KEY_USAGE_RUN_TIME,
    "usageAverageTemperature": KEY_USAGE_AVG_TEMP,
}

# What the shower reports it was asked for. HA starts the shower with the same
# values, so the selects and the water heater always show what a start will use.
REQUEST_KEYS = (KEY_REQUEST_FLOW, KEY_REQUEST_OUTLET, KEY_REQUEST_TEMPERATURE)

# Settings that a running shower takes from appliancecontrolmodule/edit.
LIVE_SETTINGS = (SETTING_FLOW, SETTING_OUTLET, SETTING_TEMPERATURE)


def shower_id_of(shower: dict) -> int | None:
    """The id of a shower in an appliancesmodule/view payload."""
    return shower.get("appliancesId") or shower.get("id")


def credentials_store_key(entry_id: str) -> str:
    """The storage key of one config entry's FCM credentials."""
    return f"{FCM_CREDENTIALS_STORAGE_KEY}_{entry_id}"


def normalise_live(shower: dict) -> dict:
    """Build a push-shaped live state dict from a REST shower payload."""
    usage = shower.get("lastUsageData") or {}
    live = {
        push_key: str(usage[rest_key])
        for rest_key, push_key in REST_TO_PUSH_KEYS.items()
        if usage.get(rest_key) is not None
    }
    if live:
        shower_id = shower_id_of(shower)
        if shower_id:
            live[KEY_APPLIANCES_ID] = str(shower_id)
        live[KEY_SOURCE] = SOURCE_POLL
    return live


def parse_push_message(raw) -> dict | None:
    """Parse FCM message into dict. Handles both dict and pipe-delimited string formats."""
    if isinstance(raw, dict):
        # If the dict already has the keys we need, return it directly
        if any(key in raw for key in (KEY_APPLIANCES_ID, KEY_LIVE_ON_OFF)):
            return {key: str(value) for key, value in raw.items()}
        # Check for nested message/body
        message = raw.get("message", "") or raw.get("body", "")
        if isinstance(message, dict):
            return {key: str(value) for key, value in message.items()}
        if isinstance(message, str) and message:
            raw = message
        else:
            # Try all string values for pipe-delimited format
            for value in raw.values():
                if isinstance(value, str) and "|" in value:
                    raw = value
                    break
            else:
                return None

    if not isinstance(raw, str) or not raw:
        return None

    result = {}
    for part in raw.split("|"):
        # Format: <key>:<value> or key:value (may have angle brackets)
        cleaned = part.replace(">:<", "|").replace("<", "").replace(">", "")
        segments = cleaned.split("|") if "|" in cleaned else cleaned.split(":", 1)
        if len(segments) == 2 and segments[0] and segments[1]:
            result[segments[0].strip()] = segments[1].strip()

    return result or None


def push_age(timestamp: str) -> float | None:
    """Seconds since a push message's timestamp, or None if it is unreadable."""
    try:
        sent = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=dt_util.UTC)  # push timestamps are UTC
    return (dt_util.utcnow() - sent).total_seconds()


class AqualisaCoordinator:
    """Coordinates data for all Aqualisa showers."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: AqualisaApi):
        self.hass = hass
        self.entry = entry
        self.api = api
        self.showers: dict[int, dict] = {}  # shower_id -> shower data
        self.available = True
        self._settings: dict[int, dict] = {}
        self._running: dict[int, bool] = {}
        # The request values each shower last reported, to tell a poll that
        # repeats old usage data from one that carries a change.
        self._reported: dict[int, dict[str, str]] = {}
        self._last_push: dict[int, datetime] = {}
        self._known_ids: set[int] = set()
        self._uk_time_zone: tzinfo = dt_util.UTC
        self._poll_lock = asyncio.Lock()
        self._fcm_client: FcmPushClient | None = None
        self._fcm_credentials: dict | None = None
        self._fcm_token: str | None = None
        self._installation_id: str = str(uuid.uuid4())
        self._registered_token: str | None = None
        self._registration_delay: float = FCM_WATCHDOG_INTERVAL
        self._next_registration: float = 0
        self._watchdog_task: asyncio.Task | None = None
        self._unsub_poll = None
        self._shutting_down: bool = False
        self._credential_store = Store(
            hass, FCM_CREDENTIALS_STORAGE_VERSION, credentials_store_key(entry.entry_id)
        )

    # Setup and polling

    async def async_setup(self) -> None:
        """Initial data fetch and FCM setup."""
        self._uk_time_zone = await dt_util.async_get_time_zone(UK_TIME_ZONE) or dt_util.UTC
        await self.async_refresh()
        self._known_ids = set(self.showers)
        await self._async_load_fcm_credentials()
        # The watchdog performs the initial start and then supervises it. Starting
        # FCM here would block config entry setup for minutes when the network is
        # down, since startup retries back off up to 60s each.
        self._watchdog_task = self.entry.async_create_background_task(
            self.hass, self._async_fcm_watchdog(), f"{DOMAIN} push {self.entry.entry_id}"
        )
        self._unsub_poll = async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL)

    async def async_refresh(self) -> set[int]:
        """Fetch every shower from the API and take in its state.

        Returns the ids of the showers the account has now.
        """
        showers = await self.api.get_all_showers()
        seen: set[int] = set()
        for shower in showers:
            shower_id = shower_id_of(shower)
            if not shower_id:
                continue
            seen.add(shower_id)
            previous = self.showers.get(shower_id)
            self.showers[shower_id] = shower
            if previous is not None and self._recently_pushed(shower_id):
                # The usage data can lag behind push; keep what push said.
                shower["_live"] = previous.get("_live") or {}
                continue
            shower["_live"] = normalise_live(shower)
            self._take_in(shower_id, shower["_live"])
        _LOGGER.debug("Refreshed %d showers", len(seen))
        return seen

    async def _async_poll(self, _now=None) -> None:
        """Refresh over REST and update the entities."""
        if self._poll_lock.locked():
            return
        async with self._poll_lock:
            try:
                seen = await self.async_refresh()
            except AqualisaAuthError:
                if self.available:
                    _LOGGER.warning("Aqualisa rejected the stored credentials; asking to sign in again")
                self.entry.async_start_reauth(self.hass)
                self._set_available(False)
                return
            except AqualisaApiError as err:
                if self.available:
                    _LOGGER.warning("Aqualisa refresh failed: %s", err)
                self._set_available(False)
                return
            except Exception:
                _LOGGER.exception("Unexpected error refreshing Aqualisa")
                self._set_available(False)
                return

        if seen != self._known_ids:
            # Entities are made per shower at setup, so a reload picks up a new
            # shower and drops a removed one.
            _LOGGER.info("The showers on the Aqualisa account changed; reloading")
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
            return
        self.available = True
        self._notify_all()

    # State that entities read

    def signal(self, shower_id: int) -> str:
        """Dispatcher signal sent whenever a shower's state may have changed."""
        return f"{SIGNAL_SHOWER_UPDATE}_{self.entry.entry_id}_{shower_id}"

    def live_state(self, shower_id: int) -> dict | None:
        """Last known live state for a shower, in push message form."""
        return (self.showers.get(shower_id) or {}).get("_live") or None

    def outlets(self, shower_id: int) -> list[dict]:
        """The shower's outlets, as the API lists them."""
        return (self.showers.get(shower_id) or {}).get("outlets") or []

    def outlet_id_for(self, shower_id: int, number: int) -> int | None:
        """The outletsId for an outlet number a shower reported.

        The shower reports outlets by orderNumber; fall back to outletsId in case
        a message carries that instead.
        """
        outlets = self.outlets(shower_id)
        for outlet in outlets:
            if outlet.get("orderNumber") == number:
                return outlet.get("outletsId")
        for outlet in outlets:
            if outlet.get("outletsId") == number:
                return number
        return None

    def settings(self, shower_id: int) -> dict:
        """The flow, outlet, temperature and duration HA starts the shower with."""
        settings = self._settings.get(shower_id)
        if settings is None:
            outlets = self.outlets(shower_id)
            settings = self._settings[shower_id] = {
                SETTING_FLOW: FLOW_MAX,
                SETTING_OUTLET: outlets[0].get("outletsId") if outlets else None,
                SETTING_TEMPERATURE: float(TEMP_DEFAULT),
                SETTING_DURATION: DURATION_DEFAULT,
            }
        return settings

    def is_running(self, shower_id: int) -> bool:
        """Whether the shower is on, or has been asked to turn on."""
        return self._running.get(shower_id, False)

    def is_online(self, shower_id: int) -> bool | None:
        """Whether the shower has been heard from in the last ONLINE_TIMEOUT."""
        now = dt_util.utcnow()
        last_push = self._last_push.get(shower_id)
        if last_push is not None and (now - last_push).total_seconds() < ONLINE_TIMEOUT:
            return True
        last_seen = self._last_seen(shower_id)
        if last_seen is None:
            return None if last_push is None else False
        return (now - last_seen).total_seconds() < ONLINE_TIMEOUT

    def _last_seen(self, shower_id: int) -> datetime | None:
        """The shower's lastSeen, as an aware datetime.

        appliancesmodule/view gives lastSeen without a time zone, in UK local
        time. Comparing it with the clock of the machine running Home Assistant
        would only be right when that clock is on UK time too.
        """
        raw = (self.showers.get(shower_id) or {}).get("lastSeen")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            last_seen = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=self._uk_time_zone)
        return last_seen

    def _recently_pushed(self, shower_id: int) -> bool:
        last_push = self._last_push.get(shower_id)
        return (
            last_push is not None
            and (dt_util.utcnow() - last_push).total_seconds() < PUSH_GRACE
        )

    def _take_in(self, shower_id: int, data: dict) -> None:
        """Update the running state and settings from what the shower reports."""
        live_on = data.get(KEY_LIVE_ON_OFF)
        requested_on = data.get(KEY_REQUEST_ON_OFF)
        if live_on is not None or requested_on is not None:
            # On while either says so: requested covers a shower that is
            # starting, live one that is still stopping.
            self._running[shower_id] = "1" in (live_on, requested_on)

        from_poll = data.get(KEY_SOURCE) == SOURCE_POLL
        reported = self._reported.setdefault(shower_id, {})
        settings = self.settings(shower_id)
        for key in REQUEST_KEYS:
            value = data.get(key)
            if value is None:
                continue
            unchanged = reported.get(key) == value
            reported[key] = value
            if from_poll and unchanged:
                # A poll repeats the last usage data every five minutes, so only
                # a change means the shower was used. Taking it in regardless
                # would undo a flow, outlet or temperature picked in HA since.
                continue
            self._apply_reported(shower_id, settings, key, value)

    def _apply_reported(self, shower_id: int, settings: dict, key: str, value: str) -> None:
        try:
            if key == KEY_REQUEST_FLOW:
                flow = int(value)
                if flow in FLOW_NAMES:
                    settings[SETTING_FLOW] = flow
            elif key == KEY_REQUEST_TEMPERATURE:
                temperature = float(value)
                if TEMP_MIN <= temperature <= TEMP_MAX:
                    settings[SETTING_TEMPERATURE] = temperature
            elif key == KEY_REQUEST_OUTLET:
                outlet_id = self.outlet_id_for(shower_id, int(value))
                if outlet_id is not None:
                    settings[SETTING_OUTLET] = outlet_id
        except (TypeError, ValueError):
            _LOGGER.debug("Ignoring unreadable %s=%r for shower %s", key, value, shower_id)

    # Commands

    async def async_start(self, shower_id: int) -> None:
        """Start the shower with its current settings."""
        settings = self.settings(shower_id)
        outlet_id = settings[SETTING_OUTLET]
        if outlet_id is None:
            raise HomeAssistantError(f"Aqualisa shower {shower_id} has no outlets")
        await self._async_call(self.api.start_shower(
            shower_id, outlet_id, settings[SETTING_FLOW],
            settings[SETTING_TEMPERATURE], settings[SETTING_DURATION],
        ))
        self._running[shower_id] = True
        self._notify(shower_id)

    async def async_stop(self, shower_id: int) -> None:
        """Stop the shower."""
        await self._async_call(self.api.stop_shower(shower_id))
        self._running[shower_id] = False
        self._notify(shower_id)

    async def async_change_settings(self, shower_id: int, changes: dict) -> None:
        """Change settings, and send them to the shower if it is running."""
        settings = self.settings(shower_id)
        updated = {**settings, **changes}
        if self.is_running(shower_id) and any(
            updated[key] != settings[key] for key in LIVE_SETTINGS
        ):
            await self._async_call(self.api.update_shower(
                shower_id, updated[SETTING_OUTLET], updated[SETTING_FLOW],
                updated[SETTING_TEMPERATURE],
            ))
        settings.update(changes)
        self._notify(shower_id)

    async def _async_call(self, request: Awaitable) -> None:
        """Await an API command, turning its failure into a HomeAssistantError."""
        try:
            await request
        except AqualisaAuthError as err:
            self.entry.async_start_reauth(self.hass)
            raise HomeAssistantError("Aqualisa needs you to sign in again") from err
        except AqualisaConnectionError as err:
            raise HomeAssistantError(f"Could not reach Aqualisa: {err}") from err
        except AqualisaApiError as err:
            raise HomeAssistantError(f"Aqualisa rejected the command: {err}") from err

    def _notify(self, shower_id: int) -> None:
        async_dispatcher_send(self.hass, self.signal(shower_id))

    def _notify_all(self) -> None:
        for shower_id in self.showers:
            self._notify(shower_id)

    def _set_available(self, available: bool) -> None:
        if available != self.available:
            self.available = available
            self._notify_all()

    # Push

    def _on_notification(self, notification: dict, persistent_id: str, obj=None) -> None:
        """Handle incoming FCM notification."""
        if self._shutting_down:
            return
        _LOGGER.debug("FCM raw notification: %s", notification)

        # Try to extract the data payload
        raw_data = notification.get("data") or notification
        parsed = parse_push_message(raw_data)
        if not parsed:
            _LOGGER.debug("Could not parse FCM message: %s", notification)
            return

        try:
            shower_id = int(parsed[KEY_APPLIANCES_ID])
        except (KeyError, TypeError, ValueError):
            _LOGGER.debug("No usable appliancesId in FCM message: %s", parsed)
            return

        if (timestamp := parsed.get(KEY_TIMESTAMP)) is not None:
            age = push_age(timestamp)
            if age is not None and age > PUSH_MAX_AGE:
                _LOGGER.debug("Discarding stale push message (%.1fs old)", age)
                return

        if shower_id not in self.showers:
            _LOGGER.debug("Push message for unknown shower %d", shower_id)
            return

        parsed[KEY_SOURCE] = SOURCE_PUSH
        _LOGGER.debug("FCM update for shower %d: %s", shower_id, parsed)
        self._last_push[shower_id] = dt_util.utcnow()
        self.showers[shower_id].setdefault("_live", {}).update(parsed)
        self._take_in(shower_id, parsed)
        if not self.available:
            self._set_available(True)
        else:
            self._notify(shower_id)

    def _on_credentials_updated(self, credentials: dict) -> None:
        """Handle FCM credentials update."""
        _LOGGER.debug("FCM credentials updated")
        self._fcm_credentials = credentials
        # Persist credentials so we reuse the same push token after restart
        self.entry.async_create_task(
            self.hass,
            self._credential_store.async_save({
                "credentials": credentials,
                "installation_id": self._installation_id,
            }),
        )

    async def _async_load_fcm_credentials(self) -> None:
        """Restore this entry's FCM credentials, moving them from the old shared store."""
        stored = await self._credential_store.async_load()
        if stored is None:
            legacy = Store(self.hass, FCM_CREDENTIALS_STORAGE_VERSION, FCM_CREDENTIALS_STORAGE_KEY)
            stored = await legacy.async_load()
            if stored:
                # Claim the shared store for this entry and remove it, so a
                # second entry cannot load the same push identity.
                await self._credential_store.async_save(stored)
                await legacy.async_remove()
                _LOGGER.debug("Moved FCM credentials to this entry's own store")
        if stored:
            self._fcm_credentials = stored.get("credentials")
            self._installation_id = stored.get("installation_id", self._installation_id)
            _LOGGER.debug("Restored persisted FCM credentials")

    @staticmethod
    async def async_remove_stored_credentials(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Delete a removed entry's FCM credentials."""
        await Store(
            hass, FCM_CREDENTIALS_STORAGE_VERSION, credentials_store_key(entry.entry_id)
        ).async_remove()

    async def _async_start_fcm(self) -> bool:
        """Start FCM push notification listener with retries."""
        apply_fcm_padding_patch()
        apply_fcm_header_fix()

        fcm_config = FcmRegisterConfig(
            project_id=FCM_PROJECT_ID,
            app_id=FCM_APP_ID,
            api_key=FCM_API_KEY,
            messaging_sender_id=FCM_SENDER_ID,
        )
        client_config = FcmPushClientConfig(
            connection_retry_count=10,
            log_warn_limit=5,
        )
        http_session = async_get_clientsession(self.hass)

        for attempt in range(FCM_STARTUP_RETRIES):
            if self._shutting_down:
                return False
            self._fcm_client = FcmPushClient(
                callback=self._on_notification,
                fcm_config=fcm_config,
                credentials=self._fcm_credentials,
                credentials_updated_callback=self._on_credentials_updated,
                config=client_config,
                http_client_session=http_session,
            )
            try:
                _LOGGER.debug("Starting Aqualisa FCM push client (attempt %d)", attempt + 1)
                self._fcm_token = await self._fcm_client.checkin_or_register()
                await self._fcm_client.start()
            except Exception:
                await self._async_stop_fcm_client()
                delay = min(2 ** attempt, 60)
                _LOGGER.warning(
                    "FCM startup failed (attempt %d/%d), retrying in %ds",
                    attempt + 1, FCM_STARTUP_RETRIES, delay, exc_info=True,
                )
                await asyncio.sleep(delay)
                continue

            if not self._fcm_token:
                _LOGGER.error("Could not obtain push token - live updates will not work")
            _LOGGER.debug("Aqualisa FCM listener started")
            return True

        _LOGGER.error("Failed to start FCM listener after %d attempts", FCM_STARTUP_RETRIES)
        return False

    async def _async_register_push_token(self) -> None:
        """Register the push token with Aqualisa until that succeeds.

        Registration is repeated only when the token changes. A failed attempt
        is retried with a growing delay, so a refusal does not leave push off
        until Home Assistant restarts.
        """
        token = self._fcm_token
        if not token or token == self._registered_token or time.monotonic() < self._next_registration:
            return
        try:
            await self.api.register_push(self._installation_id, token)
        except AqualisaApiError as err:
            if isinstance(err, AqualisaAuthError):
                self.entry.async_start_reauth(self.hass)
            _LOGGER.warning(
                "Could not register for Aqualisa push updates (%s); retrying in %ds",
                err, self._registration_delay,
            )
            self._next_registration = time.monotonic() + self._registration_delay
            self._registration_delay = min(self._registration_delay * 2, FCM_WATCHDOG_MAX_INTERVAL)
            return
        self._registered_token = token
        self._registration_delay = FCM_WATCHDOG_INTERVAL
        _LOGGER.debug("Registered the push token with Aqualisa")

    async def _async_fcm_watchdog(self) -> None:
        """Start the FCM client, keep its token registered, and restart it if it dies."""
        await self._async_start_fcm()

        interval = FCM_WATCHDOG_INTERVAL
        while not self._shutting_down:
            try:
                await self._async_register_push_token()
            except Exception:
                _LOGGER.exception("Unexpected error registering the push token")
            await asyncio.sleep(interval)
            if self._shutting_down:
                break

            if self._fcm_client is not None and self._fcm_client.is_started():
                interval = FCM_WATCHDOG_INTERVAL
                continue

            # Back off while it keeps dying. A client that fails repeatedly is
            # usually failing for a reason a restart cannot fix, and each restart
            # costs a checkin round trip.
            interval = min(interval * 2, FCM_WATCHDOG_MAX_INTERVAL)
            _LOGGER.warning(
                "FCM client is not running, restarting (next check in %ds)", interval
            )
            await self._async_stop_fcm_client()
            await self._async_start_fcm()

    async def _async_stop_fcm_client(self) -> None:
        """Stop the FCM client, whatever state it is in."""
        client, self._fcm_client = self._fcm_client, None
        if client is None:
            return
        try:
            await client.stop()
        except Exception:
            # stop() raises on a client whose start() never ran; there is
            # nothing to stop then.
            _LOGGER.debug("Stopping the FCM client failed", exc_info=True)

    async def async_shutdown(self) -> None:
        """Shut down FCM listener, watchdog and poller."""
        self._shutting_down = True
        if self._unsub_poll:
            self._unsub_poll()
            self._unsub_poll = None
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            try:
                await self._watchdog_task
            except asyncio.CancelledError:
                pass
            except Exception:
                _LOGGER.debug("The push watchdog had failed", exc_info=True)
            self._watchdog_task = None
        # Stop the client even when it is not fully connected: one left
        # reconnecting would keep running after the entry is unloaded.
        await self._async_stop_fcm_client()
        _LOGGER.debug("Aqualisa FCM listener stopped")
