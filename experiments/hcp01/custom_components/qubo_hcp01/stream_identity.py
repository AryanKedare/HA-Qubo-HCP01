"""Select an unambiguous paired stream identity from the camera's own unit."""

from typing import Any


def stream_user_app_id(devices: list[Any], camera: Any) -> str | None:
    """Use discovered MobileApp records; never guess across units or profiles."""
    if not camera.unit_id:
        return None
    candidates: set[str] = set()
    for device in devices:
        info = device.info
        if info.unit_uuid != camera.unit_id:
            continue
        name = str(info.name or "").strip()
        for prefix in ("MobileApp_", "Mobile App - "):
            if name.startswith(prefix):
                if value := name[len(prefix):].strip():
                    candidates.add(value)
                break
    if len(candidates) != 1:
        return None
    return f"{next(iter(candidates))}_{camera.device_id}"
