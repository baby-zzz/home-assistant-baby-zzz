"""Setup, tokens, entities, the account socket and diagnostics."""

from __future__ import annotations

import json
from unittest.mock import patch

from custom_components.baby_zzz.const import DOMAIN
from custom_components.baby_zzz.diagnostics import async_get_config_entry_diagnostics
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from tests.conftest import make_entry
from tests.fake_server import ACCOUNT, IP_CAMERA, PHONE_CAMERA, FakeServer, make_token
from tests.scripted_camera import until


def state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


async def setup(hass: HomeAssistant, entry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_devices_and_entities(hass: HomeAssistant, entry, server: FakeServer):
    assert state(hass, "camera.nursery") == "idle"
    assert state(hass, "camera.crib") == "idle"
    assert state(hass, "binary_sensor.crib_connectivity") == "on"
    assert state(hass, "switch.nursery_alerts_snoozed") == "off"
    assert state(hass, "sensor.nursery_last_picture") == "2026-12-23T02:15:00+00:00"
    # Nothing is known about a phone camera without making it stream.
    assert hass.states.get("binary_sensor.nursery_connectivity") is None
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert {(d.name, d.model) for d in devices} == {
        ("Nursery", "Phone camera"),
        ("Crib", "IP camera"),
    }
    assert (
        len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)) == 6
    )
    # Setting up never asks a camera to stream.
    assert not any(name == "register" for name, _, _ in server.events)


async def test_time_of_the_last_picture(hass: HomeAssistant, entry, server: FakeServer):
    server.cameras[0]["previewAt"] = "2026-12-24T01:00:00.000Z"
    server.ip_cameras[0].update(preview=None, previewAt=None)
    await entry.runtime_data.async_refresh()
    assert state(hass, "sensor.nursery_last_picture") == "2026-12-24T01:00:00+00:00"
    assert state(hass, "sensor.crib_last_picture") == "unknown"


async def test_no_picture_time_from_an_older_service(
    hass: HomeAssistant, server: FakeServer, with_go2rtc
):
    for camera in (*server.cameras, *server.ip_cameras):
        del camera["previewAt"]
    entry = make_entry(server)
    await setup(hass, entry)
    assert not hass.states.async_entity_ids("sensor")
    await hass.config_entries.async_unload(entry.entry_id)


async def test_presence_and_new_camera(hass: HomeAssistant, entry, server: FakeServer):
    coordinator = entry.runtime_data
    await until(lambda: coordinator.account_signaling.connected)
    assert ("account-member-joined", {"account": ACCOUNT}) in [
        (name, data) for name, _, data in server.events
    ]

    server.ip_cameras[0]["relayOnline"] = False
    await server.sio.emit(
        "camera:presence",
        {"account": ACCOUNT, "camera": IP_CAMERA, "online": False},
        room=ACCOUNT,
    )
    await until(lambda: state(hass, "binary_sensor.crib_connectivity") == "off")
    assert state(hass, "camera.crib") == "unavailable"
    assert state(hass, "camera.nursery") == "idle"

    server.cameras.append({"id": "new", "name": "Play room", "account": ACCOUNT})
    await server.sio.emit("account:refresh-cameras", {}, room=ACCOUNT)
    await until(lambda: hass.states.get("camera.play_room") is not None, seconds=20)

    # A deleted camera's entity becomes unavailable and its device removable.
    del server.cameras[0]
    await coordinator.async_refresh()
    assert state(hass, "camera.nursery") == "unavailable"


async def test_presence_during_a_refresh_is_kept(
    hass: HomeAssistant, entry, server: FakeServer
):
    """The list being fetched is older than an event that arrives meanwhile."""
    coordinator = entry.runtime_data
    await until(lambda: coordinator.account_signaling.connected)
    get_noise_alerts = coordinator.api.get_noise_alerts

    async def relay_stops_meanwhile():
        coordinator._on_presence({"camera": IP_CAMERA, "online": False})
        return await get_noise_alerts()

    with patch.object(coordinator.api, "get_noise_alerts", relay_stops_meanwhile):
        await coordinator.async_refresh()
    assert state(hass, "binary_sensor.crib_connectivity") == "off"

    # The next list is newer than the event.
    await coordinator.async_refresh()
    assert state(hass, "binary_sensor.crib_connectivity") == "on"


async def test_snooze(hass: HomeAssistant, entry, server: FakeServer):
    for service, expected in (("turn_on", "on"), ("turn_off", "off")):
        await hass.services.async_call(
            "switch",
            service,
            {"entity_id": "switch.nursery_alerts_snoozed"},
            blocking=True,
        )
        assert state(hass, "switch.nursery_alerts_snoozed") == expected
    calls = [r for r in server.requests if "alert-snooze" in r[1]]
    assert calls == [
        ("PUT", f"/user/cameras/{PHONE_CAMERA}/alert-snooze", {"minutes": 30}),
        ("DELETE", f"/user/cameras/{PHONE_CAMERA}/alert-snooze", None),
    ]


async def test_expired_token_is_refreshed(
    hass: HomeAssistant, server: FakeServer, with_go2rtc
):
    entry = make_entry(server, expires_in=-10)
    server.token = make_token(name="new token")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["token"]["access_token"] == server.token
    await hass.config_entries.async_unload(entry.entry_id)


async def test_ended_sign_in_asks_to_sign_in_again(
    hass: HomeAssistant, server: FakeServer, with_go2rtc
):
    entry = make_entry(server, expires_in=-10)
    server.refresh_token = "revoked"
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_refused_token_asks_to_sign_in_again(
    hass: HomeAssistant, server: FakeServer, with_go2rtc
):
    server.status = 401
    entry = make_entry(server)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.config_entries.flow.async_progress()


async def test_service_down_is_retried(
    hass: HomeAssistant, server: FakeServer, with_go2rtc
):
    server.status = 503
    entry = make_entry(server)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnostics_have_no_secrets(
    hass: HomeAssistant, entry, server: FakeServer
):
    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result)
    for secret in (
        server.token,
        server.refresh_token,
        entry.data["device_id"],
        "Nursery",
        PHONE_CAMERA,
        ACCOUNT,
        "Home computer",
        "Test Parent",
        "preview/",
    ):
        assert secret not in text
    assert result["go2rtc_available"] is True
    assert result["cameras"][1] == {
        "kind": "ip",
        "relayOnline": True,
        "has_preview": True,
        "streaming": False,
    }


async def test_remove_revokes_the_sign_in(
    hass: HomeAssistant, entry, server: FakeServer
):
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (
        "POST",
        "/protocol/openid-connect/revoke",
        {
            "client_id": "baby-zzz-homeassistant",
            "token": "refresh-1",
            "token_type_hint": "refresh_token",
        },
    ) in server.requests
    assert not hass.config_entries.async_entries(DOMAIN)
