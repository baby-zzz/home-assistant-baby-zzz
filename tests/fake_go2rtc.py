"""The parts of go2rtc's API the integration uses, without any media.

A producer is "receiving" as soon as it answers, unless `media` is off.
"""

from __future__ import annotations

from typing import Any

from aiohttp import WSMsgType, web

CANDIDATE = "candidate:1 1 udp 2130706431 127.0.0.1 9 typ host"


class FakeGo2Rtc:
    """Records streams, offers and candidates."""

    def __init__(self) -> None:
        """Initialize."""
        self.url = ""
        self.streams: dict[str, list[str]] = {}
        self.producers: dict[str, list[web.WebSocketResponse]] = {}
        self.viewers: dict[str, int] = {}
        self.offers: list[tuple[str, dict[str, Any]]] = []
        self.candidates: list[tuple[str, str]] = []
        self.media = True
        self.error: str | None = None
        self.app = web.Application()
        self.app.router.add_get("/api/streams", self._get)
        self.app.router.add_put("/api/streams", self._put)
        self.app.router.add_delete("/api/streams", self._delete)
        self.app.router.add_get("/api/ws", self._ws)
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        """Listen on a free loopback port."""
        self._runner = web.AppRunner(self.app, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        self.url = f"http://127.0.0.1:{self._runner.addresses[0][1]}/"

    async def stop(self) -> None:
        """Stop."""
        if self._runner:
            await self._runner.cleanup()

    async def drop_producers(self) -> None:
        """Lose the camera's connection, as go2rtc does when ICE fails."""
        for sockets in self.producers.values():
            sockets.clear()

    async def _get(self, request: web.Request) -> web.Response:
        name = request.query["src"]
        if name not in self.streams:
            return web.Response(status=404)
        producers = [{"url": source} for source in self.streams[name]]
        producers += [
            {"url": "external", "bytes_recv": 1000 if self.media else 0}
            for _ in self.producers.get(name, [])
        ]
        consumers = [{} for _ in range(self.viewers.get(name, 0))]
        return web.json_response({"producers": producers, "consumers": consumers})

    async def _put(self, request: web.Request) -> web.Response:
        self.streams[request.query["name"]] = request.query.getall("src")
        return web.Response()

    async def _delete(self, request: web.Request) -> web.Response:
        self.streams.pop(request.query["src"], None)
        return web.Response()

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        producer = request.query.get("dst")
        name = producer or request.query["src"]
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                data = message.json()
                if data["type"] == "webrtc":
                    self.offers.append((name, data["value"]))
                    if self.error:
                        await ws.send_json({"type": "error", "value": self.error})
                        continue
                    if producer:
                        self.producers.setdefault(name, []).append(ws)
                    answer = {"type": "answer", "sdp": "v=0\r\nanswer"}
                    await ws.send_json({"type": "webrtc", "value": answer})
                    await ws.send_json({"type": "webrtc/candidate", "value": CANDIDATE})
                elif data["type"] == "webrtc/candidate":
                    self.candidates.append((name, data["value"]))
        finally:
            if ws in self.producers.get(name, []):
                self.producers[name].remove(ws)
        return ws
