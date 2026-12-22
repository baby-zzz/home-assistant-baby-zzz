"""The signaling client against the protocol's events and payloads."""

from __future__ import annotations

import asyncio

from aiohttp import ClientSession
import pytest

from custom_components.baby_zzz.signaling import SignalingError, ViewerSignaling
from tests.fake_server import ACCOUNT, PHONE_CAMERA, FakeServer, make_token
from tests.scripted_camera import OFFER, ScriptedCamera, until


def viewer(http: ClientSession, server: FakeServer, offers: list, candidates: list):
    async def get_token() -> str:
        return server.token

    return ViewerSignaling(
        http,
        server.url,
        get_token,
        {"id": PHONE_CAMERA, "account": ACCOUNT},
        "device-1",
        on_offer=lambda sock, sdp: offers.append((sock, sdp)),
        on_candidate=lambda sock, c: candidates.append((sock, c)),
        on_camera_left=lambda sock: offers.append(("left", sock)),
    )


async def test_negotiation_payloads(
    server: FakeServer, http: ClientSession, camera: ScriptedCamera
):
    offers, candidates = [], []
    client = viewer(http, server, offers, candidates)
    await client.start()
    await until(lambda: offers and candidates)
    socket, sdp = offers[0]
    assert sdp == OFFER
    assert candidates[0][1]["sdpMid"] == "0"

    register = next(
        data for name, _, data in server.events
        if name == "register" and data["mode"] == "parent"
    )  # fmt: skip
    assert register == {
        "mode": "parent",
        "account": ACCOUNT,
        "device": "Home Assistant",
        "deviceId": "device-1",
        "camera": {"id": PHONE_CAMERA},
    }

    await client.send_answer(socket, "v=0 answer")
    await client.send_candidate(socket, "candidate:x", "0")
    await until(lambda: camera.answers and camera.candidates)
    assert camera.answers == [{"type": "answer", "sdp": "v=0 answer"}]
    assert camera.candidates == [
        {
            "type": "candidate",
            "candidate": {
                "candidate": "candidate:x",
                "sdpMLineIndex": 0,
                "sdpMid": "0",
            },
        }
    ]
    sent = next(data for name, _, data in server.events if name == "answer")
    assert sent["to"] == socket and sent["account"] == ACCOUNT
    # A client that is not a browser sends no Origin, which the server allows.
    assert {c["origin"] for c in server.connections} == {None}

    await camera.sio.disconnect()
    await asyncio.sleep(0.1)
    # `lost` only says the camera's signaling dropped: the media may go on.
    assert ("left", socket) not in offers
    await client.close()
    await client.send_answer(socket, "ignored after close")


async def test_cell_hint_from_the_token(server: FakeServer, http: ClientSession):
    server.token = make_token(home_cell="europe west")
    client = viewer(http, server, [], [])
    await client.connect()
    assert "cell=europe west" in server.connections[-1]["query"]
    await client.close()


async def test_refused_token(server: FakeServer, http: ClientSession):
    client = viewer(http, server, [], [])

    async def get_token() -> str:
        return make_token(name="someone else")

    client._get_token = get_token
    with pytest.raises(SignalingError) as error:
        await client.connect()
    assert error.value.code == "invalid-token"


async def test_server_error_is_recorded(server: FakeServer, http: ClientSession):
    client = viewer(http, server, [], [])
    await client.start()
    sid = client.sio.get_sid()
    await server.sio.emit("error", {"code": "access-revoked"}, to=sid)
    await server.sio.disconnect(sid)
    await asyncio.wait_for(client.closed.wait(), 5)
    assert client.error_code == "access-revoked"
    await client.close()
