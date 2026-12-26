"""Check real client envelopes and HA-facing command behavior offline."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import asyncio

import pytest
from qubopy.devices.camera import QuboCamera
from qubopy.models import DeviceModelInfo, DeviceShadow, LiveStreamUrl
from homeassistant.exceptions import HomeAssistantError

from custom_components.qubo_hcp01.coordinator import QuboCoordinator
from custom_components.qubo_hcp01.api import async_reboot_camera, async_write_attribute
from custom_components.qubo_hcp01.state import Attribute, CameraState
from custom_components.qubo_hcp01.switch import QuboDetectionModeSwitch, QuboSettingSwitch, SETTINGS
from custom_components.qubo_hcp01.sensor import QuboStateSensor, SENSORS
from custom_components.qubo_hcp01.select import async_setup_entry as setup_selects


def camera(client):
    return QuboCamera(DeviceModelInfo(
        uuid="cam", name="Test", model="HCP01", unit_uuid="unit", entity_uuid="entity",
        extra_data={"handleName": "camera-handle"},
    ), client)


async def test_real_client_ptz_envelope_matches_android_resource():
    client = SimpleNamespace(send_command=AsyncMock(return_value={}))
    dev = camera(client)
    await dev.send_service_command("panTiltControl", "moveLeft", handle_name="camera-handle")
    client.send_command.assert_awaited_once_with(
        unit_uuid="unit", entity_uuid="entity", device_uuid="cam",
        command={"devices": {
            "handleName": "camera-handle", "deviceUUID": "cam",
            "services": {"panTiltControl": {"commands": {
                "moveLeft": {"parameters": {}, "instanceId": 0}
            }}},
        }},
    )


@pytest.mark.parametrize("value", ["disable", "enable"])
async def test_privacy_uses_native_flat_attribute_envelope(value):
    client = SimpleNamespace(request=AsyncMock(return_value={}), sp_id="sp")
    dev = camera(client)
    await async_write_attribute(client, dev, "cameraFunction", "state", value)
    client.request.assert_awaited_once_with(
        "PUT", "/unit-entity-management/api/v1/sp/sp/units/unit/entities/entity/devices/cam/shadow/attribute",
        json_data={"serviceName": "cameraFunction", "attributeName": "state", "attributeValue": value, "instanceId": 0},
    )


async def test_generic_setting_uses_current_dashboard_flat_attribute_envelope():
    client = SimpleNamespace(request=AsyncMock(return_value={}), sp_id="sp")
    await async_write_attribute(client, camera(client), "recordingConfig", "LEDState", "disable")
    client.request.assert_awaited_once_with(
        "PUT", "/unit-entity-management/api/v1/sp/sp/units/unit/entities/entity/devices/cam/shadow/attribute",
        json_data={"serviceName": "recordingConfig", "attributeName": "LEDState", "attributeValue": "disable", "instanceId": 0},
    )


async def test_privacy_switch_inverts_camera_enabled_state():
    co = SimpleNamespace(
        devices={"cam": camera(None)},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})},
        async_write=AsyncMock(),
    )
    entity = QuboSettingSwitch(co, "cam", SETTINGS[0])
    assert entity.is_on is False
    await entity.async_turn_on()
    co.async_write.assert_awaited_once_with("cam", "cameraFunction", "state", "disable")
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("disable")})
    assert entity.is_on is True


@pytest.mark.parametrize("key,current,on,off", [
    ("tracking", False, "true", "false"),
    ("recording_led", "enable", "enable", "disable"),
    ("intruder_alarm", "disable", "enable", "disable"),
])
async def test_dashboard_switches_use_app_values(key, current, on, off):
    spec = next(spec for spec in SETTINGS if spec[0] == key)
    co = SimpleNamespace(devices={"cam": camera(None)},
        data={"cam": CameraState({(spec[2], spec[3]): Attribute(current)})}, async_write=AsyncMock())
    entity = QuboSettingSwitch(co, "cam", spec)
    assert entity.entity_registry_enabled_default
    await entity.async_turn_on()
    assert co.async_write.await_args.args == ("cam", spec[2], spec[3], on)
    await entity.async_turn_off()
    assert co.async_write.await_args.args == ("cam", spec[2], spec[3], off)
    co.data["cam"] = CameraState({(spec[2], spec[3]): Attribute(None)})
    assert entity.is_on is None
    with pytest.raises(HomeAssistantError, match="not reported"):
        await entity.async_turn_on()
    assert co.async_write.await_count == 2


async def test_detection_toggles_preserve_single_mode_and_off_noop():
    co = SimpleNamespace(devices={"cam": camera(None)}, async_write=AsyncMock(),
        data={"cam": CameraState({("recordingConfig", "triggerEventType"): Attribute("motionDetected")})})
    person = QuboDetectionModeSwitch(co, "cam", "personDetected", "Person detection")
    motion = QuboDetectionModeSwitch(co, "cam", "motionDetected", "Motion detection")
    assert not person.is_on and motion.is_on
    await person.async_turn_off()
    co.async_write.assert_not_awaited()
    await person.async_turn_on()
    co.async_write.assert_awaited_once_with("cam", "recordingConfig", "triggerEventType", "personDetected")
    # Reported confirmation, rather than an optimistic toggle, determines state.
    assert not person.is_on and motion.is_on
    co.data["cam"] = CameraState({("recordingConfig", "triggerEventType"): Attribute("personDetected")})
    assert person.is_on and not motion.is_on
    await person.async_turn_off()
    assert co.async_write.await_args.args == ("cam", "recordingConfig", "triggerEventType", "NoRecording")
    co.data["cam"] = CameraState({("recordingConfig", "triggerEventType"): Attribute("unrecognized")})
    assert person.is_on is None
    with pytest.raises(HomeAssistantError, match="supported detection mode"):
        await person.async_turn_on()


async def test_reboot_matches_cloud_ui_without_handle():
    client = SimpleNamespace(request=AsyncMock(), sp_id="sp")
    dev = QuboCamera(DeviceModelInfo(uuid="cam", model="HCP01", unit_uuid="unit", entity_uuid="entity"), client)
    await async_reboot_camera(client, dev)
    client.request.assert_awaited_once_with(
        "PUT", "/unit-entity-management/api/v1/sp/sp/units/unit/entities/entity/devices/cam/command",
        json_data={"topic": "/control/unit/cam/deviceReboot", "payload": {"devices": {
            "deviceUUID": "cam", "services": {"deviceReboot": {"commands": {
                "reboot": {"instanceId": 0, "parameters": {"": ""}},
            }}},
        }}},
    )


def test_wifi_name_reads_camera_ssid_field():
    co = SimpleNamespace(devices={"cam": camera(None)},
        data={"cam": CameraState({("wifiSettings", "SSIDName"): Attribute("Synthetic Wi-Fi")})})
    sensor = QuboStateSensor(co, "cam", next(spec for spec in SENSORS if spec[0] == "wifi_ssid"))
    assert sensor.native_value == "Synthetic Wi-Fi"


async def test_no_selector_is_created_from_a_value_alone():
    co = SimpleNamespace(
        data={"cam": CameraState({("videoRotation", "rotation"): Attribute("0")})},
        devices={"cam": camera(None)},
        async_add_listener=Mock(return_value=Mock()),
    )
    added = []
    await setup_selects(None, SimpleNamespace(runtime_data=co, async_on_unload=Mock()), lambda entities: added.extend(entities))
    assert added == []


def coordinator_without_runtime():
    co = object.__new__(QuboCoordinator)
    co.devices = {"cam": camera(None)}
    co.data = {"cam": CameraState({("cameraFunction", "state"): Attribute("disable")})}
    co._locks = {"cam": asyncio.Lock()}
    co._stream_sessions = {}
    co._stream_session_bindings = {}
    co.stream_diagnostics = {}
    co._identity_refresh_after = 0
    co._stream_candidates = {}
    co._stream_rejected_until = {}
    co._stream_candidates_tried = {}
    co.entry = SimpleNamespace(options={})
    return co


async def test_privacy_stops_stream_before_any_network_call():
    co = coordinator_without_runtime()
    co.devices["cam"].start_stream = AsyncMock()
    assert await co.async_stream_source("cam") is None
    co.devices["cam"].start_stream.assert_not_awaited()


async def test_privacy_blocks_motor_and_unknown_commands():
    co = coordinator_without_runtime()
    co.devices["cam"].send_service_command = AsyncMock()
    with pytest.raises(HomeAssistantError, match="privacy"):
        await co.async_command("cam", "moveUp")
    with pytest.raises(HomeAssistantError, match="Unsupported"):
        await co.async_command("cam", "factoryReset")
    co.devices["cam"].send_service_command.assert_not_awaited()
