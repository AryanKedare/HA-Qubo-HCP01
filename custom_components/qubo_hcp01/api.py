"""APK-correlated normal authenticated REST envelopes.

The ARM64 ControlMonitor has separate generic-setting and privacy methods.
Keep these paths distinct. Authentication and session renewal stay in qubopy.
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
        f"/entities/{entity}/devices/{camera}/shadow"
    )
    if service == "cameraFunction" and attribute == "state":
        if value not in ("enable", "disable"):
            raise QuboCommandError("Unrecognized camera privacy value")
        body = {"serviceName": service, "attributeName": attribute, "attributeValue": value}
        path += "/attribute"
    else:
        body = {"service": service, "attributes": {attribute: value}, "instanceId": 0}
    await client.request("PUT", path, json_data=body)
