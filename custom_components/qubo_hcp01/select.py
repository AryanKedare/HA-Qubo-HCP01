"""Only offer selectors when the service reports an explicit option list."""

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity, async_watch_reported_entities

SETTINGS = (
    ("night_vision", "Night vision", "nightModeControl", "mpc_nightMode"),
    ("night_vision_legacy", "Night vision", "nightModeControl", "nightMode"),
    ("rotation", "Image rotation", "videoRotation", "rotation"),
    ("recording_trigger", "Recording trigger", "recordingConfig", "triggerEventType"),
    ("notifications", "Qubo notifications", "recordingNotification", "state"),
)


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_watch_reported_entities(
        entry, async_add_entities,
        lambda: (
            QuboSettingSelect(coordinator, device_id, spec)
            for device_id, state in coordinator.data.items()
            for spec in SETTINGS
            if state.options(spec[2], spec[3])
            and not (spec[0] == "night_vision_legacy" and state.options("nightModeControl", "mpc_nightMode"))
        ),
    )


class QuboSettingSelect(QuboEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, device_id: str, spec: tuple) -> None:
        key, name, self.service, self.attribute = spec
        super().__init__(coordinator, device_id, key)
        self._attr_name = name

    @property
    def options(self) -> list[str]:
        return list(self.camera_state.options(self.service, self.attribute))

    @property
    def current_option(self) -> str | None:
        value = self.camera_state.get(self.service, self.attribute)
        return str(value) if value is not None and str(value) in self.options else None

    async def async_select_option(self, option: str) -> None:
        if option not in self.options:
            raise HomeAssistantError("The camera has not declared this option")
        await self.coordinator.async_write(self.device_id, self.service, self.attribute, option)
