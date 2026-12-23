"""Client of the parts of the Baby Zzz's HTTP API that this integration uses."""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
import json
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import STUN_URLS, VERSION

USER_AGENT = f"home-assistant-baby-zzz/{VERSION}"
_TIMEOUT = ClientTimeout(total=20)
_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_IMAGE_CHUNK_BYTES = 64 * 1024


class BabyZzzError(Exception):
    """The API could not be reached or answered with an error."""


class BabyZzzAuthError(BabyZzzError):
    """The sign-in is no longer valid."""


class BabyZzzNotFound(BabyZzzError):
    """The route or object does not exist."""


def token_claims(access_token: str) -> dict[str, Any]:
    """Return the payload of a JWT without checking it (the server checks it)."""
    try:
        payload = access_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError) as err:
        raise BabyZzzAuthError("The access token cannot be read") from err
    return claims if isinstance(claims, dict) else {}


class BabyZzzApi:
    """Calls the API with a token from `get_token`."""

    def __init__(
        self,
        session: ClientSession,
        base_url: str,
        get_token: Callable[[], Awaitable[str]],
    ) -> None:
        """Initialize the client."""
        self.session = session
        self.base_url = base_url.rstrip("/")
        self.get_token = get_token

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        token = await self.get_token()
        try:
            async with self.session.request(
                method,
                f"{self.base_url}{path}",
                headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
                timeout=_TIMEOUT,
                **kwargs,
            ) as response:
                if response.status in (401, 403):
                    raise BabyZzzAuthError(f"{method} {path}: {response.status}")
                if response.status == 404:
                    raise BabyZzzNotFound(f"{method} {path}: not found")
                if response.status >= 400:
                    raise BabyZzzError(f"{method} {path}: {response.status}")
                if response.status == 204:
                    return None
                return await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            # The message of a client error can contain the URL: keep only the type.
            raise BabyZzzError(f"{method} {path}: {type(err).__name__}") from err

    async def get_cameras(self) -> list[dict[str, Any]]:
        """Return the phone cameras."""
        return await self._request("GET", "/user/cameras")

    async def get_ip_cameras(self) -> list[dict[str, Any]]:
        """Return the IP cameras (watched through Baby Zzz's Desktop)."""
        try:
            return await self._request("GET", "/user/ip-cameras")
        except BabyZzzNotFound:
            return []

    async def get_noise_alerts(self) -> list[dict[str, Any]]:
        """Return the user's alert settings per camera."""
        try:
            return await self._request("GET", "/user/noise-alerts")
        except BabyZzzNotFound:
            return []

    async def snooze_alerts(self, camera_id: str, minutes: int) -> None:
        """Mute the camera's alerts for this user."""
        await self._request(
            "PUT", f"/user/cameras/{camera_id}/alert-snooze", json={"minutes": minutes}
        )

    async def end_snooze(self, camera_id: str) -> None:
        """Turn the camera's alerts on again."""
        await self._request("DELETE", f"/user/cameras/{camera_id}/alert-snooze")

    async def get_ice_servers(self) -> list[dict[str, Any]]:
        """Return public STUN servers and, when the plan allows it, the relay."""
        servers: list[dict[str, Any]] = [{"urls": list(STUN_URLS)}]
        try:
            turn = await self._request("GET", "/auth/turn-credentials")
        except BabyZzzAuthError:
            raise
        except BabyZzzError:
            return servers
        # Never a TURN URL without credentials (contracts of the service).
        if turn.get("username") and turn.get("credential") and turn.get("urls"):
            servers.append(
                {
                    "urls": turn["urls"],
                    "username": turn["username"],
                    "credential": turn["credential"],
                }
            )
        return servers

    async def get_image(self, signed_url: str) -> bytes | None:
        """Fetch a camera's latest preview picture from its signed URL."""
        try:
            async with self.session.get(
                signed_url, headers={"User-Agent": USER_AGENT}, timeout=_TIMEOUT
            ) as response:
                if response.status != 200:
                    return None
                # read(n) would return what has arrived so far, not the whole picture.
                data = bytearray()
                async for chunk in response.content.iter_chunked(_IMAGE_CHUNK_BYTES):
                    data += chunk
                    if len(data) > _MAX_IMAGE_BYTES:
                        return None
        except ClientError, TimeoutError:
            return None
        return bytes(data)
