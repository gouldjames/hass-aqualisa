"""Tests for the Aqualisa API client."""

import json
import time
from unittest.mock import patch

import aiohttp
import pytest

from custom_components.aqualisa import api as api_module
from custom_components.aqualisa.api import (
    REQUEST_TIMEOUT,
    AqualisaApi,
    AqualisaApiError,
    AqualisaAuthError,
    AqualisaConnectionError,
)

OK = {"status": "1", "details": {}}


class FakeResponse:
    def __init__(self, status: int, body):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def json(self, content_type=None):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


class FakeSession:
    """Answers requests from a list of replies, in order.

    A reply is a (status, body) pair, or an exception to raise.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[tuple[str, str, dict]] = []

    def request(self, method, url, **options):
        self.requests.append((method, url, options))
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return FakeResponse(*reply)


@pytest.fixture
def sleeps():
    """Record the retry delays instead of waiting."""
    delays: list[float] = []

    async def fake_sleep(delay):
        delays.append(delay)

    with patch.object(api_module.asyncio, "sleep", fake_sleep):
        yield delays


def signed_in(session: FakeSession) -> AqualisaApi:
    api = AqualisaApi(session)
    api.restore_tokens({
        "access_token": "access",
        "refresh_token": "refresh",
        "access_token_expires_at": time.time() + 3600,
        "refresh_token_expires_at": time.time() + 86400,
    })
    return api


async def test_reads_are_retried_twice(sleeps) -> None:
    error = aiohttp.ClientConnectionError("down")
    session = FakeSession([error, error, (200, {"status": "1", "details": {"homes": []}})])
    assert await signed_in(session).list_homes() == []
    assert len(session.requests) == 3
    assert sleeps == [2, 4]


async def test_reads_give_up_without_a_last_sleep(sleeps) -> None:
    error = aiohttp.ClientConnectionError("down")
    session = FakeSession([error, error, error])
    with pytest.raises(AqualisaConnectionError):
        await signed_in(session).list_homes()
    assert sleeps == [2, 4]


@pytest.mark.parametrize("call", [
    lambda api: api.start_shower(101, 501, 2, 39.0, 600),
    lambda api: api.stop_shower(101),
    lambda api: api.update_shower(101, 501, 2, 40.0),
])
async def test_commands_are_never_retried(sleeps, call) -> None:
    session = FakeSession([TimeoutError()])
    with pytest.raises(AqualisaConnectionError):
        await call(signed_in(session))
    assert len(session.requests) == 1
    assert sleeps == []


async def test_every_request_has_a_timeout() -> None:
    session = FakeSession([(200, OK)])
    await signed_in(session).start_shower(101, 501, 2, 39.0, 600)
    assert session.requests[0][2]["timeout"] is REQUEST_TIMEOUT


async def test_an_html_error_page_is_a_connection_error() -> None:
    session = FakeSession([(502, "<html>Bad gateway</html>")])
    with pytest.raises(AqualisaConnectionError):
        await signed_in(session).stop_shower(101)


async def test_a_401_refreshes_the_token_once_and_retries() -> None:
    refreshed = {"status": "1", "details": {"accessToken": "new-access", "expiresIn": 3600}}
    session = FakeSession([(401, {}), (200, refreshed), (200, OK)])
    api = signed_in(session)
    await api.view_shower(101)
    assert [url.rsplit("/", 1)[-1] for _, url, _ in session.requests] == [
        "view?Id=101", "refresh", "view?Id=101",
    ]
    assert session.requests[2][2]["headers"]["Authorization"] == "Bearer new-access"


async def test_a_rejected_password_is_not_tried_again() -> None:
    rejected = {"status": "0", "errors": [{"messageCode": "username_or_password_incorrect"}]}
    session = FakeSession([(200, {"status": "0", "errors": []}), (200, rejected)])
    api = AqualisaApi(session)
    api.restore_tokens({"access_token": "old", "refresh_token": "old"})
    api.set_relogin_credentials("user@example.com", "old-password")

    with pytest.raises(AqualisaAuthError):
        await api.list_homes()
    assert len(session.requests) == 2  # refresh, then one login

    with pytest.raises(AqualisaAuthError):
        await api.list_homes()
    assert len(session.requests) == 2  # no further login


async def test_signing_in_again_with_mfa_is_an_auth_error() -> None:
    mfa = {"status": "1", "details": {"mfaDetails": {"bEnabled": True, "mfaToken": "mfa"}}}
    session = FakeSession([(200, mfa)])
    api = AqualisaApi(session)
    api.set_relogin_credentials("user@example.com", "password")
    with pytest.raises(AqualisaAuthError):
        await api.ensure_token()


async def test_no_stored_password_is_an_auth_error() -> None:
    session = FakeSession([])
    with pytest.raises(AqualisaAuthError):
        await AqualisaApi(session).ensure_token()
    assert session.requests == []


async def test_a_refused_push_registration_raises() -> None:
    refused = {"status": "0", "errors": [{"messageCode": "invalid_handle"}]}
    session = FakeSession([(200, refused)])
    with pytest.raises(AqualisaApiError):
        await signed_in(session).register_push("installation", "token")
    assert session.requests[0][1] == (
        "https://appuser.aqualisa.co.uk/api/notificationsmodule/apppushsubscriptions/register"
    )
