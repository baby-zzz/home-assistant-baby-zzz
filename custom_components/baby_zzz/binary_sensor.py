"""Whether an IP camera can be watched now.

Only IP cameras have this: the service reports whether Baby Zzz's Desktop is
relaying them. It reports nothing about a phone camera until a viewer joins it,
which would make the phone stream.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BabyZzzConfigEntry
from .coordinator import KIND_IP, BabyZzzCoordinator
from .entity import BabyZzzEntity, add_per_camera

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyZzzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data
    add_per_camera(
        entry,
        async_add_entities,
        lambda: [
            i for i, c in coordinator.data.cameras.items() if c["kind"] == KIND_IP
        ],
        lambda camera_id: OnlineSensor(coordinator, camera_id),
    )


class OnlineSensor(BabyZzzEntity, BinarySensorEntity):
    """Online while a relay streams the camera."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: BabyZzzCoordinator, camera_id: str) -> None:
        """Initialize."""
        super().__init__(coordinator, camera_id, "online")

    @property
    def is_on(self) -> bool:
        """Return whether the relay is online."""
        return bool(self.camera_data.get("relayOnline"))
