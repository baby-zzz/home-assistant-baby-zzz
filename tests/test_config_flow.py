"""Signing in: OAuth with PKCE, reauth and the ways it can fail."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientSession
import pytest

from custom_components.baby_zzz.const import CONF_DEVICE_ID, DOMAIN
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from tests.conftest import make_entry
from tests.fake_server import USER, FakeServer, make_token


async def sign_in(
    hass: HomeAssistant,
    hass_client_no_auth,
    server: FakeServer,
    result: dict,
) -> dict:
    """Do what the browser does, then finish the flow."""
    if result["type"] is FlowResultType.FORM:
        # Without a web request (as here) Home Assistant asks which one.
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"implementation": DOMAIN}
        )
    assert result["type"] is FlowResultType.EXTERNAL_STEP, result
    query = parse_qs(urlsplit(result["url"]).query)
    assert query["client_id"] == ["baby-zzz-homeassistant"]
    assert query["scope"] == ["openid offline_access"]
    assert query["prompt"] == ["login"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["https://my.home-assistant.io/redirect/oauth"]
    assert "client_secret" not in query
    async with (
        ClientSession() as session,
        session.get(result["url"], allow_redirects=False) as response,
    ):
        back = parse_qs(urlsplit(response.headers["Location"]).query)
    client = await hass_client_no_auth()
    response = await client.get(
        "/auth/external/callback",
        params={"code": back["code"][0], "state": back["state"][0]},
    )
    assert response.status == 200
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def start(hass: HomeAssistant) -> dict:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_sign_in(
    hass: HomeAssistant, configured, hass_client_no_auth, server: FakeServer
):
    result = await sign_in(hass, hass_client_no_auth, server, await start(hass))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == USER
    assert entry.title == "Test Parent"
    assert len(entry.data[CONF_DEVICE_ID]) == 36
    token_request = next(r for r in server.requests if r[1].endswith("/token"))[2]
    assert "client_secret" not in token_request
    assert token_request["code_verifier"]

    again = await sign_in(hass, hass_client_no_auth, server, await start(hass))
    assert again["reason"] == "already_configured"
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("token", "status", "reason"),
    [
        (make_token(account=None), 200, "missing_claims"),
        ("not-a-jwt", 200, "oauth_error"),
        (make_token(), 401, "not_allowed"),
        (make_token(), 500, "cannot_connect"),
    ],
)
async def test_refused(
    hass: HomeAssistant,
    configured,
    hass_client_no_auth,
    server: FakeServer,
    token,
    status,
    reason,
):
    server.token, server.status = token, status
    result = await sign_in(hass, hass_client_no_auth, server, await start(hass))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("user", "reason"),
    [(USER, "reauth_successful"), ("someone-else", "wrong_account")],
)
async def test_reauth(
    hass: HomeAssistant,
    configured,
    hass_client_no_auth,
    server: FakeServer,
    user,
    reason,
):
    entry = make_entry(server)
    entry.add_to_hass(hass)
    server.refresh_token = "refresh-2"
    server.token = make_token(userid=user)

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await sign_in(hass, hass_client_no_auth, server, result)
    await hass.async_block_till_done()

    assert result["reason"] == reason
    expected = "refresh-2" if reason == "reauth_successful" else "refresh-1"
    assert entry.data["token"]["refresh_token"] == expected
    await hass.config_entries.async_unload(entry.entry_id)
