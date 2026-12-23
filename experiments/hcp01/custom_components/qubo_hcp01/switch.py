"""Settings switches use reported attributes and preserve their wire dialect."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity, async_watch_reported_entities
from .state import as_bool, boolean_value

# Motion tracking is hidden in the HCP01 app profile, so it starts disabled.
SETTINGS = (
    ("privacy", "Privacy mode", "cameraFunction", "state", True, True),
    ("recording_led", "Recording indicator", "recordingConfig", "LEDState", False, True),
    ("tracking", "Motion tracking", "motionTracking", "enabled", False, False),
)


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_watch_reported_entities(
        entry, async_add_entities,
        lambda: (
            QuboSettingSwitch(coordinator, device_id, spec)
            for device_id, state in coordinator.data.items()
            for spec in SETTINGS
            if (spec[2], spec[3]) in state.attributes
        ),
    )


class QuboSettingSwitch(QuboEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, device_id: str, spec: tuple) -> None:
        key, name, self.service, self.attribute, self.invert, enabled = spec
        super().__init__(coordinator, device_id, key)
        self._attr_name = name
        self._attr_entity_registry_enabled_default = enabled

    @property
    def is_on(self) -> bool | None:
        value = as_bool(self.camera_state.get(self.service, self.attribute))
        return (not value if self.invert else value) if value is not None else None

    async def _async_set(self, enabled: bool) -> None:
        try:
            current = self.camera_state.get(self.service, self.attribute)
            if self.service == "cameraFunction" and self.attribute == "state":
                if as_bool(current) is None:
                    raise ValueError("The camera has not reported its privacy state")
                value = "disable" if enabled else "enable"
            else:
                value = boolean_value(current, not enabled if self.invert else enabled)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await self.coordinator.async_write(self.device_id, self.service, self.attribute, value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)
