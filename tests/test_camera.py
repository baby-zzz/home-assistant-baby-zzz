"""The camera entity: stills, WebRTC viewers and HLS."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.baby_zzz import async_remove_config_entry_device, get_go2rtc
from custom_components.baby_zzz.const import IMAGE_CACHE_SECONDS
from homeassistant.components import camera as camera_component
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from tests.fake_go2rtc import CANDIDATE, FakeGo2Rtc
from tests.fake_server import JPEG, PHONE_CAMERA
from tests.scripted_camera import ScriptedCamera, until

ENTITY = "camera.nursery"


async def test_still_image_does_not_wake_the_camera(
    hass: HomeAssistant, entry, camera: ScriptedCamera
):
    image = await camera_component.async_get_image(hass, ENTITY)
    assert image.content == JPEG
    source = await camera_component.async_get_stream_source(hass, ENTITY)
    assert source.startswith("rtsp://127.0.0.1:8554/baby_zzz_")
    assert camera.offers == 0

    entry.runtime_data.data.cameras[PHONE_CAMERA]["preview"] = None
    with pytest.raises(HomeAssistantError):
        await camera_component.async_get_image(hass, ENTITY)


async def test_still_image_that_breaks_off_is_not_shown(
    hass: HomeAssistant, entry, server
):
    server.preview_cut = True
    with pytest.raises(HomeAssistantError):
        await camera_component.async_get_image(hass, ENTITY)


async def test_still_image_is_downloaded_only_when_it_changes(
    hass: HomeAssistant, entry, server
):
    async def show() -> bytes:
        return (await camera_component.async_get_image(hass, ENTITY)).content

    before = server.preview_requests
    with patch("custom_components.baby_zzz.camera.monotonic") as clock:
        clock.return_value = 1000.0
        assert await asyncio.gather(show(), show(), show()) == [JPEG] * 3
        clock.return_value += 24 * 3600
        # Each list signs the link anew; that is not a new picture.
        server.cameras[0]["preview"] += "&signed=again"
        await entry.runtime_data.async_refresh()
        assert await show() == JPEG
        assert server.preview_requests == before + 1

        server.cameras[0]["previewAt"] = "2026-12-24T01:00:00.000Z"
        await entry.runtime_data.async_refresh()
        assert [await show(), await show()] == [JPEG] * 2
        assert server.preview_requests == before + 2


async def test_still_image_from_an_older_service_is_downloaded_once_a_minute(
    hass: HomeAssistant, entry, server
):
    del server.cameras[0]["previewAt"]
    await entry.runtime_data.async_refresh()

    async def show() -> bytes:
        return (await camera_component.async_get_image(hass, ENTITY)).content

    before = server.preview_requests
    with patch("custom_components.baby_zzz.camera.monotonic") as clock:
        clock.return_value = 1000.0
        assert await asyncio.gather(show(), show(), show()) == [JPEG] * 3
        clock.return_value += IMAGE_CACHE_SECONDS - 1
        assert await show() == JPEG
        assert server.preview_requests == before + 1

        clock.return_value += 2
        assert await show() == JPEG
        assert server.preview_requests == before + 2

    # A removed picture is not shown from memory.
    server.cameras[0]["preview"] = None
    await entry.runtime_data.async_refresh()
    with pytest.raises(HomeAssistantError):
        await show()


async def test_failed_download_is_tried_again(hass: HomeAssistant, entry, server):
    server.preview_cut = True
    with pytest.raises(HomeAssistantError):
        await camera_component.async_get_image(hass, ENTITY)
    server.preview_cut = False
    assert (await camera_component.async_get_image(hass, ENTITY)).content == JPEG


async def test_webrtc_viewer(
    hass: HomeAssistant,
    entry,
    hass_ws_client,
    camera: ScriptedCamera,
    go2rtc: FakeGo2Rtc,
):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "camera/capabilities", "entity_id": ENTITY})
    reply = await client.receive_json()
    # HLS is what Google displays play, WebRTC is for dashboards and Echo Show.
    assert sorted(reply["result"]["frontend_stream_types"]) == ["hls", "web_rtc"]

    await client.send_json_auto_id(
        {"type": "camera/webrtc/offer", "entity_id": ENTITY, "offer": "v=0 browser"}
    )
    subscription = (await client.receive_json())["id"]
    session_id = (await client.receive_json())["event"]["session_id"]
    # A candidate that arrives while the camera is still starting is kept.
    await client.send_json_auto_id(
        {
            "type": "camera/webrtc/candidate",
            "entity_id": ENTITY,
            "session_id": session_id,
            "candidate": {"candidate": "candidate:browser", "sdpMid": "0"},
        }
    )
    events = []
    while len(events) < 2:
        message = await client.receive_json(timeout=10)
        if message["id"] == subscription:
            events.append(message["event"])
    assert events[0] == {"type": "answer", "answer": "v=0\r\nanswer"}
    assert events[1]["candidate"]["candidate"] == CANDIDATE

    stream = entry.runtime_data.streams[PHONE_CAMERA]
    assert (stream.name, "candidate:browser") in go2rtc.candidates
    assert (stream.name, {"type": "offer", "sdp": "v=0 browser"}) == (
        go2rtc.offers[-1][0],
        {k: go2rtc.offers[-1][1][k] for k in ("type", "sdp")},
    )

    entity = hass.data[camera_component.DATA_COMPONENT].get_entity(ENTITY)
    await entity.async_on_webrtc_candidate("unknown", None)
    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription}
    )
    await until(lambda: not entity._viewers)


async def test_webrtc_viewer_when_camera_is_off(
    hass: HomeAssistant, entry, hass_ws_client
):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "camera/webrtc/offer", "entity_id": ENTITY, "offer": "v=0"}
    )
    await client.receive_json()
    await client.receive_json()
    error = (await client.receive_json(timeout=10))["event"]
    assert error["type"] == "error" and error["code"] == "camera_offline"


async def test_hls_starts_the_camera(
    hass: HomeAssistant, entry, camera: ScriptedCamera
):
    entity = hass.data[camera_component.DATA_COMPONENT].get_entity(ENTITY)
    with patch.object(
        camera_component.Camera, "async_create_stream", new=AsyncMock()
    ) as create:
        await entity.async_create_stream()
    assert camera.offers == 1
    create.assert_awaited_once()


async def test_hls_when_camera_is_off(hass: HomeAssistant, entry):
    entity = hass.data[camera_component.DATA_COMPONENT].get_entity(ENTITY)
    with pytest.raises(HomeAssistantError) as error:
        await entity.async_create_stream()
    assert error.value.translation_key == "camera_offline"


async def test_device_removal_and_go2rtc_addresses(hass: HomeAssistant, entry):
    device = dr.async_get(hass).async_get_device_by_identifier(
        ("baby_zzz", PHONE_CAMERA), entry.entry_id
    )
    assert not await async_remove_config_entry_device(hass, entry, device)
    del entry.runtime_data.data.cameras[PHONE_CAMERA]
    assert await async_remove_config_entry_device(hass, entry, device)

    hass.data["go2rtc"].url = "http://localhost:11984/"
    assert get_go2rtc(hass).rtsp_url == "rtsp://127.0.0.1:18554"
    hass.data["baby_zzz"]["go2rtc_rtsp_url"] = "rtsp://video.local:9/"
    assert get_go2rtc(hass).rtsp_url == "rtsp://video.local:9"
    del hass.data["go2rtc"]
    assert get_go2rtc(hass) is None
