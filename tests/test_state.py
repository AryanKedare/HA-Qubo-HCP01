"""Exercise schema boundaries and the app's event semantics."""

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest
from qubopy.client import QuboClient
from qubopy.models import DeviceShadow

from custom_components.qubo_hcp01.state import (
    DetectionTracker,
    as_bool,
    boolean_value,
    event_timestamp,
    parse_detection,
    parse_shadow,
)


def shadow(attributes):
    raw = {"services": [{"service": name, "attributes": attrs} for name, attrs in attributes.items()]}
    return QuboClient._parse_shadow_payload("cam", raw)


def test_real_client_shadow_parser_retains_hcp01_attribute_names_and_false_zero():
    result = parse_shadow(shadow({
        "cameraFunction": {"state": {"value": "disable"}},
        "nightModeControl": {"mpc_nightMode": {"value": "auto"}},
        "systemDiagnosis": {"availableExternalStorage": {"value": 0}},
        "motionTracking": {"enabled": {"value": False}},
    }))
    assert result.get("cameraFunction", "state") == "disable"
    assert result.get("nightModeControl", "mpc_nightMode") == "auto"
    assert result.get("systemDiagnosis", "availableExternalStorage") == 0
    assert result.get("motionTracking", "enabled") is False
    assert result.get("missing", "field") is None


def test_runtime_enum_options_require_an_explicit_declaration():
    meta = {"value": "auto", "type": {"name": "enum", "values": [
        {"attributeValue": "auto"}, {"attributeValue": "night"}, {"attributeValue": "day"}
    ]}}
    result = parse_shadow(shadow({"nightModeControl": {"mpc_nightMode": meta}}))
    assert result.options("nightModeControl", "mpc_nightMode") == ("auto", "night", "day")
    undeclared = parse_shadow(shadow({"videoRotation": {"rotation": {"value": "0"}}}))
    assert undeclared.options("videoRotation", "rotation") == ()


@pytest.mark.parametrize("value", [None, "unknown", "", 42, {}, []])
def test_unknown_is_not_false(value):
    assert as_bool(value) is None


@pytest.mark.parametrize("current,on,off", [
    ("enable", "enable", "disable"), ("false", "true", "false"),
    (False, "true", "false"), (0, "1", "0"),
])
def test_boolean_wire_dialect(current, on, off):
    assert boolean_value(current, True) == on
    assert boolean_value(current, False) == off


def test_legacy_normalized_boolean_preserves_camera_off():
    state = parse_shadow(DeviceShadow(device_uuid="cam", reported={"camera_enabled": False}))
    assert state.get("cameraFunction", "state") == "disable"


def test_empty_or_malformed_shadow_is_unavailable():
    assert parse_shadow(DeviceShadow()).available is False
    assert parse_shadow(QuboClient._parse_shadow_payload("cam", [])).available is False


def make_event(timestamp, cause="MOTION_DETECTED", record="start", device="cam"):
    return {
        "deviceUUID": device, "serviceName": "recordingControl", "timestamp": timestamp,
        "eventJSON": json.dumps({"stateChanged": {"cause": cause, "record": record}}),
    }


def test_record_stop_is_not_a_positive_motion_event():
    now = datetime.now(timezone.utc).isoformat()
    assert parse_detection(make_event(now, record="stop"), "cam") is None
    assert parse_detection(make_event(now, device="another"), "cam") is None
    assert parse_detection({"deviceUUID": "cam", "eventType": "MOTION_DETECTED"}, "cam") is None
    assert parse_detection(make_event(now, cause="PERSON_DETECTED"), "cam").kind == "person"


def test_history_is_not_replayed_and_same_event_is_deduplicated():
    tracker = DetectionTracker()
    now = datetime.now(timezone.utc)
    tracker._watermark = now - timedelta(seconds=2)
    first = make_event((now - timedelta(minutes=1)).isoformat())
    assert tracker.consume([first], "cam") == ()
    fresh = make_event(now.isoformat(), cause="PERSON_DETECTED")
    events = tracker.consume([fresh, first, fresh], "cam")
    assert len(events) == 1 and events[0].kind == "person"
    assert tracker.consume([first, fresh], "cam") == ()
    future = make_event((now + timedelta(days=1)).isoformat())
    assert tracker.consume([future], "cam") == ()


def native_event(when, cause="PERSON_DETECTED", record="start", device="cam", nested=False):
    changed = {"cause": cause, "record": record}
    return {"deviceUUID": device, "timestamp": when, "services": {
        "recordingControl": {"instanceId": "0", "events": {
            "stateChanged": {"parameters": changed} if nested else changed,
        }},
    }}


@pytest.mark.parametrize("nested", [False, True])
def test_native_history_service_rows_decode_and_share_mqtt_identity(nested):
    now = datetime.now(timezone.utc).isoformat()
    event = parse_detection(native_event(now, nested=nested), "cam")
    assert event.kind == "person"
    assert event.identity == parse_detection(make_event(now, cause="PERSON_DETECTED"), "cam").identity
    assert parse_detection(native_event(now, record="stop", nested=nested), "cam") is None
    assert parse_detection(native_event(now, device="other", nested=nested), "cam") is None
    assert parse_detection(native_event(now, cause="STREAM_STARTED", nested=nested), "cam") is None


def test_first_history_poll_delivers_new_events_without_replaying_pre_startup_rows():
    now = datetime.now(timezone.utc)
    tracker = DetectionTracker()
    tracker._watermark = now - timedelta(seconds=5)
    old = native_event((now - timedelta(minutes=2)).isoformat())
    fresh = native_event(now.isoformat())
    events = tracker.consume([old, fresh], "cam")
    assert len(events) == 1 and events[0].kind == "person"
    assert tracker.consume([old, fresh], "cam") == ()
    assert tracker.consume_live(events[0]) == ()


@pytest.mark.parametrize("bad", [None, "not-a-date", "2026-01-01T10:00:00", -3, float("nan"), True])
def test_invalid_event_timestamp_is_ignored(bad):
    assert event_timestamp(bad) is None


def test_epoch_millisecond_interpretation_is_explicit_and_equivalent():
    assert event_timestamp(1_700_000_000_000) == event_timestamp(1_700_000_000)
