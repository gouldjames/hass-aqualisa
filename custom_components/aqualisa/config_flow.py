"""Config flow for Aqualisa integration."""

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AqualisaApi, AqualisaApiError, AqualisaConnectionError
from .const import CONF_MFA_TYPE, CONF_REGION, DOMAIN, REGION_EU, REGION_UK

_LOGGER = logging.getLogger(__name__)


def login_error(err: AqualisaApiError) -> str:
    """The form error to show for a failed login."""
    if isinstance(err, AqualisaConnectionError):
        return "cannot_connect"
    if "username_or_password_incorrect" in err.codes:
        return "invalid_auth"
    if "account_locked" in err.codes:
        return "account_locked"
    _LOGGER.error("Login failed: %s", err)
    return "cannot_connect"


class AqualisaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Aqualisa."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Put the sign-out option behind the integration's Configure button."""
        return AqualisaOptionsFlow()

    def __init__(self) -> None:
        self._username: str = ""
        self._password: str = ""
        self._region: str = REGION_UK
        self._mfa_token: str = ""
        self._mfa_type: str = ""
        self._mfa_types: list[str] = []
        self._mfa_used = False
        self._token_data: dict = {}

    def _api(self) -> AqualisaApi:
        return AqualisaApi(async_get_clientsession(self.hass), self._region)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the initial login step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._username = user_input[CONF_USERNAME]
            self._password = user_input[CONF_PASSWORD]
            self._region = user_input.get(CONF_REGION, REGION_UK)

            await self.async_set_unique_id(self._username.lower())
            self._abort_if_unique_id_configured()

            try:
                return await self._async_login()
            except AqualisaApiError as err:
                errors["base"] = login_error(err)
            except Exception:
                _LOGGER.exception("Unexpected error during login")
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): str,
                vol.Optional(CONF_REGION, default=REGION_UK): vol.In({
                    REGION_UK: "United Kingdom",
                    REGION_EU: "Europe",
                }),
            }),
            errors=errors,
        )

    async def _async_login(self) -> ConfigFlowResult:
        """Sign in, then finish or go on to the MFA steps."""
        api = self._api()
        details = await api.login(self._username, self._password)
        self._token_data = api.token_data

        mfa_details = details.get("mfaDetails") or {}
        if not mfa_details.get("bEnabled"):
            return self._finish_entry()

        self._mfa_used = True
        self._mfa_token = mfa_details.get("mfaToken", "")
        self._mfa_types = mfa_details.get("enabledMfaChallengeTypes") or []
        self._token_data = {}  # Not authenticated yet

        if len(self._mfa_types) == 1:
            self._mfa_type = self._mfa_types[0]
            # Auto-request challenge
            await api.mfa_challenge(self._mfa_token, self._mfa_type)
            return await self.async_step_mfa_code()

        return await self.async_step_mfa_select()

    async def async_step_mfa_select(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Select MFA challenge type."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._mfa_type = user_input[CONF_MFA_TYPE]
            try:
                await self._api().mfa_challenge(self._mfa_token, self._mfa_type)
            except AqualisaConnectionError:
                errors["base"] = "cannot_connect"
            except AqualisaApiError:
                errors["base"] = "mfa_failed"
            else:
                return await self.async_step_mfa_code()

        options = {challenge_type: challenge_type for challenge_type in self._mfa_types}
        return self.async_show_form(
            step_id="mfa_select",
            data_schema=vol.Schema({
                vol.Required(CONF_MFA_TYPE): vol.In(options),
            }),
            errors=errors,
        )

    async def async_step_mfa_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Enter MFA code."""
        errors: dict[str, str] = {}

        if user_input is not None:
            api = self._api()
            try:
                await api.mfa_login(self._mfa_token, user_input["mfa_code"], self._mfa_type)
            except AqualisaConnectionError:
                errors["base"] = "cannot_connect"
            except AqualisaApiError as err:
                if "mfa_code_invalid" in err.codes:
                    errors["base"] = "invalid_mfa"
                else:
                    errors["base"] = "mfa_failed"
            else:
                self._token_data = api.token_data
                return self._finish_entry()

        return self.async_show_form(
            step_id="mfa_code",
            data_schema=vol.Schema({
                vol.Required("mfa_code"): str,
            }),
            errors=errors,
            description_placeholders={"mfa_type": self._mfa_type},
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle re-authentication when tokens expire."""
        self._username = entry_data.get(CONF_USERNAME, "")
        self._region = entry_data.get(CONF_REGION, REGION_UK)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm re-authentication with password (and MFA if needed)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            try:
                return await self._async_login()
            except AqualisaApiError as err:
                errors["base"] = login_error(err)
            except Exception:
                _LOGGER.exception("Unexpected error during re-auth")
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({
                vol.Required(CONF_PASSWORD): str,
            }),
            errors=errors,
            description_placeholders={"username": self._username},
        )

    def _finish_entry(self) -> ConfigFlowResult:
        """Create or update the config entry."""
        data = {
            CONF_USERNAME: self._username,
            CONF_REGION: self._region,
            "token_data": self._token_data,
        }
        if not self._mfa_used:
            # Kept so the integration can sign in again by itself when the
            # refresh token runs out. An MFA account cannot do that without a
            # code, so its password would be stored for nothing.
            data[CONF_PASSWORD] = self._password
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        return self.async_create_entry(title=self._username, data=data)


class AqualisaOptionsFlow(OptionsFlow):
    """The integration's one option: sign out of the Aqualisa account."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm, then forget the stored password and session."""
        entry = self.config_entry
        if user_input is None:
            return self.async_show_form(
                step_id="init",
                data_schema=vol.Schema({}),
                description_placeholders={"username": entry.data.get(CONF_USERNAME, "")},
            )

        if entry.state is ConfigEntryState.LOADED:
            # The client the coordinator is using holds the password and writes
            # every new token back to the entry. Signing it out first stops a
            # refresh that is already under way from undoing this.
            entry.runtime_data.api.sign_out()

        self.hass.config_entries.async_update_entry(entry, data={
            key: value for key, value in entry.data.items()
            if key not in (CONF_PASSWORD, "token_data")
        })
        # Setting up with neither a session nor a password fails to
        # authenticate, which is what makes Home Assistant ask for the
        # password again.
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="signed_out")
