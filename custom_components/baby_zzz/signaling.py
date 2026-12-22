"""The Socket.io side: a "parent" watching one camera, and the account socket.

The camera is always the initiator: it sends the offer and this side answers.
Tokens and SDP are never logged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from typing import Any

from aiohttp import ClientSession
import socketio
from yarl import URL

from .api import BabyZzzError, token_claims
from .const import DEVICE_LABEL

_LOGGER = logging.getLogger(__name__)

# python-socketio and engineio log whole packets at info level: keep them quiet.
_SILENT = logging.getLogger(f"{__name__}.transport")
_SILENT.disabled = True

GetToken = Callable[[], Awaitable[str]]
CONNECT_TIMEOUT = 15
# Server errors after which a new socket cannot help.
PERMANENT_ERRORS = frozenset(
    {"forbidden", "access-revoked", "camera-deleted", "account-deleted"}
)


class SignalingError(BabyZzzError):
    """Signaling could not be used."""

    def __init__(self, code: str) -> None:
        """Initialize with the server's code."""
        super().__init__(f"Signaling failed: {code}")
        self.code = code


class SignalingClient:
    """One Socket.io connection with a fresh token."""

    def __init__(self, session: ClientSession, api_url: str, get_token: GetToken):
        """Initialize."""
        self._api_url = api_url.rstrip("/")
        self._get_token = get_token
        self._cell_hint = True
        self._connect_error: Any = None
        self.error_code: str | None = None
        self.closed = asyncio.Event()
        self.sio = socketio.AsyncClient(
            reconnection=False,
            http_session=session,
            logger=_SILENT,
            engineio_logger=_SILENT,
            handle_sigint=False,
        )
        self.sio.on("connect_error", self._on_connect_error)
        self.sio.on("disconnect", self._on_disconnect)
        self.sio.on("error", self._on_error)

    async def connect(self) -> None:
        """Open the socket."""
        token = await self._get_token()
        url = URL(self._api_url)
        cell = token_claims(token).get("home_cell")
        if self._cell_hint and isinstance(cell, str) and cell:
            url = url.with_query(cell=cell)
        self._connect_error = None
        self.closed.clear()
        try:
            await self.sio.connect(
                str(url),
                auth={"token": token},
                transports=["websocket"],
                wait_timeout=CONNECT_TIMEOUT,
            )
        except socketio.exceptions.ConnectionError as err:
            code = _connect_error_code(self._connect_error)
            if code == "wrong-cell" and self._cell_hint:
                self._cell_hint = False
                await self.connect()
                return
            raise SignalingError(code) from err

    async def close(self) -> None:
        """Close the socket."""
        try:
            await self.sio.disconnect()
        finally:
            self.closed.set()

    async def _on_connect_error(self, data: Any = None) -> None:
        self._connect_error = data

    async def _on_disconnect(self, *_: Any) -> None:
        self.closed.set()

    async def _on_error(self, data: Any = None) -> None:
        code = data.get("code") if isinstance(data, dict) else None
        self.error_code = str(code or "error")[:40]
        _LOGGER.debug("Signaling error: %s", self.error_code)


def _connect_error_code(data: Any) -> str:
    message = data.get("message") if isinstance(data, dict) else data
    if message in ("upgrade-required", "account-deleted", "wrong-cell"):
        return str(message)
    if message and "token" in str(message).lower():
        return "invalid-token"
    return "unreachable"


class ViewerSignaling(SignalingClient):
    """A parent socket: one per watched camera."""

    def __init__(
        self,
        session: ClientSession,
        api_url: str,
        get_token: GetToken,
        camera: dict[str, Any],
        device_id: str,
        on_offer: Callable[[str, str], None],
        on_candidate: Callable[[str, dict[str, Any]], None],
        on_camera_left: Callable[[str], None],
    ) -> None:
        """Initialize. `on_offer(socket, sdp)`, `on_candidate(socket, candidate)`."""
        super().__init__(session, api_url, get_token)
        self.camera = camera
        self.device_id = device_id
        self._on_offer = on_offer
        self._on_candidate = on_candidate
        self._on_camera_left = on_camera_left
        self.sio.on("offer", self._offer)
        self.sio.on("candidate", self._candidate)
        self.sio.on("left", self._left)

    async def start(self) -> None:
        """Connect and join the camera's room."""
        await self.connect()
        await self.sio.emit(
            "register",
            {
                "mode": "parent",
                "account": self.camera.get("account"),
                "device": DEVICE_LABEL,
                "deviceId": self.device_id,
                "camera": {"id": self.camera["id"]},
            },
        )

    async def send_answer(self, to: str, sdp: str) -> None:
        """Send the answer to the camera."""
        await self._send("answer", to, {"type": "answer", "sdp": sdp})

    async def send_candidate(self, to: str, candidate: str, mid: str) -> None:
        """Send one of our ICE candidates to the camera."""
        await self._send(
            "candidate",
            to,
            {
                "type": "candidate",
                "candidate": {
                    "candidate": candidate,
                    "sdpMLineIndex": 0,
                    "sdpMid": mid,
                },
            },
        )

    async def _send(self, event: str, to: str, data: dict[str, Any]) -> None:
        if not self.sio.connected:
            return
        await self.sio.emit(
            event,
            {
                "to": to,
                "account": self.camera.get("account"),
                "camera": {"id": self.camera["id"]},
                "data": data,
            },
        )

    async def _offer(self, message: dict[str, Any]) -> None:
        sdp = (message.get("data") or {}).get("sdp")
        if sdp and message.get("from"):
            self._on_offer(message["from"], sdp)

    async def _candidate(self, message: dict[str, Any]) -> None:
        candidate = (message.get("data") or {}).get("candidate")
        if isinstance(candidate, dict) and message.get("from"):
            self._on_candidate(message["from"], candidate)

    async def _left(self, message: dict[str, Any]) -> None:
        # `lost` only says the signaling dropped; the media may still be open.
        if message.get("mode") == "baby" and message.get("reason") != "lost":
            self._on_camera_left(message.get("socket", ""))


class AccountSignaling:
    """The account socket: tells when cameras change or a relay comes and goes."""

    def __init__(
        self,
        session: ClientSession,
        api_url: str,
        get_token: GetToken,
        accounts: Callable[[], set[str]],
        on_presence: Callable[[dict[str, Any]], None],
        on_refresh: Callable[[], None],
    ) -> None:
        """Initialize."""
        self._args = (session, api_url, get_token)
        self._accounts = accounts
        self._on_presence = on_presence
        self._on_refresh = on_refresh
        self.connected = False

    async def run(self) -> None:
        """Stay connected until cancelled; polling covers the gaps."""
        delay = 5.0
        while True:
            client = SignalingClient(*self._args)
            client.sio.on("camera:presence", self._presence)
            client.sio.on("account:refresh-cameras", self._refresh)
            try:
                if accounts := self._accounts():
                    await client.connect()
                    for account in accounts:
                        await client.sio.emit(
                            "account-member-joined", {"account": account}
                        )
                    self.connected = True
                    delay = 5.0
                    # A change may have happened while disconnected.
                    self._on_refresh()
                    await client.closed.wait()
            except BabyZzzError as err:
                _LOGGER.debug("Account socket: %s", err)
            except Exception:  # keep the loop alive; polling still works
                _LOGGER.warning("Account socket failed", exc_info=True)
            finally:
                self.connected = False
                await client.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300.0)

    async def _presence(self, data: dict[str, Any]) -> None:
        self._on_presence(data)

    async def _refresh(self, _data: Any = None) -> None:
        self._on_refresh()
