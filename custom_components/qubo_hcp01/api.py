"""APK-correlated normal authenticated REST envelopes.

The current dashboard uses the flat attribute endpoint for generic settings.
Privacy has its own three-field DTO. Authentication stays in qubopy.
"""

from urllib.parse import quote

from qubopy import QuboClient
from qubopy.devices.camera import QuboCamera
from qubopy.exceptions import QuboCommandError


async def async_write_attribute(
    client: QuboClient, device: QuboCamera, service: str, attribute: str, value: str
) -> None:
    """Use native-observed PUT paths and bodies; no inferred generic DTO."""
    if not device.unit_id or not device.entity_id or not device.device_id:
        raise QuboCommandError("Cloud discovery did not provide the unit/entity/device binding")
    sp, unit, entity, camera = (
        quote(str(item), safe="")
        for item in (client.sp_id, device.unit_id, device.entity_id, device.device_id)
    )
    path = (
        f"/unit-entity-management/api/v1/sp/{sp}/units/{unit}"
        f"/entities/{entity}/devices/{camera}/shadow/attribute"
    )
    if service == "cameraFunction" and attribute == "state":
        if value not in ("enable", "disable"):
            raise QuboCommandError("Unrecognized camera privacy value")
        body = {"serviceName": service, "attributeName": attribute, "attributeValue": value}
    else:
        body = {"serviceName": service, "attributeName": attribute, "attributeValue": value, "instanceId": 0}
    await client.request("PUT", path, json_data=body)


async def async_reboot_camera(client: QuboClient, device: QuboCamera) -> None:
    """Use the app's cloud reboot envelope, without requiring handleName."""
    if not device.unit_id or not device.entity_id or not device.device_id:
        raise QuboCommandError("Cloud discovery did not provide the unit/entity/device binding")
    sp, unit, entity, camera = (
        quote(str(item), safe="")
        for item in (client.sp_id, device.unit_id, device.entity_id, device.device_id)
    )
    path = f"/unit-entity-management/api/v1/sp/{sp}/units/{unit}/entities/{entity}/devices/{camera}/command"
    await client.request("PUT", path, json_data={
        "topic": f"/control/{device.unit_id}/{device.device_id}/deviceReboot",
        "payload": {"devices": {
            "deviceUUID": device.device_id,
            "services": {"deviceReboot": {"commands": {
                # The cloud UI builder retains its empty argument placeholder.
                "reboot": {"instanceId": 0, "parameters": {"": ""}},
            }}},
        }},
    })
