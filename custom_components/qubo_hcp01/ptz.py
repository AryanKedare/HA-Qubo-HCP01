"""Bounded HCP01 pan/tilt through the APK's cloud command route.

The app's cloud listener wraps the device command in payload/topic. Its
handleName-bearing string belongs to the earlier transport stage and is not
the body submitted by that listener. See APK-PTZ-002 in the findings ledger.
"""

from __future__ import annotations

from typing import Any

from qubopy import QuboClient
from qubopy.devices.camera import QuboCamera
from qubopy.exceptions import QuboCommandError

from .state import CameraState, as_bool, supported_model

PTZ_SERVICE = "panTiltControl"
PTZ_COMMANDS = ("moveUp", "moveDown", "moveLeft", "moveRight")


def _binding(device: QuboCamera) -> tuple[str, str, str]:
    """Use only the camera's discovered binding; no name or handle fallback."""
    if not supported_model(device.model):
        raise QuboCommandError("Pan/tilt is supported here only for HCP01 cameras")
    values = (device.unit_id, device.entity_id, device.device_id)
    if not all(isinstance(value, str) and value.strip() for value in values):
        raise QuboCommandError("Cloud discovery did not provide the unit/entity/device binding")
    return values


def ptz_available(device: QuboCamera, state: CameraState) -> bool:
    """A missing handle must not hide otherwise usable cloud pan/tilt controls."""
    if not state.available or as_bool(state.get("cameraFunction", "state")) is not True:
        return False
    try:
        _binding(device)
    except QuboCommandError:
        return False
    return True


def build_ptz_payload(device: QuboCamera, command: str) -> dict[str, Any]:
    """Build the cloud listener envelope using only the app's bounded taps."""
    if command not in PTZ_COMMANDS:
        raise QuboCommandError("Unsupported pan/tilt command")
    unit, _entity, camera = _binding(device)
    return {
        "payload": {
            "devices": {
                "deviceUUID": camera,
                "services": {
                    PTZ_SERVICE: {
                        "commands": {
                            command: {"instanceId": 0, "parameters": {}}
                        }
                    }
                },
            }
        },
        "topic": f"/control/{unit}/{camera}/{PTZ_SERVICE}",
    }


async def async_send_ptz(client: QuboClient, device: QuboCamera, command: str) -> None:
    """Publish one tap through the existing authenticated PUT /command client.

    Cloud acceptance is not a physical position acknowledgement. Do not retry
    automatically or substitute another motor command after an error.
    """
    payload = build_ptz_payload(device, command)
    await client.send_command(
        unit_uuid=device.unit_id,
        entity_uuid=device.entity_id,
        device_uuid=device.device_id,
        command=payload,
    )
