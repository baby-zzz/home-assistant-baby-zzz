"""A camera that is the WebRTC initiator, like a Baby Zzz's camera phone.

The peer runs in Google Chrome (libwebrtc), fed by a drawn test picture and a tone:
no real camera or microphone. It creates a data channel, sends the offer and
trickles its candidates through signaling.
"""

from __future__ import annotations

import asyncio
from typing import Any

from playwright.async_api import async_playwright
import socketio

PAGE = """
<canvas id="c" width="640" height="360"></canvas>
<script>
const canvas = document.getElementById('c'), ctx = canvas.getContext('2d');
let frame = 0;
setInterval(() => {
  ctx.fillStyle = `hsl(${frame * 7 % 360} 70% 40%)`;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = 'white'; ctx.font = '80px sans-serif';
  ctx.fillText(String(frame++), 40, 200);
}, 1000 / 15);
const audio = new AudioContext(), tone = audio.createOscillator(), sink = audio.createMediaStreamDestination();
tone.connect(sink); tone.start();
const stream = new MediaStream([...canvas.captureStream(15).getTracks(), ...sink.stream.getTracks()]);
let pc = null, queued = [];
window.start = async (iceServers) => {
  pc?.close(); queued = [];
  const current = pc = new RTCPeerConnection({ iceServers });
  stream.getTracks().forEach(track => current.addTrack(track, stream));
  const channel = current.createDataChannel('camera');
  channel.onopen = () => window.note('datachannel-open');
  current.onicecandidate = ({ candidate }) => candidate && window.candidate(candidate.toJSON());
  current.onconnectionstatechange = () => window.note('state-' + current.connectionState);
  await current.setLocalDescription(await current.createOffer());
  return current.localDescription.sdp;
};
window.answer = async (sdp) => {
  await pc.setRemoteDescription({ type: 'answer', sdp });
  for (const c of queued.splice(0)) await pc.addIceCandidate(c);
};
window.remote = async (c) => pc.remoteDescription ? pc.addIceCandidate(c) : queued.push(c);
window.stop = () => { pc?.close(); pc = null; };
window.sent = async () => {
  if (!pc) return {};
  const stats = [...(await pc.getStats()).values()];
  const video = stats.find(s => s.type === 'outbound-rtp' && s.kind === 'video') || {};
  const pair = stats.find(s => s.type === 'candidate-pair' && s.nominated && s.state === 'succeeded') || {};
  return {
    codec: stats.find(s => s.id === video.codecId)?.mimeType, frames: video.framesEncoded,
    local: stats.find(s => s.id === pair.localCandidateId)?.candidateType,
    remote: stats.find(s => s.id === pair.remoteCandidateId)?.candidateType,
  };
};
</script>
"""


class FakeCamera:
    """Registers as the camera of a room and offers to every parent."""

    def __init__(
        self,
        url: str,
        token: str,
        camera: str,
        ice_servers: list[dict[str, Any]] | None = None,
    ) -> None:
        """Initialize."""
        self.url = url
        self.token = token
        self.camera = camera
        self.ice_servers = ice_servers or []
        self.notes: list[str] = []
        self.offers: list[str] = []
        self.parent: str | None = None
        self.sio = socketio.AsyncClient()

    async def start(self) -> None:
        """Open Chrome and join signaling."""
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            channel="chrome",
            args=[
                "--autoplay-policy=no-user-gesture-required",
                # Test on one machine: offer real addresses, not mDNS names.
                "--disable-features=WebRtcHideLocalIpsWithMdns",
            ],
        )
        self.page = await self._browser.new_page()
        await self.page.expose_function("note", self.notes.append)
        await self.page.expose_function("candidate", self._local_candidate)
        await self.page.set_content(PAGE)

        self.sio.on("joined", self._joined)
        self.sio.on("answer", self._answer)
        self.sio.on("candidate", self._candidate)
        self.sio.on("left", self._left)
        await self.sio.connect(
            self.url, auth={"token": self.token}, transports=["websocket"]
        )
        await self.sio.emit("register", {"mode": "baby", "camera": {"id": self.camera}})

    async def stop(self) -> None:
        """Leave and close Chrome."""
        await self.sio.disconnect()
        await self._browser.close()
        await self._playwright.stop()

    async def stats(self) -> dict[str, Any]:
        """Return what the camera is sending."""
        return await self.page.evaluate("window.sent()")

    async def _joined(self, message: dict[str, Any]) -> None:
        if message.get("mode") != "parent":
            return
        self.parent = message["socket"]
        sdp = await self.page.evaluate("s => window.start(s)", self.ice_servers)
        self.offers.append(sdp)
        await self._emit("offer", {"type": "offer", "sdp": sdp})

    async def _local_candidate(self, candidate: dict[str, Any]) -> None:
        # Like simple-peer: trickled after the offer.
        await asyncio.sleep(0.05)
        await self._emit("candidate", {"type": "candidate", "candidate": candidate})

    async def _emit(self, event: str, data: dict[str, Any]) -> None:
        await self.sio.emit(
            event, {"to": self.parent, "camera": {"id": self.camera}, "data": data}
        )

    async def _answer(self, message: dict[str, Any]) -> None:
        self.notes.append("answer")
        await self.page.evaluate("s => window.answer(s)", message["data"]["sdp"])

    async def _candidate(self, message: dict[str, Any]) -> None:
        self.notes.append("remote-candidate")
        await self.page.evaluate("c => window.remote(c)", message["data"]["candidate"])

    async def _left(self, message: dict[str, Any]) -> None:
        if message.get("socket") == self.parent:
            self.notes.append("parent-left")
            await self.page.evaluate("window.stop()")
