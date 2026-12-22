"""Fixtures: the fake services, and Home Assistant pointed at them."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import time
from types import SimpleNamespace

from aiohttp import ClientSession
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.baby_zzz import stream
from custom_components.baby_zzz.const import CLIENT_ID, CONF_DEVICE_ID, DOMAIN
from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from tests.fake_go2rtc import FakeGo2Rtc
from tests.fake_server import PHONE_CAMERA, USER, FakeServer
from tests.scripted_camera import ScriptedCamera

DEVICE_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"


@pytest.fixture(autouse=True)
def integration(enable_custom_integrations, socket_enabled):
    """Load the custom integration and allow loopback sockets."""


@pytest.fixture(autouse=True)
def fast_stream(monkeypatch):
    """Keep the timeouts of the stream short."""
    monkeypatch.setattr(stream, "OFFER_TIMEOUT", 1.0)
    monkeypatch.setattr(stream, "MEDIA_TIMEOUT", 0.5)
    monkeypatch.setattr(stream, "IDLE_TIMEOUT", 0.5)
    monkeypatch.setattr(stream, "POLL_INTERVAL", 0.05)


@pytest.fixture
async def server() -> AsyncGenerator[FakeServer]:
    """The fake API and signaling server."""
    fake = FakeServer()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def go2rtc() -> AsyncGenerator[FakeGo2Rtc]:
    """The fake go2rtc."""
    fake = FakeGo2Rtc()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def http() -> AsyncGenerator[ClientSession]:
    """A plain client session."""
    async with ClientSession() as session:
        yield session


@pytest.fixture
async def camera(server: FakeServer) -> AsyncGenerator[ScriptedCamera]:
    """The phone camera, streaming."""
    scripted = ScriptedCamera(server.url, server.token, PHONE_CAMERA)
    await scripted.start()
    yield scripted
    await scripted.stop()


@pytest.fixture
async def configured(hass: HomeAssistant, server: FakeServer) -> None:
    """The integration pointed at the fake server, before any entry."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"api_url": server.url, "issuer": server.url}}
    )
    hass.config.components.add("my")


def token_data(server: FakeServer, expires_in: float = 3600) -> dict:
    """The stored token."""
    return {
        "access_token": server.token,
        "refresh_token": server.refresh_token,
        "token_type": "Bearer",
        "expires_in": 3600,
        "expires_at": time.time() + expires_in,
    }


def make_entry(server: FakeServer, **token) -> MockConfigEntry:
    """A signed-in entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=USER,
        title="Test Parent",
        data={
            "auth_implementation": DOMAIN,
            "token": token_data(server, **token),
            CONF_DEVICE_ID: DEVICE_ID,
        },
    )


@pytest.fixture
async def with_go2rtc(
    hass: HomeAssistant, configured, go2rtc: FakeGo2Rtc, http: ClientSession
) -> None:
    """Give Home Assistant the fake go2rtc, and the stored credential."""
    hass.data["go2rtc"] = SimpleNamespace(url=go2rtc.url, session=http)
    await async_import_client_credential(hass, DOMAIN, ClientCredential(CLIENT_ID, ""))


@pytest.fixture
async def entry(
    hass: HomeAssistant, server: FakeServer, with_go2rtc
) -> AsyncGenerator[MockConfigEntry]:
    """A set up entry, unloaded after the test."""
    config_entry = make_entry(server)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    yield config_entry
    if hass.config_entries.async_get_entry(config_entry.entry_id):
        await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
