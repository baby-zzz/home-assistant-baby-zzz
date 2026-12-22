"""The device of a camera."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import BabyZzzConfigEntry
from .const import DOMAIN, NAME
from .coordinator import KIND_IP, BabyZzzCoordinator


class BabyZzzEntity(CoordinatorEntity[BabyZzzCoordinator]):
    """An entity of one camera."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: BabyZzzCoordinator, camera_id: str, key: str
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)
        self.camera_id = camera_id
        self._attr_unique_id = f"{camera_id}_{key}"
        camera = coordinator.data.cameras[camera_id]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, camera_id)},
            name=camera["name"],
            manufacturer=NAME,
            model="IP camera" if camera["kind"] == KIND_IP else "Phone camera",
        )

    @property
    def camera_data(self) -> dict[str, Any]:
        """Return the camera as the API describes it."""
        return self.coordinator.data.cameras.get(self.camera_id, {})

    @property
    def available(self) -> bool:
        """Return whether the camera still exists and the service answers."""
        return super().available and bool(self.camera_data)


def add_per_camera(
    entry: BabyZzzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    ids: Callable[[], Iterable[str]],
    create: Callable[[str], Entity],
) -> None:
    """Add one entity per id now, and for cameras that appear later."""
    known: set[str] = set()

    @callback
    def add() -> None:
        # A deleted camera's entity stays, unavailable, until its device is removed.
        new = set(ids()) - known
        known.update(new)
        if new:
            async_add_entities(create(camera_id) for camera_id in new)

    add()
    entry.async_on_unload(entry.runtime_data.async_add_listener(add))
