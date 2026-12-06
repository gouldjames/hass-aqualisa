"""Aqualisa Cloud API client."""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone

import aiohttp

from .const import BASE_URL_EU, BASE_URL_UK, REGION_EU

# Reads are retried a couple of times after a network error. Requests that
# change something (start, stop, edit, sign-in) are never retried: a start
# that arrives minutes late is worse than one that fails, because nobody may
# be there to see the water running.
READ_RETRIES = 2
RETRY_DELAY = 2  # seconds before the first retry, doubled after each one
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)

# Error codes that mean the stored credentials are wrong, as opposed to the
# request failing for some other reason.
AUTH_ERROR_CODES = frozenset({"username_or_password_incorrect", "account_locked"})

_LOGGER = logging.getLogger(__name__)


def _error_codes(errors: list) -> list[str]:
    """The messageCode of each error in an API reply."""
    return [error.get("messageCode", "") for error in errors if isinstance(error, dict)]


class AqualisaApiError(Exception):
    """Aqualisa API error."""

    def __init__(self, message: str, errors: list | None = None):
        super().__init__(message)
        self.errors = errors or []

    @property
    def codes(self) -> list[str]:
        """The messageCode of each error the API returned."""
        return _error_codes(self.errors)


class AqualisaConnectionError(AqualisaApiError):
    """The Aqualisa cloud could not be reached, or its reply was unreadable."""


class AqualisaAuthError(AqualisaApiError):
    """The credentials were rejected, or signing in again needs an MFA code."""


class AqualisaUnauthorizedError(AqualisaApiError):
    """The API rejected the access token (HTTP 401)."""


class AqualisaApi:
    """Aqualisa Cloud API client."""

    def __init__(self, session: aiohttp.ClientSession, region: str = "uk"):
        self._session = session
        self._region = region
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._access_token_expires_at: float = 0
        self._refresh_token_expires_at: float = 0
        self._username: str | None = None
        self._password: str | None = None
        self._token_update_callback: Callable[[dict], None] | None = None
        # Set once the stored credentials have been rejected. From then on
        # every call fails straight away instead of trying the same password
        # again, which would risk locking the account. Cleared by a new client,
        # which is what a reload after re-authentication creates.
        self._auth_failed = False

    def set_relogin_credentials(self, username: str, password: str) -> None:
        """Store credentials for automatic re-login on token expiry."""
        self._username = username
        self._password = password

    def set_token_update_callback(self, callback: Callable[[dict], None]) -> None:
        """Register a callback invoked with token_data whenever tokens change."""
        self._token_update_callback = callback

    @property
    def base_url(self) -> str:
        if self._region == REGION_EU:
            return BASE_URL_EU
        return BASE_URL_UK

    @property
    def access_token(self) -> str | None:
        return self._access_token

    @property
    def refresh_token(self) -> str | None:
        return self._refresh_token

    @property
    def token_data(self) -> dict:
        return {
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "access_token_expires_at": self._access_token_expires_at,
            "refresh_token_expires_at": self._refresh_token_expires_at,
        }

    def restore_tokens(self, data: dict) -> None:
        self._access_token = data.get("access_token")
        self._refresh_token = data.get("refresh_token")
        self._access_token_expires_at = data.get("access_token_expires_at") or 0
        self._refresh_token_expires_at = data.get("refresh_token_expires_at") or 0

    def sign_out(self) -> None:
        """Forget the tokens and the credentials, and report no more tokens.

        A request already in flight can finish, but this client can no longer
        refresh, sign in again, or write tokens back to the config entry.
        """
        self._access_token = None
        self._refresh_token = None
        self._access_token_expires_at = 0
        self._refresh_token_expires_at = 0
        self._username = None
        self._password = None
        self._token_update_callback = None
        self._auth_failed = True

    async def _request(
        self, method: str, path: str = "", role: str = "appuserrole",
        body: dict | None = None, auth: bool = True, *, url: str | None = None,
    ) -> dict:
        """Send one request and return its JSON body.

        GET requests are retried after a network error; nothing else is. A 401
        refreshes the access token once and repeats the request.
        """
        if url is None:
            url = f"{self.base_url}/{role}/{path}" if role else f"{self.base_url}/{path}"
        attempts = READ_RETRIES + 1 if method == "GET" else 1
        attempt = 0
        refreshed = False
        while True:
            try:
                return await self._send(method, url, body, auth)
            except AqualisaUnauthorizedError:
                if not auth or refreshed:
                    raise
                refreshed = True
                _LOGGER.debug("Access token rejected, refreshing it and retrying")
                await self.ensure_token(force=True)
            except AqualisaConnectionError as err:
                attempt += 1
                if attempt >= attempts:
                    raise
                delay = RETRY_DELAY * 2 ** (attempt - 1)
                _LOGGER.debug(
                    "Aqualisa request failed (attempt %d/%d): %s. Retrying in %ds",
                    attempt, attempts, err, delay,
                )
                await asyncio.sleep(delay)

    async def _send(self, method: str, url: str, body: dict | None, auth: bool) -> dict:
        headers = {"accept": "application/json"}
        if auth and self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        options: dict = {"headers": headers, "timeout": REQUEST_TIMEOUT}
        if method != "GET":
            options["json"] = body or {}

        status = None
        try:
            async with self._session.request(method, url, **options) as resp:
                status = resp.status
                if status == 401:
                    raise AqualisaUnauthorizedError("Unauthorized (401)")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise AqualisaConnectionError(f"Cannot reach Aqualisa: {err!r}") from err
        except ValueError as err:
            # Not JSON: typically an HTML error page from a proxy in front of the API.
            raise AqualisaConnectionError(
                f"Unreadable reply from Aqualisa (HTTP {status})"
            ) from err

        if not isinstance(data, dict):
            raise AqualisaConnectionError(f"Unexpected reply from Aqualisa (HTTP {status})")
        if data.get("status") != "1":
            errors = data.get("errors") or []
            raise AqualisaApiError(f"API error: {_error_codes(errors)}", errors)
        return data

    def _store_tokens(self, details: dict) -> None:
        now = time.time()
        self._access_token = details["accessToken"]
        self._access_token_expires_at = now + details.get("expiresIn", 3600)
        self._refresh_token = details.get("refreshToken", self._refresh_token)
        if details.get("refreshTokenExpiresIn"):
            self._refresh_token_expires_at = now + details["refreshTokenExpiresIn"]
        if self._token_update_callback is not None:
            try:
                self._token_update_callback(self.token_data)
            except Exception:
                _LOGGER.exception("Aqualisa token update callback failed")

    async def login(self, username: str, password: str) -> dict:
        """Login and return response details (may contain mfaDetails).

        Raises AqualisaAuthError when the username or password is rejected.
        """
        try:
            data = await self._request("POST", "authmodule/login", role="publicrole", body={
                "accountType": "AppUser",
                "username": username,
                "password": password,
                "rememberMe": True,
            }, auth=False)
        except AqualisaConnectionError:
            raise
        except AqualisaApiError as err:
            if AUTH_ERROR_CODES.intersection(err.codes):
                raise AqualisaAuthError(str(err), err.errors) from err
            raise
        details = data.get("details") or {}
        if details.get("accessToken"):
            self._store_tokens(details)
        return details

    async def mfa_challenge(self, mfa_token: str, challenge_type: str) -> dict:
        """Request MFA challenge (SMS or Email)."""
        data = await self._request("POST", "authmodule/mfa/challenge", role="publicrole", body={
            "mfaToken": mfa_token,
            "challengeType": challenge_type,
        }, auth=False)
        return data.get("details") or {}

    async def mfa_login(self, mfa_token: str, mfa_code: str, challenge_type: str) -> dict:
        """Complete MFA login."""
        data = await self._request("POST", "authmodule/mfa/login", role="publicrole", body={
            "mfaToken": mfa_token,
            "mfaCode": mfa_code,
            "challengeType": challenge_type,
            "rememberMe": True,
        }, auth=False)
        details = data.get("details") or {}
        if not details.get("accessToken"):
            raise AqualisaApiError("MFA login returned no access token")
        self._store_tokens(details)
        return details

    async def ensure_token(self, force: bool = False) -> None:
        """Make sure there is a valid access token.

        Refreshes the access token when it has expired (or when force is set),
        and signs in again with the stored password if the refresh fails. Raises
        AqualisaAuthError when that is impossible: no stored password, a
        rejected password, or an account that needs an MFA code.
        """
        if self._auth_failed:
            raise AqualisaAuthError("Aqualisa rejected the stored credentials; re-authenticate")

        now = time.time()
        if not force and self._access_token and now < self._access_token_expires_at - 60:
            return

        # An expiry of 0 means the API never said when the refresh token
        # expires, so it is worth trying.
        if self._refresh_token and (
            not self._refresh_token_expires_at or now < self._refresh_token_expires_at - 60
        ):
            _LOGGER.debug("Refreshing Aqualisa access token")
            try:
                data = await self._request("POST", "authmodule/refresh", role="publicrole", body={
                    "accessToken": self._access_token,
                    "refreshToken": self._refresh_token,
                }, auth=False)
            except AqualisaConnectionError:
                raise
            except AqualisaApiError as err:
                _LOGGER.warning("Aqualisa token refresh failed (%s), signing in again", err)
            else:
                details = data.get("details") or {}
                if details.get("accessToken"):
                    self._store_tokens(details)
                    return
                _LOGGER.warning("Aqualisa token refresh returned no token, signing in again")

        if not (self._username and self._password):
            self._auth_failed = True
            raise AqualisaAuthError("Aqualisa session expired and no password is stored")

        _LOGGER.info("Signing in to Aqualisa again")
        try:
            details = await self.login(self._username, self._password)
        except AqualisaAuthError:
            self._auth_failed = True
            raise
        if not details.get("accessToken"):
            self._auth_failed = True
            raise AqualisaAuthError("Signing in to Aqualisa again needs an MFA code")

    async def list_homes(self) -> list[dict]:
        await self.ensure_token()
        data = await self._request("GET", "homesmodule/list")
        return (data.get("details") or {}).get("homes") or []

    async def list_showers(self, home_id: int) -> list[dict]:
        await self.ensure_token()
        data = await self._request("GET", f"appliancesmodule/list?id={home_id}")
        return (data.get("details") or {}).get("appliances") or []

    async def view_shower(self, shower_id: int) -> dict:
        await self.ensure_token()
        data = await self._request("GET", f"appliancesmodule/view?Id={shower_id}")
        return data.get("details") or {}

    async def start_shower(
        self, shower_id: int, outlet_id: int, flow: int, temperature: float,
        duration: int,
    ) -> dict:
        await self.ensure_token()
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        data = await self._request("POST", "appliancecontrolmodule/start", body={
            "appliancesId": shower_id,
            "outletsId": outlet_id,
            "flow": flow,
            "temperature": temperature,
            "timestamp": timestamp,
            "maximumDuration": duration,
        })
        return data.get("details") or {}

    async def stop_shower(self, shower_id: int) -> dict:
        await self.ensure_token()
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        data = await self._request("POST", "appliancecontrolmodule/stop", body={
            "appliancesId": shower_id,
            "timestamp": timestamp,
        })
        return data.get("details") or {}

    async def update_shower(
        self, shower_id: int, outlet_id: int, flow: int, temperature: float,
    ) -> dict:
        await self.ensure_token()
        data = await self._request("POST", "appliancecontrolmodule/edit", body={
            "appliancesId": shower_id,
            "outletsId": outlet_id,
            "flow": flow,
            "temperature": temperature,
        })
        return data.get("details") or {}

    async def register_push(self, installation_id: str, fcm_token: str) -> None:
        """Register for push notifications. Raises AqualisaApiError on failure."""
        await self.ensure_token()
        url = self.base_url.removesuffix("/v1") + "/notificationsmodule/apppushsubscriptions/register"
        await self._request("POST", url=url, body={
            "installationId": installation_id,
            "pnsHandle": fcm_token,
            "platform": 4,
        })
        _LOGGER.debug("Push notification registration successful")

    async def get_all_showers(self) -> list[dict]:
        """Get all showers across all homes with full details."""
        homes = await self.list_homes()
        showers = []
        for home in homes:
            home_id = home["homesId"]
            home_name = home.get("name", "Home")
            appliances = await self.list_showers(home_id)
            for appliance in appliances:
                details = await self.view_shower(appliance["applianceId"])
                details["_home_id"] = home_id
                details["_home_name"] = home_name
                showers.append(details)
        return showers
