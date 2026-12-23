"""Cloud PTZ envelopes and visible controls, without contacting Qubo."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qubopy import QuboClient
from qubopy.devices.camera import QuboCamera
from qubopy.exceptions import QuboCommandError, QuboConnectionError
from qubopy.models import DeviceModelInfo

from custom_components.qubo_hcp01.button import async_setup_entry
from custom_components.qubo_hcp01.ptz import (
    PTZ_COMMANDS,
    async_send_ptz,
    build_ptz_payload,
    ptz_available,
)
from custom_components.qubo_hcp01.state import Attribute, CameraState


def device(*, handle=None, unit="unit-uuid", entity="entity-uuid", model="HCP01"):
    extra = {"handleName": handle} if handle is not None else {}
    return QuboCamera(
        DeviceModelInfo(
            uuid="camera-uuid", name="Friendly camera name", model=model,
            unit_uuid=unit, entity_uuid=entity, extra_data=extra,
        ),
        None,
    )


def state(value="enable", *, available=True):
    attrs = {("cameraFunction", "state"): Attribute(value)} if value is not None else {}
    return CameraState(attributes=attrs, available=available)


@pytest.mark.parametrize("command", PTZ_COMMANDS)
def test_cloud_payload_matches_final_listener_not_initial_handle_envelope(command):
    # APK-PTZ-002: LiveCameraViewFragment.Ea constructs payload + control topic.
    result = build_ptz_payload(device(handle="different-handle"), command)
    assert result == {
        "payload": {
            "devices": {
                "deviceUUID": "camera-uuid",
                "services": {
                    "panTiltControl": {
                        "commands": {command: {"instanceId": 0, "parameters": {}}}
                    }
                },
            }
        },
        "topic": "/control/unit-uuid/camera-uuid/panTiltControl",
    }
    assert "handleName" not in result["payload"]["devices"]


async def test_real_client_uses_put_command_with_cloud_listener_wrapper():
    client = QuboClient(auth=SimpleNamespace(base_url="https://example.invalid", sp_id="sp"))
    client.request = AsyncMock(return_value={})
    dev = device()
    await async_send_ptz(client, dev, "moveLeft")
    client.request.assert_awaited_once_with(
        "PUT",
        "/unit-entity-management/api/v1/sp/sp/units/unit-uuid/entities/entity-uuid/devices/camera-uuid/command",
        json_data=build_ptz_payload(dev, "moveLeft"),
    )


async def test_cloud_failure_does_not_retry_or_send_alternative_motor_commands():
    client = SimpleNamespace(send_command=AsyncMock(side_effect=QuboConnectionError("offline")))
    with pytest.raises(QuboConnectionError):
        await async_send_ptz(client, device(), "moveLeft")
    assert client.send_command.await_count == 1


@pytest.mark.parametrize("command", ["startPan", "stopPan", "calibrate", "factoryReset", ""])
async def test_only_bounded_taps_can_reach_cloud(command):
    client = SimpleNamespace(send_command=AsyncMock())
    with pytest.raises(QuboCommandError, match="Unsupported"):
        await async_send_ptz(client, device(), command)
    client.send_command.assert_not_awaited()


@pytest.mark.parametrize("kwargs", [{"unit": ""}, {"entity": ""}, {"model": "HCP02"}])
async def test_missing_binding_or_other_model_is_not_substituted(kwargs):
    dev = device(**kwargs)
    client = SimpleNamespace(send_command=AsyncMock())
    assert ptz_available(dev, state()) is False
    with pytest.raises(QuboCommandError):
        await async_send_ptz(client, dev, "moveLeft")
    client.send_command.assert_not_awaited()


@pytest.mark.parametrize("camera_state", [state(None), state("unknown"), state("disable"), state(available=False)])
def test_camera_must_be_known_active_for_motor_controls(camera_state):
    assert ptz_available(device(), camera_state) is False


async def test_missing_handle_creates_motor_controls_and_restart():
    dev = device()
    coordinator = SimpleNamespace(
        devices={dev.device_id: dev}, data={dev.device_id: state()},
        last_update_success=True, async_command=AsyncMock(),
    )
    entities = []
    await async_setup_entry(
        None, SimpleNamespace(runtime_data=coordinator),
        lambda values: entities.extend(values),
    )
    assert {entity.command for entity in entities} == set(PTZ_COMMANDS) | {"reboot"}
    assert all(entity.available for entity in entities)
    left = next(entity for entity in entities if entity.command == "moveLeft")
    assert left.unique_id == "camera-uuid_moveLeft"
    await left.async_press()
    coordinator.async_command.assert_awaited_once_with("camera-uuid", "moveLeft")
    coordinator.data[dev.device_id] = state("disable")
    assert all(not entity.available for entity in entities if entity.command in PTZ_COMMANDS)
    assert next(entity for entity in entities if entity.command == "reboot").available


async def test_restart_does_not_require_handle_and_starts_enabled():
    dev = device()
    coordinator = SimpleNamespace(
        devices={dev.device_id: dev}, data={dev.device_id: state()}, last_update_success=True,
    )
    entities = []
    await async_setup_entry(
        None, SimpleNamespace(runtime_data=coordinator),
        lambda values: entities.extend(values),
    )
    restart = next(entity for entity in entities if entity.command == "reboot")
    assert restart.entity_registry_enabled_default is True
    assert len(entities) == 5
