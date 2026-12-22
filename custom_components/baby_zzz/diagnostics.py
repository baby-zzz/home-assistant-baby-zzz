"""Diagnostics without tokens, names, ids, addresses or picture links."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import BabyZzzConfigEntry

# Allow-lists: a field the server adds later is never exported by accident.
_CAMERA_FIELDS = ("kind", "relayOnline", "thumbnailsEnabled", "isOwner")
_ALERT_FIELDS = ("cry", "noise")
_REDACT = {"access_token", "refresh_token", "id_token", "device_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BabyZzzConfigEntry
) -> dict[str, Any]:
    """Return diagnostics of an account."""
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(
            {
                "access_token": "x",
                "refresh_token": "x",
                "device_id": "x",
                "expires_in": entry.data["token"].get("expires_in"),
            },
            _REDACT,
        ),
        "last_update_success": coordinator.last_update_success,
        "account_socket_connected": coordinator.account_signaling.connected,
        "go2rtc_available": coordinator.go2rtc() is not None,
        "cameras": [
            {
                **{k: camera.get(k) for k in _CAMERA_FIELDS if k in camera},
                "has_preview": bool(camera.get("preview")),
                "streaming": camera_id in coordinator.streams
                and coordinator.streams[camera_id].active,
            }
            for camera_id, camera in coordinator.data.cameras.items()
        ],
        "alerts": [
            {k: alert.get(k) for k in _ALERT_FIELDS}
            for alert in coordinator.data.alerts.values()
        ],
    }
