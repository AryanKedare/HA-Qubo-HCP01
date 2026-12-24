"""Pure state decoding. No network, command inference, or credential export."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import re
from typing import Any


def supported_model(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"HCP01[A-Z]?", value.strip().upper()) is not None


@dataclass(frozen=True)
class Attribute:
    value: Any
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class CameraState:
    attributes: dict[tuple[str, str], Attribute] = field(default_factory=dict)
    available: bool = True
    detections: tuple[Detection, ...] = ()

    def get(self, service: str, attribute: str) -> Any:
        item = self.attributes.get((service, attribute))
        return item.value if item else None

    def options(self, service: str, attribute: str) -> tuple[str, ...]:
        item = self.attributes.get((service, attribute))
        return item.options if item else ()


@dataclass(frozen=True)
class Detection:
    kind: str
    reported_at: datetime
    identity: tuple[str, str, str]


def declared_options(meta: Any) -> tuple[str, ...]:
    """Accept only an explicit EnumType.values declaration, never guess enums."""
    if not isinstance(meta, dict):
        return ()
    enum_type = meta.get("type")
    if not isinstance(enum_type, dict) or enum_type.get("name") != "enum":
        return ()
    values = enum_type.get("values")
    if not isinstance(values, list):
        return ()
    result: list[str] = []
    for item in values:
        value = item.get("attributeValue") if isinstance(item, dict) else None
        if not isinstance(value, str) or not value:
            return ()
        if value not in result:
            result.append(value)
    return tuple(result) if len(result) > 1 else ()


def parse_shadow(shadow: Any) -> CameraState:
    """Preserve service/attribute pairs and distinguish missing from false/zero."""
    attributes: dict[tuple[str, str], Attribute] = {}
    raw = getattr(shadow, "raw", {})
    reported = getattr(shadow, "reported", {})
    if not isinstance(raw, dict):
        raw = {}
    if isinstance(reported, dict):
        for service, values in reported.items():
            if isinstance(values, dict):
                for name, value in values.items():
                    attributes[(service, name)] = Attribute(value)
        # These are the documented normalized aliases returned by qubopy.
        aliases = {
            "night_mode": ("nightModeControl", "nightMode"),
            "ptz_position": ("panTiltControl", "horizontalVerticalPostion"),
            "signal_strength": ("wifiSettings", "signalStrength"),
            "sd_card_status": ("systemDiagnosis", "sdCardStatus"),
            "sd_available_storage": ("systemDiagnosis", "availableExternalStorage"),
            "sd_total_storage": ("systemDiagnosis", "totalExternalStorage"),
        }
        for alias, pair in aliases.items():
            if alias in reported:
                attributes.setdefault(pair, Attribute(reported[alias]))
        enabled = as_bool(reported.get("camera_enabled"))
        if enabled is not None:
            attributes.setdefault(("cameraFunction", "state"), Attribute("enable" if enabled else "disable"))
    services = raw.get("services")
    if isinstance(services, list):
        for service in services:
            if not isinstance(service, dict):
                continue
            name = service.get("service") or service.get("serviceName")
            values = service.get("attributes")
            if not isinstance(name, str) or not isinstance(values, dict):
                continue
            for key, meta in values.items():
                if isinstance(meta, dict):
                    if "value" in meta:
                        value = meta["value"]
                    elif "attributeValue" in meta:
                        value = meta["attributeValue"]
                    else:
                        continue
                else:
                    value = meta
                attributes[(name, key)] = Attribute(value, declared_options(meta))
    return CameraState(attributes=attributes, available=bool(attributes))


def as_bool(value: Any) -> bool | None:
    """Return unknown for unrecognized values instead of reporting false."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("true", "enable", "enabled", "on", "1"):
            return True
        if value in ("false", "disable", "disabled", "off", "0"):
            return False
    return None


def boolean_value(current: Any, enabled: bool) -> str:
    """Retain the reported wire dialect for configuration booleans."""
    if isinstance(current, bool):
        return "true" if enabled else "false"
    if isinstance(current, str):
        pairs = (("enable", "disable"), ("enabled", "disabled"), ("true", "false"), ("on", "off"), ("1", "0"))
        for on, off in pairs:
            if current.strip().lower() in (on, off):
                return on if enabled else off
    if isinstance(current, (int, float)) and current in (0, 1):
        return "1" if enabled else "0"
    raise ValueError("The camera has not reported a recognized boolean value")


def number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def event_timestamp(value: Any) -> datetime | None:
    """Accept epoch seconds/milliseconds or timezone-aware ISO times."""
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return result.astimezone(timezone.utc) if result.tzinfo else None
        except ValueError:
            pass
    numeric = number(value)
    if numeric is None or numeric <= 0:
        return None
    if numeric >= 100_000_000_000:
        numeric /= 1000
    try:
        return datetime.fromtimestamp(numeric, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def parse_detection(record: Any, device_id: str) -> Detection | None:
    """Decode native service-event rows and the app's flattened RawEvent."""
    if not isinstance(record, dict) or record.get("deviceUUID") != device_id:
        return None
    if isinstance(services := record.get("services"), dict):
        recording = services.get("recordingControl")
        if not isinstance(recording, dict):
            return None
        payload = recording.get("events")
    else:
        if record.get("serviceName") != "recordingControl":
            return None
        payload = record.get("eventJSON")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            return None
    if not isinstance(payload, dict) or not isinstance(payload.get("stateChanged"), dict):
        return None
    return _detection_from_parameters(device_id, record.get("timestamp"), payload["stateChanged"])


def parse_mqtt_detection(event: Any, device_id: str) -> Detection | None:
    """Decode qubopy's normalized recordingControl/stateChanged telemetry.

    HCP01's packaged trigger definitions declare the same cause values as the
    REST RawEvent history. Other services/events are deliberately not inferred.
    """
    if (
        getattr(event, "device_uuid", None) != device_id
        or getattr(event, "service", None) != "recordingControl"
        or getattr(event, "event_name", None) != "stateChanged"
    ):
        return None
    parameters = getattr(event, "parameters", None)
    if not isinstance(parameters, dict):
        return None
    return _detection_from_parameters(device_id, getattr(event, "timestamp", None), parameters)


def _detection_from_parameters(device_id: str, timestamp_value: Any, changed: dict[str, Any]) -> Detection | None:
    if isinstance(parameters := changed.get("parameters"), dict):
        changed = parameters
    if str(changed.get("record", "")).strip().lower() == "stop":
        return None
    cause = changed.get("cause")
    if not isinstance(cause, str):
        return None
    kind = "person" if "person" in cause.lower() else "motion" if "motion" in cause.lower() else None
    timestamp = event_timestamp(timestamp_value)
    if kind is None or timestamp is None:
        return None
    return Detection(kind, timestamp, (device_id, timestamp.isoformat(), cause.casefold()))


class DetectionTracker:
    """Share deduplication between REST history and live MQTT telemetry.

    Events newer than this tracker's startup can fire immediately, including
    those in the first REST response. Older startup history is never replayed.
    A bounded identity window permits out-of-order delivery without replays.
    """

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str, str], datetime] = {}
        self._watermark = datetime.now(timezone.utc)

    def consume(self, records: list[Any], device_id: str) -> tuple[Detection, ...]:
        candidates = [event for record in records if (event := parse_detection(record, device_id))]
        return self._consume(candidates, emit=True)

    def consume_live(self, event: Detection) -> tuple[Detection, ...]:
        """Emit a fresh push without treating the first push as REST history."""
        return self._consume([event], emit=True)

    def _consume(self, candidates: list[Detection], *, emit: bool) -> tuple[Detection, ...]:
        now = datetime.now(timezone.utc)
        result: list[Detection] = []
        for event in sorted(candidates, key=lambda event: event.reported_at):
            if event.reported_at > now or event.reported_at <= self._watermark:
                continue
            if event.identity in self._seen:
                continue
            self._seen[event.identity] = event.reported_at
            if emit:
                result.append(event)
        if len(self._seen) > 2048:
            # Move the floor only when trimming the dedup window, so a delayed
            # person event can follow a newer motion event. Discarded history
            # remains below the floor and cannot replay after eviction.
            self._watermark = sorted(self._seen.values())[-1024]
            self._seen = {
                identity: timestamp for identity, timestamp in self._seen.items()
                if timestamp > self._watermark
            }
        return tuple(result)
