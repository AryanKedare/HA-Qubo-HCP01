"""Shared entity identity and availability."""

from collections.abc import Callable, Iterable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import QuboCoordinator
from .state import CameraState


@callback
def async_watch_reported_entities(
    entry: ConfigEntry[QuboCoordinator],
    async_add_entities: AddEntitiesCallback,
    discover: Callable[[], Iterable["QuboEntity"]],
) -> None:
    """Add capabilities that arrive in later shadows without a reload."""
    known: set[str] = set()

    @callback
    def async_discover() -> None:
        additions: list[QuboEntity] = []
        for entity in discover():
            if entity.unique_id is not None and entity.unique_id not in known:
                known.add(entity.unique_id)
                additions.append(entity)
        if additions:
            async_add_entities(additions)

    async_discover()
    entry.async_on_unload(entry.runtime_data.async_add_listener(async_discover))


class QuboEntity(CoordinatorEntity[QuboCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: QuboCoordinator, device_id: str, key: str) -> None:
        super().__init__(coordinator, context=(device_id, key))
        self.device_id = device_id
        device = coordinator.devices[device_id]
        self._attr_unique_id = f"{device_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="Qubo",
            model=device.model,
            name=device.name,
        )

    @property
    def camera_state(self) -> CameraState:
        return self.coordinator.data[self.device_id]

    @property
    def available(self) -> bool:
        return super().available and self.camera_state.available
