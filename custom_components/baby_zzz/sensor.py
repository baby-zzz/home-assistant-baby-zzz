"""When the camera's still picture was saved.

The picture is the last one the service has, also while the camera is off, so it can
be old. This tells how old.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import BabyZzzConfigEntry
from .coordinator import BabyZzzCoordinator
from .entity import BabyZzzEntity, add_per_camera

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BabyZzzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors, once the service tells the time."""
    coordinator = entry.runtime_data
    add_per_camera(
        entry,
        async_add_entities,
        lambda: [i for i, c in coordinator.data.cameras.items() if "previewAt" in c],
        lambda camera_id: PictureTimeSensor(coordinator, camera_id),
    )


class PictureTimeSensor(BabyZzzEntity, SensorEntity):
    """The time of the camera's still picture."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "picture_time"

    def __init__(self, coordinator: BabyZzzCoordinator, camera_id: str) -> None:
        """Initialize."""
        super().__init__(coordinator, camera_id, "picture_time")

    @property
    def native_value(self) -> datetime | None:
        """Return when the picture was saved, None without a picture."""
        return dt_util.parse_datetime(self.camera_data.get("previewAt") or "")
