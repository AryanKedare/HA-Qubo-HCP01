"""Motion and person events, with startup replay and duplicate suppression."""

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(QuboDetectionEvent(coordinator, key) for key in coordinator.devices)


class QuboDetectionEvent(QuboEntity, EventEntity):
    _attr_name = "Detection"
    _attr_event_types = ["motion", "person"]
    _attr_icon = "mdi:motion-sensor"
    _attr_device_class = EventDeviceClass.MOTION

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "detection")
        self._seen: set[tuple[str, str, str]] = set()

    @property
    def available(self) -> bool:
        listener = getattr(self.coordinator, "detection_listener", None)
        return bool(
            (listener is not None and listener.available)
            or self.coordinator.events_available.get(self.device_id, False)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        for event in self.camera_state.detections:
            if event.identity not in self._seen:
                self._seen.add(event.identity)
                self._trigger_event(event.kind, {"reported_at": event.reported_at.isoformat()})
                # Each timestamp change must reach HA so a poll containing
                # multiple detections can run every matching automation.
                self.async_write_ha_state()
        if len(self._seen) > 2048:
            self._seen = {event.identity for event in self.camera_state.detections}
        super()._handle_coordinator_update()
