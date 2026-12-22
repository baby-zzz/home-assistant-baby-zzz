"""Brings a camera's WebRTC stream into Home Assistant's go2rtc, on demand.

The camera sends the offer. go2rtc's WebSocket API takes that offer as a
*producer*, so no media passes through Python and nothing is re-encoded:

    camera --signaling--> here --offer--> go2rtc --answer--> here --> camera
    camera ===================== media (WebRTC) ==================> go2rtc

go2rtc then serves it as WebRTC to browsers and as RTSP to Home Assistant's HLS.
The session is closed when go2rtc has had no viewer for a while: a phone camera or
a metered relay must not stream when nobody watches. SDP is never logged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import logging
import secrets
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
from go2rtc_client.exceptions import Go2RtcClientError
from go2rtc_client.ws import (
    Go2RtcWsClient,
    ReceiveMessages,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCOffer,
    WsError,
)
from webrtc_models import RTCIceServer
from yarl import URL

from .api import BabyZzzApi, BabyZzzError
from .sdp import first_mid, prefer_h264
from .signaling import PERMANENT_ERRORS, ViewerSignaling

_LOGGER = logging.getLogger(__name__)

# A stream that has no producer yet: go2rtc needs a source to create a stream.
_PLACEHOLDER = "rtsp://127.0.0.1:1/baby-zzz"
_TIMEOUT = ClientTimeout(total=10)

OFFER_TIMEOUT = 20.0
MEDIA_TIMEOUT = 20.0
IDLE_TIMEOUT = 30.0
POLL_INTERVAL = 2.0
_MAX_RESTART_DELAY = 30.0


class StreamError(BabyZzzError):
    """The stream could not be started."""

    def __init__(self, key: str) -> None:
        """Initialize with a translation key."""
        super().__init__(f"Stream failed: {key}")
        self.key = key


@dataclass
class Go2Rtc:
    """How to reach go2rtc."""

    session: ClientSession
    url: str
    rtsp_url: str

    async def streams(self, name: str) -> dict[str, Any] | None:
        """Return the state of one stream, or None when it does not exist."""
        async with self.session.get(
            URL(self.url).with_path("/api/streams"),
            params={"src": name},
            timeout=_TIMEOUT,
        ) as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            return await response.json(content_type=None)

    async def add_stream(self, name: str, sources: list[str]) -> None:
        """Create a stream."""
        async with self.session.put(
            URL(self.url).with_path("/api/streams"),
            params=[("name", name), *(("src", source) for source in sources)],
            timeout=_TIMEOUT,
        ) as response:
            response.raise_for_status()

    async def delete_stream(self, name: str) -> None:
        """Remove a stream."""
        async with self.session.delete(
            URL(self.url).with_path("/api/streams"),
            params={"src": name},
            timeout=_TIMEOUT,
        ) as response:
            response.raise_for_status()


class CameraStream:
    """One camera's session: at most one, shared by every viewer."""

    def __init__(
        self,
        api: BabyZzzApi,
        go2rtc: Callable[[], Go2Rtc | None],
        camera: Callable[[], dict[str, Any]],
        device_id: str,
        create_task: Callable[[Any], asyncio.Task[Any]] = asyncio.create_task,
    ) -> None:
        """Initialize."""
        self._api = api
        self._go2rtc = go2rtc
        self._camera = camera
        self._device_id = device_id
        self._create_task = create_task
        # Random, so other programs on the host cannot guess the loopback URL.
        self.name = f"baby_zzz_{secrets.token_hex(12)}"
        self.hls_name = f"{self.name}_hls"
        self._lock = asyncio.Lock()
        self._signaling: ViewerSignaling | None = None
        self._peer: _Peer | None = None
        self._supervisor: asyncio.Task[Any] | None = None
        self._ready = asyncio.Event()
        self._events: asyncio.Queue[tuple[str, str, Any]] = asyncio.Queue()
        self._pump: asyncio.Task[Any] | None = None
        self._demand_until = 0.0

    @property
    def active(self) -> bool:
        """Return whether a session with the camera is open."""
        return self._signaling is not None

    @property
    def rtsp_url(self) -> str | None:
        """Return the URL Home Assistant's HLS stream reads."""
        if (go2rtc := self._go2rtc()) is None:
            return None
        return f"{go2rtc.rtsp_url}/{self.hls_name}?video&audio=aac"

    async def ensure(self) -> None:
        """Start the session if needed and wait until media arrives."""
        async with self._lock:
            self._keep(IDLE_TIMEOUT)
            if self._is_live():
                return
            await self._stop_session()
            try:
                await self._start()
            except (ClientError, Go2RtcClientError, TimeoutError) as err:
                await self._stop_session()
                _LOGGER.debug("go2rtc failed: %s", type(err).__name__)
                raise StreamError("go2rtc_failed") from err
            except BaseException:
                await self._stop_session()
                raise
            if self._supervisor is None or self._supervisor.done():
                self._supervisor = self._create_task(self._supervise())

    async def close(self) -> None:
        """Stop the session and remove the streams."""
        if self._supervisor:
            self._supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._supervisor
            self._supervisor = None
        async with self._lock:
            await self._stop_session()
            if go2rtc := self._go2rtc():
                for name in (self.hls_name, self.name):
                    with contextlib.suppress(ClientError, TimeoutError):
                        await go2rtc.delete_stream(name)

    def _keep(self, seconds: float) -> None:
        loop = asyncio.get_running_loop()
        self._demand_until = max(self._demand_until, loop.time() + seconds)

    def _is_live(self) -> bool:
        return (
            self._signaling is not None
            and not self._signaling.closed.is_set()
            and self._peer is not None
            and self._peer.alive
            and self._ready.is_set()
        )

    async def _start(self) -> None:
        go2rtc = self._go2rtc()
        if go2rtc is None:
            raise StreamError("go2rtc_missing")
        if await go2rtc.streams(self.name) is None:
            await go2rtc.add_stream(self.name, [_PLACEHOLDER])
        if await go2rtc.streams(self.hls_name) is None:
            # As Home Assistant's own go2rtc provider does: the stream itself, then
            # ffmpeg to add AAC audio (HLS has no Opus or G.711). Video is copied.
            await go2rtc.add_stream(
                self.hls_name,
                [
                    f"{go2rtc.rtsp_url}/{self.name}",
                    f"ffmpeg:{self.hls_name}#audio=aac",
                ],
            )
        ice_servers = await self._api.get_ice_servers()
        self._events = asyncio.Queue()
        self._ready.clear()
        events = self._events
        self._signaling = ViewerSignaling(
            self._api.session,
            self._api.base_url,
            self._api.get_token,
            self._camera(),
            self._device_id,
            on_offer=lambda sock, sdp: events.put_nowait(("offer", sock, sdp)),
            on_candidate=lambda sock, c: events.put_nowait(("candidate", sock, c)),
            on_camera_left=lambda sock: events.put_nowait(("left", sock, None)),
        )
        await self._signaling.start()
        self._pump = self._create_task(self._process(ice_servers, go2rtc))
        ready = asyncio.ensure_future(self._ready.wait())
        closed = asyncio.ensure_future(self._signaling.closed.wait())
        try:
            done, _ = await asyncio.wait(
                {ready, closed},
                timeout=OFFER_TIMEOUT,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if ready not in done and self._peer is not None and not closed.done():
                done, _ = await asyncio.wait(
                    {ready, closed},
                    timeout=MEDIA_TIMEOUT,
                    return_when=asyncio.FIRST_COMPLETED,
                )
        finally:
            ready.cancel()
            closed.cancel()
        if self._ready.is_set():
            return
        if code := self._signaling.error_code:
            raise StreamError(
                "access_denied" if code in PERMANENT_ERRORS else "signaling_failed"
            )
        raise StreamError("camera_offline" if self._peer is None else "no_media")

    async def _process(self, ice_servers: list[dict[str, Any]], go2rtc: Go2Rtc) -> None:
        """Handle the camera's messages in order."""
        early: list[tuple[str, dict[str, Any]]] = []
        media_wait: asyncio.Task[Any] | None = None
        try:
            while True:
                kind, sock, data = await self._events.get()
                if kind == "offer":
                    # Every offer starts a new connection.
                    if self._peer:
                        await self._peer.close()
                    if media_wait:
                        media_wait.cancel()
                    self._ready.clear()
                    self._peer = _Peer(sock, self._signaling, go2rtc, self.name)
                    try:
                        await self._peer.offer(data, ice_servers)
                        for early_sock, candidate in early:
                            if early_sock == sock:
                                await self._peer.candidate(candidate)
                    except (Go2RtcClientError, ClientError) as err:
                        _LOGGER.debug("go2rtc refused: %s", type(err).__name__)
                        self._peer.alive = False
                    early.clear()
                    media_wait = self._create_task(self._wait_for_media(go2rtc))
                elif kind == "candidate":
                    if self._peer and self._peer.socket == sock:
                        with contextlib.suppress(Go2RtcClientError, ClientError):
                            await self._peer.candidate(data)
                    else:
                        early.append((sock, data))
                elif kind == "left" and self._peer and self._peer.socket == sock:
                    await self._peer.close()
                    self._peer = None
                    self._ready.clear()
        finally:
            if media_wait:
                media_wait.cancel()

    async def _wait_for_media(self, go2rtc: Go2Rtc) -> None:
        while True:
            with contextlib.suppress(ClientError, TimeoutError):
                if _receiving(await go2rtc.streams(self.name)):
                    self._ready.set()
                    return
            await asyncio.sleep(0.2)

    async def _supervise(self) -> None:
        """Close the session when nobody watches; reopen it while somebody does."""
        delay = POLL_INTERVAL
        while True:
            await asyncio.sleep(delay)
            delay = POLL_INTERVAL
            go2rtc = self._go2rtc()
            if go2rtc is None:
                continue
            try:
                info = await go2rtc.streams(self.name)
                hls = await go2rtc.streams(self.hls_name)
            except ClientError, TimeoutError:
                info = hls = None
            if _viewers(info) or _viewers(hls):
                self._keep(IDLE_TIMEOUT)
            async with self._lock:
                if asyncio.get_running_loop().time() >= self._demand_until:
                    _LOGGER.debug("No viewer: closing the camera session")
                    await self._stop_session()
                    return
                lost = self._signaling is None or self._signaling.closed.is_set()
                # The peer is gone, or go2rtc dropped it (connection failed).
                lost = lost or (self._ready.is_set() and not _receiving(info))
                if not lost:
                    continue
                if self._signaling and self._signaling.error_code in PERMANENT_ERRORS:
                    await self._stop_session()
                    return
                await self._stop_session()
                try:
                    await self._start()
                except BabyZzzError, Go2RtcClientError, ClientError, TimeoutError:
                    await self._stop_session()
                    delay = _MAX_RESTART_DELAY / 2

    async def _stop_session(self) -> None:
        self._ready.clear()
        if self._pump:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None
        # Leaving first makes the camera close its peer, which go2rtc notices.
        signaling, self._signaling = self._signaling, None
        if signaling:
            await signaling.close()
        peer, self._peer = self._peer, None
        if peer:
            await peer.close()


class _Peer:
    """One offer from the camera, held by one go2rtc WebSocket."""

    def __init__(
        self,
        socket: str,
        signaling: ViewerSignaling | None,
        go2rtc: Go2Rtc,
        name: str,
    ) -> None:
        self.socket = socket
        self.alive = True
        self._signaling = signaling
        self._mid = "0"
        self._client = Go2RtcWsClient(go2rtc.session, go2rtc.url, destination=name)
        self._outgoing: asyncio.Queue[ReceiveMessages] = asyncio.Queue()
        self._sender: asyncio.Task[None] | None = None

    async def offer(self, sdp: str, ice_servers: list[dict[str, Any]]) -> None:
        self._mid = first_mid(sdp)
        self._client.subscribe(self._outgoing.put_nowait)
        self._sender = asyncio.create_task(self._forward())
        await self._client.send(
            WebRTCOffer(
                prefer_h264(sdp),
                [RTCIceServer(**server) for server in ice_servers],
            )
        )

    async def candidate(self, candidate: dict[str, Any]) -> None:
        if line := candidate.get("candidate"):
            await self._client.send(WebRTCCandidate(line))

    async def _forward(self) -> None:
        """Send go2rtc's answer and candidates to the camera, in order."""
        while True:
            message = await self._outgoing.get()
            if self._signaling is None:
                return
            if isinstance(message, WebRTCAnswer):
                await self._signaling.send_answer(self.socket, message.sdp)
            elif isinstance(message, WebRTCCandidate):
                await self._signaling.send_candidate(
                    self.socket, message.candidate, self._mid
                )
            elif isinstance(message, WsError):
                # The text can quote the SDP: do not log it.
                _LOGGER.debug("go2rtc could not use the camera's offer")
                self.alive = False

    async def close(self) -> None:
        self.alive = False
        if self._sender:
            self._sender.cancel()
        with contextlib.suppress(Go2RtcClientError, ClientError, TimeoutError):
            await self._client.close()


def _receiving(info: dict[str, Any] | None) -> bool:
    """Return whether media from the camera reaches go2rtc."""
    return any(
        producer.get("bytes_recv", 0) > 0
        for producer in (info or {}).get("producers") or []
    )


def _viewers(info: dict[str, Any] | None) -> int:
    return len((info or {}).get("consumers") or [])
