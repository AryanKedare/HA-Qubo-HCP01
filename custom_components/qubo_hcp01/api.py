"""APK-correlated normal authenticated REST envelopes.

The dashboard and privacy helper use the same flat four-field attribute DTO.
Authentication stays in qubopy.
"""

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from qubopy import QuboClient
from qubopy.devices.camera import QuboCamera
from qubopy.exceptions import QuboCommandError


async def async_fetch_event_history(
    client: QuboClient, device: QuboCamera, *, now: datetime | None = None
) -> list[dict]:
    """Fetch the native dashboard's bounded, device-specific history feed."""
    if not device.unit_id or not device.entity_id or not device.device_id:
        raise QuboCommandError("Cloud discovery did not provide the camera binding")
    end = now if now is not None else datetime.now(timezone.utc)
    if end.tzinfo is None:
        raise ValueError("An aware history timestamp is required")
    response = await client.request(
        "GET", f"/control-monitor/api/v1/sp/{quote(str(client.sp_id), safe='')}/event-history",
        params={
            "deviceUUID": device.device_id,
            "unitUUID": device.unit_id,
            "entityUUID": device.entity_id,
            "fromDate": int((end - timedelta(minutes=15)).timestamp() * 1000),
            "toDate": int(end.timestamp() * 1000),
            "records": 200,
        },
    )
    if not isinstance(response, list) or len(response) > 2000:
        raise ValueError("Qubo returned an unsupported event-history response")
    return response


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
    # The native privacy helper also adds instanceId after its on/off branch.
    body = {"serviceName": service, "attributeName": attribute, "attributeValue": value, "instanceId": 0}
    await client.request("PUT", path, json_data=body)


async def async_stop_stream(
    client: QuboClient, device: QuboCamera, *, session_id: str, quality: str,
    user_app_id: str | None,
) -> None:
    """Close one stream session, or every session of one app ID when it is empty.

    The app sends the empty ``appSessionId`` form to clear its own leftovers
    before it starts again. Unlike the SDK's best-effort helper this raises, so
    the caller can tell a released session from one that is still open.
    """
    sp, unit, camera = (
        quote(str(item), safe="") for item in (client.sp_id, device.unit_id, device.device_id)
    )
    await client.request(
        "DELETE", f"/stream-manager/api/v2/sp/{sp}/stream/unit/{unit}/device/{camera}",
        params={
            "appSessionId": session_id, "type": quality,
            "userAppID": user_app_id or f"{client.auth.device_id}_{device.device_id}",
        },
    )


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
