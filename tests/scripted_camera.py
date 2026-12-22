"""A camera on signaling without media: it sends a fixed offer to each parent."""

from __future__ import annotations

import asyncio
from typing import Any

import socketio

OFFER = "\r\n".join(
    [
        "v=0",
        "o=- 1 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
        "a=group:BUNDLE 0 1 2",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
        "a=mid:0",
        "a=rtpmap:111 opus/48000/2",
        "m=video 9 UDP/TLS/RTP/SAVPF 96 97 102 103",
        "a=mid:1",
        "a=rtpmap:96 VP8/90000",
        "a=rtcp-fb:96 nack",
        "a=rtpmap:97 rtx/90000",
        "a=fmtp:97 apt=96",
        "a=rtpmap:102 H264/90000",
        "a=rtcp-fb:102 nack",
        "a=fmtp:102 profile-level-id=42e01f",
        "a=rtpmap:103 rtx/90000",
        "a=fmtp:103 apt=102",
        "m=application 9 UDP/DTLS/SCTP webrtc-datachannel",
        "a=mid:2",
        "",
    ]
)
CANDIDATE = {
    "candidate": "candidate:2 1 udp 1 127.0.0.1 10 typ host",
    "sdpMLineIndex": 0,
    "sdpMid": "0",
}


class ScriptedCamera:
    """The camera side of the protocol."""

    def __init__(self, url: str, token: str, camera: str) -> None:
        """Initialize."""
        self.url = url
        self.token = token
        self.camera = camera
        self.offers = 0
        self.answers: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.left = 0
        self.parent: str | None = None
        self.sio = socketio.AsyncClient(reconnection=False)

    async def start(self) -> None:
        """Join as the camera."""
        self.sio.on("joined", self._joined)
        self.sio.on("answer", self._answer)
        self.sio.on("candidate", self._candidate)
        self.sio.on("left", self._left)
        await self.sio.connect(
            self.url, auth={"token": self.token}, transports=["websocket"]
        )
        await self.sio.call("register", {"mode": "baby", "camera": {"id": self.camera}})

    async def stop(self) -> None:
        """Leave."""
        await self.sio.disconnect()

    async def offer(self) -> None:
        """Send the offer and, after it, a trickled candidate."""
        self.offers += 1
        for event, data in (
            ("offer", {"type": "offer", "sdp": OFFER}),
            ("candidate", {"type": "candidate", "candidate": CANDIDATE}),
        ):
            await self.sio.emit(
                event, {"to": self.parent, "camera": {"id": self.camera}, "data": data}
            )

    async def _joined(self, message: dict[str, Any]) -> None:
        if message["mode"] == "parent":
            self.parent = message["socket"]
            await self.offer()

    async def _answer(self, message: dict[str, Any]) -> None:
        self.answers.append(message["data"])

    async def _candidate(self, message: dict[str, Any]) -> None:
        self.candidates.append(message["data"])

    async def _left(self, message: dict[str, Any]) -> None:
        self.left += 1


async def until(condition, seconds: float = 5.0) -> None:
    """Wait for something another task does."""
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)
