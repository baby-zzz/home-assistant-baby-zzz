"""The cameras of one account: polled, and updated at once by the account socket."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import BabyZzzApi, BabyZzzAuthError, BabyZzzError, token_claims
from .const import DOMAIN, UPDATE_INTERVAL_SECONDS
from .signaling import AccountSignaling
from .stream import CameraStream, Go2Rtc

_LOGGER = logging.getLogger(__name__)

KIND_PHONE = "phone"
KIND_IP = "ip"


@dataclass
class BabyZzzData:
    """What the account has."""

    cameras: dict[str, dict[str, Any]] = field(default_factory=dict)
    alerts: dict[str, dict[str, Any]] = field(default_factory=dict)


class BabyZzzCoordinator(DataUpdateCoordinator[BabyZzzData]):
    """Keeps the list of cameras and their streams."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: BabyZzzApi,
        go2rtc: Callable[[], Go2Rtc | None],
        device_id: str,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )
        self.api = api
        self.go2rtc = go2rtc
        self.device_id = device_id
        self.streams: dict[str, CameraStream] = {}
        self._own_account: str | None = None
        # Presence events since the last fetch began: newer than the list it returns.
        self._presence: dict[str, bool] = {}
        self.account_signaling = AccountSignaling(
            api.session,
            api.base_url,
            api.get_token,
            self._accounts,
            self._on_presence,
            self._on_refresh,
        )

    async def _async_update_data(self) -> BabyZzzData:
        self._presence.clear()
        try:
            claims = token_claims(await self.api.get_token())
            self._own_account = claims.get("account")
            phones = await self.api.get_cameras()
            ip_cameras = await self.api.get_ip_cameras()
            alerts = await self.api.get_noise_alerts()
        except BabyZzzAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="sign_in_expired"
            ) from err
        except BabyZzzError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        cameras = {c["id"]: {**c, "kind": KIND_PHONE} for c in phones}
        cameras.update({c["id"]: {**c, "kind": KIND_IP} for c in ip_cameras})
        for camera_id, online in self._presence.items():
            if cameras.get(camera_id, {}).get("kind") == KIND_IP:
                cameras[camera_id]["relayOnline"] = online
        for camera_id in set(self.streams) - set(cameras):
            await self.streams.pop(camera_id).close()
        return BabyZzzData(cameras, {a["camera"]: a for a in alerts})

    def stream(self, camera_id: str) -> CameraStream:
        """Return the camera's stream session."""
        if camera_id not in self.streams:
            self.streams[camera_id] = CameraStream(
                self.api,
                self.go2rtc,
                lambda: self.data.cameras[camera_id],
                self.device_id,
                lambda coro: self.config_entry.async_create_background_task(
                    self.hass, coro, f"{DOMAIN} stream"
                ),
            )
        return self.streams[camera_id]

    async def async_close_streams(self) -> None:
        """End every camera session."""
        while self.streams:
            await self.streams.popitem()[1].close()

    def _accounts(self) -> set[str]:
        accounts = {c.get("account") for c in (self.data.cameras.values())}
        accounts.add(self._own_account)
        return {a for a in accounts if a}

    @callback
    def _on_presence(self, presence: dict[str, Any]) -> None:
        camera_id = presence.get("camera", "")
        self._presence[camera_id] = bool(presence.get("online"))
        camera = self.data.cameras.get(camera_id)
        if camera is None or camera["kind"] != KIND_IP:
            self._on_refresh()
            return
        camera["relayOnline"] = bool(presence.get("online"))
        self.async_update_listeners()

    @callback
    def _on_refresh(self) -> None:
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{DOMAIN} refresh"
        )
