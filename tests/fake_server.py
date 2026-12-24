"""A local stand-in for the Baby Zzz's API, signaling and token endpoint.

It follows the public signaling protocol closely enough for tests: a parent and a
camera register for a camera, hear `joined` and `left`, and have `offer`, `answer`
and `candidate` relayed between them.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from typing import Any

from aiohttp import web
import socketio

ACCOUNT = "44444444-4444-4444-8444-444444444444"
USER = "22222222-2222-4222-8222-222222222222"
PHONE_CAMERA = "66666666-6666-4666-8666-666666666666"
IP_CAMERA = "99999999-9999-4999-8999-999999999999"
# A tiny valid JPEG header is enough for the tests.
PICTURE_TIME = "2026-12-23T02:15:00.123Z"
JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"


def make_token(**claims: Any) -> str:
    """Return an unsigned JWT with the given claims."""
    payload = {"sub": USER, "userid": USER, "account": ACCOUNT, **claims}
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


class FakeServer:
    """The fake server. Everything it receives is recorded for assertions."""

    def __init__(self) -> None:
        """Initialize."""
        self.url = ""
        self.token = make_token(name="Test Parent")
        self.requests: list[tuple[str, str, Any]] = []
        self.events: list[tuple[str, str, Any]] = []
        self.connections: list[dict[str, Any]] = []
        self.members: dict[str, dict[str, Any]] = {}
        self.preview_cut = False
        self.preview_requests = 0
        self.cameras = [
            {
                "id": PHONE_CAMERA,
                "name": "Nursery",
                "account": ACCOUNT,
                "preview": None,
                "previewAt": PICTURE_TIME,
            }
        ]
        self.ip_cameras = [
            {
                "id": IP_CAMERA,
                "name": "Crib",
                "account": ACCOUNT,
                "preview": None,
                "previewAt": PICTURE_TIME,
                "relayOnline": True,
                "relayLabel": "Home computer",
            }
        ]
        self.alerts = [
            {
                "camera": PHONE_CAMERA,
                "account": ACCOUNT,
                "cry": "normal",
                "noise": "off",
                "snoozedUntil": None,
            }
        ]
        self.turn: dict[str, Any] = {"urls": ["stun:stun.example.org:3478"]}
        self.status = 200
        self.codes: dict[str, str] = {}
        self.refresh_token = "refresh-1"
        self.sio = socketio.AsyncServer(async_mode="aiohttp", cors_allowed_origins="*")
        self.app = web.Application()
        self.sio.attach(self.app)
        self._runner: web.AppRunner | None = None
        self._routes()
        self._oauth()
        self._signaling()

    async def start(self, port: int = 0) -> None:
        """Listen on a loopback port (a free one by default)."""
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", port)
        await site.start()
        self.url = f"http://127.0.0.1:{self._runner.addresses[0][1]}"
        for camera in (*self.cameras, *self.ip_cameras):
            camera["preview"] = f"{self.url}/preview/{camera['id']}?signature=x"

    async def stop(self) -> None:
        """Stop."""
        for sid, _ in list(self.sio.manager.get_participants("/", None)):
            await self.sio.disconnect(sid)
        await self.sio.shutdown()
        # python-engineio leaves the ping timer of a closed client sleeping.
        for task in asyncio.all_tasks():
            if task.get_coro().__qualname__ == "AsyncSocket._send_ping":
                task.cancel()
        if self._runner:
            await self._runner.cleanup()

    def _routes(self) -> None:
        def get(path: str, value):
            async def handler(request: web.Request) -> web.StreamResponse:
                self.requests.append(("GET", request.path, None))
                if self.status != 200:
                    return web.Response(status=self.status)
                if request.headers.get("Authorization") != f"Bearer {self.token}":
                    return web.Response(status=401)
                return web.json_response(value())

            self.app.router.add_get(path, handler)

        get("/user/cameras", lambda: self.cameras)
        get("/user/ip-cameras", lambda: self.ip_cameras)
        get("/user/noise-alerts", lambda: self.alerts)
        get("/auth/turn-credentials", lambda: self.turn)

        async def snooze(request: web.Request) -> web.StreamResponse:
            body = await request.json() if request.can_read_body else None
            self.requests.append((request.method, request.path, body))
            for alert in self.alerts:
                if alert["camera"] == request.match_info["camera"]:
                    alert["snoozedUntil"] = (
                        "2999-01-01T00:00:00.000Z" if request.method == "PUT" else None
                    )
            return web.Response(status=204)

        path = "/user/cameras/{camera}/alert-snooze"
        self.app.router.add_put(path, snooze)
        self.app.router.add_delete(path, snooze)

        async def preview(request: web.Request) -> web.StreamResponse:
            self.preview_requests += 1
            # In pieces, as over the internet; `preview_cut` breaks off half way.
            response = web.StreamResponse(headers={"Content-Type": "image/jpeg"})
            response.content_length = len(JPEG)
            await response.prepare(request)
            half = len(JPEG) // 2
            await response.write(JPEG[:half])
            await asyncio.sleep(0.05)
            if self.preview_cut:
                request.transport.abort()
                return response
            await response.write(JPEG[half:])
            return response

        self.app.router.add_get("/preview/{camera}", preview)

    def _oauth(self) -> None:
        """The issuer's endpoints: Authorization Code with PKCE, public client."""
        base = "/protocol/openid-connect"

        async def authorize(request: web.Request) -> web.StreamResponse:
            query = request.query
            code = f"code-{len(self.codes)}"
            self.codes[code] = query["code_challenge"]
            raise web.HTTPFound(
                f"{query['redirect_uri']}?code={code}&state={query['state']}"
            )

        async def token(request: web.Request) -> web.StreamResponse:
            data = dict(await request.post())
            self.requests.append(("POST", request.path, data))
            if data["grant_type"] == "authorization_code":
                digest = hashlib.sha256(data["code_verifier"].encode()).digest()
                challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
                if self.codes.pop(data["code"], None) != challenge:
                    return web.json_response({"error": "invalid_grant"}, status=400)
            elif data.get("refresh_token") != self.refresh_token:
                return web.json_response({"error": "invalid_grant"}, status=400)
            return web.json_response(
                {
                    "access_token": self.token,
                    "refresh_token": self.refresh_token,
                    "token_type": "Bearer",
                    "expires_in": 3600,
                }
            )

        async def revoke(request: web.Request) -> web.StreamResponse:
            self.requests.append(("POST", request.path, dict(await request.post())))
            return web.Response()

        self.app.router.add_get(f"{base}/auth", authorize)
        self.app.router.add_post(f"{base}/token", token)
        self.app.router.add_post(f"{base}/revoke", revoke)

    def _signaling(self) -> None:
        sio = self.sio

        @sio.event
        async def connect(sid, environ, auth):
            self.connections.append(
                {
                    "query": environ.get("QUERY_STRING", ""),
                    "origin": environ.get("HTTP_ORIGIN"),
                }
            )
            if (auth or {}).get("token") != self.token:
                raise socketio.exceptions.ConnectionRefusedError("Invalid token")

        @sio.on("register")
        async def register(sid, data):
            self.events.append(("register", sid, data))
            camera = data["camera"]["id"]
            me = {
                "account": ACCOUNT,
                "socket": sid,
                "mode": data["mode"],
                "device": data.get("device"),
                "camera": camera,
            }
            others = [
                m
                for m in self.members.values()
                if m["camera"] == camera and m["mode"] != data["mode"]
            ]
            self.members[sid] = me
            for other in others:
                await sio.emit("joined", me, to=other["socket"])
                await sio.emit("joined", other, to=sid)
            return {"ok": True}

        @sio.on("account-member-joined")
        async def account_joined(sid, data):
            self.events.append(("account-member-joined", sid, data))
            await sio.enter_room(sid, data["account"])
            return {"ok": True}

        def relay(event: str):
            async def handler(sid, data):
                self.events.append((event, sid, data))
                me, target = self.members.get(sid), self.members.get(data.get("to"))
                if me and target and me["camera"] == target["camera"]:
                    await sio.emit(
                        event,
                        {"data": data["data"], "camera": me["camera"], "from": sid},
                        to=target["socket"],
                    )

            sio.on(event, handler)

        for event in ("offer", "answer", "candidate"):
            relay(event)

        @sio.event
        async def disconnect(sid, *_):
            self.events.append(("disconnect", sid, None))
            me = self.members.pop(sid, None)
            if not me:
                return
            for other in list(self.members.values()):
                if other["camera"] == me["camera"] and other["mode"] != me["mode"]:
                    await sio.emit("left", {**me, "reason": "lost"}, to=other["socket"])
