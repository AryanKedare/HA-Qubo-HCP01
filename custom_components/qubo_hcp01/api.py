"""APK-correlated normal authenticated REST envelopes.

The dashboard and privacy helper use the same flat four-field attribute DTO.
Authentication stays in qubopy.
"""

from datetime import datetime, timedelta, timezone
import re
from typing import Any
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


def _stream_path(client: QuboClient, device: QuboCamera, version: str) -> str:
    sp, unit, camera = (
        quote(str(item), safe="") for item in (client.sp_id, device.unit_id, device.device_id)
    )
    return f"/stream-manager/api/{version}/sp/{sp}/stream/unit/{unit}/device/{camera}"


async def async_stop_stream(
    client: QuboClient, device: QuboCamera, *, version: str, session_id: str, quality: str,
    user_app_id: str | None,
) -> None:
    """Close one stream session, or an app ID's sessions when it is empty.

    The app closes a known RTSP session through v1 and clears its leftovers
    with an empty ``appSessionId`` through v2. The SDK only uses v2 and hides
    errors; this raises them.
    """
    await client.request(
        "DELETE", _stream_path(client, device, version),
        params={
            "appSessionId": session_id, "type": quality,
            "userAppID": user_app_id or f"{client.auth.device_id}_{device.device_id}",
        },
    )


async def async_fetch_stream_users(client: QuboClient, device: QuboCamera) -> Any:
    """Read what the app calls the number of users of a stream; changes nothing."""
    return await client.request("GET", _stream_path(client, device, "v1"))


def stream_users_summary(response: Any, device_id: str) -> dict:
    """Describe an undocumented response without exporting any of its strings."""
    result: dict = {"type": type(response).__name__, "fields": {}, "integration_ids": 0}

    def visit(value: Any, name: str, depth: int) -> None:
        if isinstance(value, dict) and depth < 4:
            for key, item in list(value.items())[:40]:
                # Only plain field names; a key could itself be an identifier.
                label = key if re.fullmatch(r"[A-Za-z][A-Za-z_]{0,31}", str(key)) else "[redacted]"
                visit(item, f"{name}.{label}" if name else label, depth + 1)
        elif isinstance(value, list) and depth < 4:
            result["fields"][name or "items"] = f"list of {len(value)}"
            for item in value[:20]:
                visit(item, f"{name}[]", depth + 1)
        elif isinstance(value, str):
            if value.endswith(f"_{device_id}"):
                result["integration_ids"] += 1
            result["fields"].setdefault(name, "number" if value.isdigit() and int(value) > 100 else int(value) if value.isdigit() else "text")
        elif isinstance(value, int) and not isinstance(value, bool):
            result["fields"].setdefault(name, value if 0 <= value <= 100 else "number")
        else:
            result["fields"].setdefault(name, type(value).__name__)

    visit(response, "", 0)
    result["fields"] = dict(list(result["fields"].items())[:40])
    return result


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
