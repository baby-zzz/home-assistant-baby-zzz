"""Mute a camera's noise and crying alerts for 30 minutes.

This is the signed-in user's own snooze, the same as "Snooze 30 min" on a phone
notification.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import BabyZzzConfigEntry
from .api import BabyZzzError
from .const import DOMAIN, SNOOZE_MINUTES
from .coordinator import BabyZzzCoordinator
from .entity import BabyZzzEntity, add_per_camera

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyZzzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches."""
    coordinator = entry.runtime_data
    add_per_camera(
        entry,
        async_add_entities,
        lambda: [i for i in coordinator.data.alerts if i in coordinator.data.cameras],
        lambda camera_id: SnoozeSwitch(coordinator, camera_id),
    )


class SnoozeSwitch(BabyZzzEntity, SwitchEntity):
    """On while the alerts are snoozed."""

    _attr_translation_key = "snooze"

    def __init__(self, coordinator: BabyZzzCoordinator, camera_id: str) -> None:
        """Initialize."""
        super().__init__(coordinator, camera_id, "snooze")

    @property
    def is_on(self) -> bool:
        """Return whether a snooze is running."""
        alert = self.coordinator.data.alerts.get(self.camera_id) or {}
        until = dt_util.parse_datetime(alert.get("snoozedUntil") or "")
        return until is not None and until > dt_util.utcnow()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Snooze for 30 minutes."""
        await self._call(
            self.coordinator.api.snooze_alerts(self.camera_id, SNOOZE_MINUTES)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End the snooze."""
        await self._call(self.coordinator.api.end_snooze(self.camera_id))

    async def _call(self, request) -> None:
        try:
            await request
        except BabyZzzError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        await self.coordinator.async_refresh()
