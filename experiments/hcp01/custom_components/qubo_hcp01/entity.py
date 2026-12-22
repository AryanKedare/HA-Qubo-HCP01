"""Shared entity identity and availability."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import QuboCoordinator
from .state import CameraState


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
