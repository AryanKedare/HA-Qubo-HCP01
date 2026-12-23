"""Read-only camera state and diagnostics; storage units remain as reported."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, SIGNAL_STRENGTH_DECIBELS_MILLIWATT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity, async_watch_reported_entities
from .state import number

SENSORS = (
    ("wifi_ssid", "Wi-Fi name", "wifiSettings", "SSIDName"),
    ("wifi_signal", "Wi-Fi signal", "wifiSettings", "signalStrength"),
    ("sd_status", "SD card status", "systemDiagnosis", "sdCardStatus"),
    ("sd_free", "SD available storage", "systemDiagnosis", "availableExternalStorage"),
    ("sd_total", "SD total storage", "systemDiagnosis", "totalExternalStorage"),
    ("night_mode", "Night vision state", "nightModeControl", "mpc_nightMode"),
    ("night_mode_legacy", "Night vision state", "nightModeControl", "nightMode"),
    ("image_rotation", "Image rotation state", "videoRotation", "rotation"),
    ("recording_trigger", "Recording trigger state", "recordingConfig", "triggerEventType"),
    ("notification_state", "Qubo notification state", "recordingNotification", "state"),
    ("ptz_position", "Pan tilt position", "panTiltControl", "horizontalVerticalPostion"),
)


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_watch_reported_entities(
        entry, async_add_entities,
        lambda: (
            QuboStateSensor(coordinator, key, spec)
            for key, state in coordinator.data.items()
            for spec in SENSORS
            if (spec[2], spec[3]) in state.attributes
            and not (spec[0] == "night_mode_legacy" and ("nightModeControl", "mpc_nightMode") in state.attributes)
        ),
    )
    if getattr(coordinator, "media", None) is not None:
        async_add_entities(
            QuboMediaSensor(coordinator, key, kind)
            for key in coordinator.devices
            for kind in ("status", "video", "snapshot")
        )


class QuboStateSensor(QuboEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device_id: str, spec: tuple) -> None:
        self.key, name, self.service, self.attribute = spec
        super().__init__(coordinator, device_id, self.key)
        self._attr_name = name
        if self.key == "wifi_signal":
            self._attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
            self._attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT

    @property
    def native_value(self):
        value = self.camera_state.get(self.service, self.attribute)
        if self.key == "wifi_signal":
            return number(value)
        if value is None or isinstance(value, (str, int, float)):
            return value
        return None


class QuboMediaSensor(QuboEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device_id: str, kind: str) -> None:
        super().__init__(coordinator, device_id, f"local_media_{kind}")
        self.kind = kind
        self._attr_name = {"status": "Local media status", "video": "Last saved clip", "snapshot": "Last saved snapshot"}[kind]
        if kind != "status":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP

    def _item(self):
        state = self.coordinator.media.state(self.device_id)
        return state.last_video if self.kind == "video" else state.last_snapshot

    @property
    def available(self) -> bool:
        media = self.coordinator.media
        return not media.closed and (self.kind == "status" or media.ready)

    @property
    def native_value(self):
        media = self.coordinator.media
        if self.kind == "status":
            return media.state(self.device_id).status if media.ready else media.storage_status
        item = self._item()
        return item.created_at if item is not None else None

    @property
    def extra_state_attributes(self):
        if self.kind == "status":
            return {"retention_days": 5}
        item = self._item()
        return {"media_content_id": self.coordinator.media.media_content_id(item)} if item is not None else None
