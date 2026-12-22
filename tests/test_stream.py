"""The on-demand camera session: go2rtc as producer, closed when unwatched."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import logging

from aiohttp import ClientSession
import pytest

from custom_components.baby_zzz import stream as bridge
from custom_components.baby_zzz.api import BabyZzzApi
from tests.fake_go2rtc import FakeGo2Rtc
from tests.fake_server import FakeServer
from tests.scripted_camera import ScriptedCamera, until


@pytest.fixture
async def session(
    server: FakeServer, go2rtc: FakeGo2Rtc, http: ClientSession
) -> AsyncGenerator[bridge.CameraStream]:
    async def get_token() -> str:
        return server.token

    target = bridge.Go2Rtc(http, go2rtc.url, "rtsp://127.0.0.1:18554")
    stream = bridge.CameraStream(
        BabyZzzApi(http, server.url, get_token),
        lambda: target,
        lambda: server.cameras[0],
        "device-1",
    )
    yield stream
    await stream.close()


async def test_offer_goes_to_go2rtc_and_answer_back(
    session, server, go2rtc: FakeGo2Rtc, camera: ScriptedCamera, caplog
):
    caplog.set_level(logging.DEBUG)
    server.turn = {
        "urls": ["turn:turn.example.org"],
        "username": "u",
        "credential": "c",
    }
    assert not session.active and camera.offers == 0

    await session.ensure()

    assert session.active and camera.offers == 1
    name, offer = go2rtc.offers[0]
    assert name == session.name
    assert "VP8" not in offer["sdp"] and "H264" in offer["sdp"]
    assert offer["ice_servers"][-1] == {
        "urls": ["turn:turn.example.org"],
        "username": "u",
        "credential": "c",
    }
    await until(lambda: camera.answers and camera.candidates and go2rtc.candidates)
    assert camera.answers[0]["sdp"] == "v=0\r\nanswer"
    assert camera.candidates[0]["candidate"]["sdpMid"] == "0"
    assert go2rtc.streams[session.hls_name] == [
        f"rtsp://127.0.0.1:18554/{session.name}",
        f"ffmpeg:{session.hls_name}#audio=aac",
    ]
    assert session.rtsp_url == (
        f"rtsp://127.0.0.1:18554/{session.hls_name}?video&audio=aac"
    )
    # A second viewer reuses the session.
    await session.ensure()
    assert camera.offers == 1
    # Neither SDP, tokens nor relay credentials are logged.
    text = "".join(
        r.getMessage() for r in caplog.records if r.name.startswith("custom_components")
    )
    assert "v=0" not in text and server.token not in text


async def test_no_turn_url_without_credentials(session, go2rtc, camera):
    await session.ensure()
    servers = go2rtc.offers[0][1]["ice_servers"]
    assert len(servers) == 1 and servers[0]["urls"][0].startswith("stun:")


async def test_closes_when_nobody_watches(session, go2rtc, camera: ScriptedCamera):
    await session.ensure()
    go2rtc.viewers[session.name] = 1
    await until(lambda: session.active)
    with pytest.raises(TimeoutError):
        await until(lambda: not session.active, seconds=1.0)

    go2rtc.viewers.clear()
    await until(lambda: not session.active)
    await until(lambda: camera.left == 1)


async def test_reopens_while_watched(session, go2rtc, camera: ScriptedCamera):
    await session.ensure()
    go2rtc.viewers[session.hls_name] = 1
    await go2rtc.drop_producers()
    await until(lambda: camera.offers == 2)
    await until(session._is_live)


async def test_camera_stopped_then_back(session, go2rtc, camera: ScriptedCamera):
    await session.ensure()
    go2rtc.viewers[session.name] = 1
    # Another socket leaving changes nothing; the camera's own stops its peer.
    session._signaling._on_camera_left("another-socket")
    session._signaling._on_camera_left(session._peer.socket)
    await until(lambda: session._peer is None)
    await camera.offer()
    await until(session._is_live)


async def test_camera_offline(session, server):
    with pytest.raises(bridge.StreamError) as error:
        await session.ensure()
    assert error.value.key == "camera_offline"
    assert not session.active


@pytest.mark.parametrize("broken", ["media", "error"])
async def test_no_media(session, go2rtc: FakeGo2Rtc, camera, broken):
    go2rtc.media = broken != "media"
    go2rtc.error = "bad offer" if broken == "error" else None
    with pytest.raises(bridge.StreamError) as error:
        await session.ensure()
    assert error.value.key == "no_media"


async def test_refused_signaling(session, server):
    async def refuse(sid, data):
        await server.sio.emit("error", {"code": "forbidden"}, to=sid)
        await server.sio.disconnect(sid)

    server.sio.on("register", refuse)
    with pytest.raises(bridge.StreamError) as error:
        await session.ensure()
    assert error.value.key == "access_denied"


async def test_without_go2rtc(server, http):
    async def get_token() -> str:
        return server.token

    stream = bridge.CameraStream(
        BabyZzzApi(http, server.url, get_token), lambda: None, dict, "device-1"
    )
    assert stream.rtsp_url is None
    with pytest.raises(bridge.StreamError) as error:
        await stream.ensure()
    assert error.value.key == "go2rtc_missing"
    await stream.close()


async def test_go2rtc_down(session, go2rtc: FakeGo2Rtc):
    await go2rtc.stop()
    with pytest.raises(bridge.StreamError) as error:
        await session.ensure()
    assert error.value.key == "go2rtc_failed"
