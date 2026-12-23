"""The app's bounded PTZ commands and a diagnostic restart button."""

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity
from .ptz import PTZ_COMMANDS, ptz_available

COMMANDS = (
    ("moveUp", "Pan tilt up", "mdi:arrow-up"),
    ("moveDown", "Pan tilt down", "mdi:arrow-down"),
    ("moveLeft", "Pan left", "mdi:arrow-left"),
    ("moveRight", "Pan right", "mdi:arrow-right"),
    ("reboot", "Restart camera", "mdi:restart"),
)


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        QuboCommandButton(coordinator, key, spec)
        for key, device in coordinator.devices.items()
        for spec in COMMANDS
        if spec[0] in PTZ_COMMANDS
        or (
            isinstance(device.info.extra_data.get("handleName"), str)
            and device.info.extra_data["handleName"]
        )
    )


class QuboCommandButton(QuboEntity, ButtonEntity):
    def __init__(self, coordinator, device_id: str, spec: tuple) -> None:
        self.command, name, icon = spec
        super().__init__(coordinator, device_id, self.command)
        self._attr_name = name
        self._attr_icon = icon
        if self.command == "reboot":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_device_class = ButtonDeviceClass.RESTART
            self._attr_entity_registry_enabled_default = False

    @property
    def available(self) -> bool:
        if self.command in PTZ_COMMANDS:
            return super().available and ptz_available(
                self.coordinator.devices[self.device_id], self.camera_state
            )
        return super().available

    async def async_press(self) -> None:
        await self.coordinator.async_command(self.device_id, self.command)
