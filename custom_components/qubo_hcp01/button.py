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
            device.unit_id and device.entity_id and device.device_id
        )
    )
    if getattr(coordinator, "media", None) is not None:
        async_add_entities(
            QuboMediaButton(coordinator, key, action)
            for key in coordinator.devices
            for action in ("record", "capture")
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
            self._attr_entity_registry_enabled_default = True

    @property
    def available(self) -> bool:
        if self.command in PTZ_COMMANDS:
            return super().available and ptz_available(
                self.coordinator.devices[self.device_id], self.camera_state
            )
        return super().available

    async def async_press(self) -> None:
        await self.coordinator.async_command(self.device_id, self.command)


class QuboMediaButton(QuboEntity, ButtonEntity):
    def __init__(self, coordinator, device_id: str, action: str) -> None:
        super().__init__(coordinator, device_id, f"local_{action}")
        self.action = action
        self._attr_name = "Record clip" if action == "record" else "Capture snapshot"
        self._attr_icon = "mdi:record-rec" if action == "record" else "mdi:camera"

    @property
    def available(self) -> bool:
        media = self.coordinator.media
        return super().available and media.ready and (self.action != "record" or not media.state(self.device_id).recording)

    async def async_press(self) -> None:
        if self.action == "capture":
            await self.coordinator.media.async_capture(self.device_id)
        else:
            self.coordinator.media.start_recording(self.device_id)
