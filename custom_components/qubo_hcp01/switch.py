"""Settings switches use reported attributes and preserve their wire dialect."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity, async_watch_reported_entities
from .state import as_bool, boolean_value

SETTINGS = (
    ("privacy", "Privacy mode", "cameraFunction", "state", True, True),
    ("recording_led", "Recording indicator", "recordingConfig", "LEDState", False, True),
    ("tracking", "Motion tracking", "motionTracking", "enabled", False, True),
    ("intruder_alarm", "Intruder alarm", "intruderAlarmControl", "intruderAlarm", False, True),
)
DETECTION_MODES = ("motionDetected", "personDetected", "NoRecording")


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_watch_reported_entities(
        entry, async_add_entities,
        lambda: [
            QuboSettingSwitch(coordinator, device_id, spec)
            for device_id, state in coordinator.data.items()
            for spec in SETTINGS
            if (spec[2], spec[3]) in state.attributes
        ] + [
            QuboDetectionModeSwitch(coordinator, device_id, mode, name)
            for device_id, state in coordinator.data.items()
            if ("recordingConfig", "triggerEventType") in state.attributes
            for mode, name in [("personDetected", "Person detection"), ("motionDetected", "Motion detection")]
        ],
    )
    if getattr(coordinator, "media", None) is not None:
        async_add_entities(QuboLocalRecordingSwitch(coordinator, key) for key in coordinator.devices)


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
            elif self.service == "motionTracking":
                if as_bool(current) is None:
                    raise ValueError("The camera has not reported its tracking state")
                value = "true" if enabled else "false"
            elif self.service in ("intruderAlarmControl", "recordingConfig"):
                if as_bool(current) is None:
                    raise ValueError("The camera has not reported this setting")
                value = "enable" if enabled else "disable"
            else:
                value = boolean_value(current, not enabled if self.invert else enabled)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await self.coordinator.async_write(self.device_id, self.service, self.attribute, value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)


class QuboDetectionModeSwitch(QuboEntity, SwitchEntity):
    """HCP01 has one trigger mode; preserve the other mode on an off no-op."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, device_id: str, mode: str, name: str) -> None:
        super().__init__(coordinator, device_id, f"detection_{mode}")
        self.mode = mode
        self._attr_name = name

    @property
    def is_on(self) -> bool | None:
        value = self.camera_state.get("recordingConfig", "triggerEventType")
        return value == self.mode if value in DETECTION_MODES else None

    async def async_turn_on(self, **kwargs) -> None:
        if self.is_on is None:
            raise HomeAssistantError("The camera has not reported a supported detection mode")
        await self.coordinator.async_write(self.device_id, "recordingConfig", "triggerEventType", self.mode)

    async def async_turn_off(self, **kwargs) -> None:
        if self.is_on is None:
            raise HomeAssistantError("The camera has not reported a supported detection mode")
        if self.is_on:
            await self.coordinator.async_write(self.device_id, "recordingConfig", "triggerEventType", "NoRecording")


class QuboLocalRecordingSwitch(QuboEntity, SwitchEntity):
    """Keep local recording independent of the camera's detection mode."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Save detection clips"
    _attr_icon = "mdi:video-check"

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "save_detection_clips")

    @property
    def is_on(self) -> bool:
        return self.coordinator.media.enabled_for(self.device_id)

    @property
    def available(self) -> bool:
        return not self.coordinator.media.closed

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.media.async_set_enabled(self.device_id, True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.media.async_set_enabled(self.device_id, False)
