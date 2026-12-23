"""Exercise live person delivery, shared history deduplication and unload."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from qubopy import QuboMqttEvent
from qubopy.exceptions import QuboConnectionError
from homeassistant.components.event import EventDeviceClass

from custom_components.qubo_hcp01 import detections
from custom_components.qubo_hcp01.event import QuboDetectionEvent
from custom_components.qubo_hcp01.state import CameraState, DetectionTracker, parse_mqtt_detection


def mqtt_event(*, when=None, cause="PERSON_DETECTED", record="start", unit="unit", device="cam"):
    return QuboMqttEvent(
        topic=f"/monitor/{unit}/{device}/recordingControl", unit_uuid=unit,
        device_uuid=device, service="recordingControl", event_name="stateChanged",
        parameters={"record": record, "cause": cause},
        timestamp=int((when or datetime.now(timezone.utc)).timestamp() * 1000),
    )


def adapter():
    tracker = DetectionTracker()
    floor = datetime.now(timezone.utc) - timedelta(minutes=1)
    tracker._watermark = floor
    updated = Mock()
    listener = detections.QuboDetectionListener(
        SimpleNamespace(), {"cam": "unit"}, {"cam": tracker}, updated, AsyncMock(),
    )
    listener._accept_after = floor
    return listener, tracker, updated


def test_fresh_selected_person_push_is_delivered_once_with_no_startup_baseline():
    listener, tracker, updated = adapter()
    event = mqtt_event()
    listener._handle_event(event)
    listener._handle_event(event)
    assert updated.call_count == 1
    assert updated.call_args.args[0] == "cam"
    assert updated.call_args.args[1][0].kind == "person"
    # First REST history seeds history, and cannot replay the same live event.
    history = [{
        "deviceUUID": "cam", "serviceName": "recordingControl", "timestamp": event.timestamp,
        "eventJSON": {"stateChanged": event.parameters},
    }]
    assert tracker.consume(history, "cam") == ()
    assert tracker.consume(history, "cam") == ()


@pytest.mark.parametrize("event", [
    mqtt_event(unit="other"), mqtt_event(device="other"),
    mqtt_event(record="stop"), mqtt_event(cause="COMMAND"),
    mqtt_event(when=datetime.now(timezone.utc) - timedelta(hours=1)),
    mqtt_event(when=datetime.now(timezone.utc) + timedelta(hours=1)),
])
def test_other_devices_history_and_non_detection_pushes_are_ignored(event):
    listener, _, updated = adapter()
    listener._handle_event(event)
    updated.assert_not_called()


def test_missing_timestamp_or_control_topic_cannot_trigger_notification():
    listener, _, updated = adapter()
    event = mqtt_event()
    event.timestamp = None
    assert parse_mqtt_detection(event, "cam") is None
    listener._handle_event(event)
    event = mqtt_event()
    event.topic = "/control/unit/cam/recordingControl"
    listener._handle_event(event)
    updated.assert_not_called()


async def wait_until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(wait(), 2)


async def test_failed_connection_retries_and_closes_without_exposing_response(monkeypatch, caplog):
    first = SimpleNamespace(
        add_event_listener=Mock(return_value=Mock()),
        start=AsyncMock(side_effect=QuboConnectionError("private-example-token")),
        stop=AsyncMock(), subscribed=False, is_running=False,
    )
    second = SimpleNamespace(
        add_event_listener=Mock(return_value=Mock()), start=AsyncMock(),
        wait_subscribed=AsyncMock(return_value=True), stop=AsyncMock(),
        subscribed=True, is_running=True,
    )
    factory = Mock(side_effect=[first, second])
    monkeypatch.setattr(detections, "QuboMqttListener", factory)
    monkeypatch.setattr(detections, "_RETRY_INITIAL", 0.001)
    listener, _, updated = adapter()
    try:
        await asyncio.wait_for(listener.async_start(), 0.1)
        await wait_until(lambda: listener.available)
        assert listener.status == "connected"
        first.stop.assert_awaited_once()
        assert "private-example-token" not in caplog.text
        assert factory.call_args.kwargs["unit_uuids"] == ["unit"]
        second.add_event_listener.assert_called_once_with(listener._handle_event, service="recordingControl")
        # Availability transitions are delivered even before a new detection.
        assert updated.call_args.args == ("cam", ())
    finally:
        await listener.async_close()
    second.stop.assert_awaited_once()
    assert listener.status == "stopped" and not listener.available


async def test_unload_cancels_pending_connect_and_stops_socket(monkeypatch):
    started = asyncio.Event()
    async def connect(**kwargs):
        started.set()
        await asyncio.Event().wait()
    socket = SimpleNamespace(
        add_event_listener=Mock(return_value=Mock()), start=connect,
        stop=AsyncMock(), subscribed=False, is_running=False,
    )
    monkeypatch.setattr(detections, "QuboMqttListener", Mock(return_value=socket))
    listener, _, _ = adapter()
    await asyncio.wait_for(listener.async_start(), 0.1)
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.wait_for(listener.async_close(), 1)
    socket.stop.assert_awaited_once()
    assert listener._task is None


def test_event_entity_delivers_each_detection_even_when_shadow_read_failed():
    first = parse_mqtt_detection(mqtt_event(cause="PERSON_DETECTED"), "cam")
    second = parse_mqtt_detection(mqtt_event(cause="MOTION_DETECTED"), "cam")
    coordinator = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState(available=False, detections=(first, second))},
        last_update_success=False, events_available={},
        detection_listener=SimpleNamespace(available=True),
    )
    entity = QuboDetectionEvent(coordinator, "cam")
    writes = []
    entity.async_write_ha_state = lambda: writes.append((entity.state, entity.state_attributes["event_type"]))
    assert entity.available
    assert entity.device_class is EventDeviceClass.MOTION
    entity._handle_coordinator_update()
    assert [kind for _, kind in writes[:2]] == ["person", "motion"]
    assert writes[0][0] != writes[1][0]
    writes.clear()
    entity._handle_coordinator_update()
    # Ordinary availability write remains; neither event is emitted again.
    assert len(writes) == 1
    coordinator.detection_listener.available = False
    assert not entity.available
