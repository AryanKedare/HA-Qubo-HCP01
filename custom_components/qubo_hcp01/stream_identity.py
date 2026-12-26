"""Select registered stream identities from the camera's own unit."""

from typing import Any


def stream_user_app_ids(
    devices: list[Any], camera: Any, *, preferred: str | None = None,
    login_device_id: str | None = None,
) -> tuple[str, ...]:
    """Prefer a remembered/registered login app, then stable discovered order."""
    if not camera.unit_id:
        return ()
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
    identities = {f"{candidate}_{camera.device_id}" for candidate in candidates}
    own = f"{login_device_id}_{camera.device_id}" if login_device_id else None
    return tuple(sorted(identities, key=lambda value: (value != preferred, value != own, value)))


def stream_user_app_id(devices: list[Any], camera: Any) -> str | None:
    """Keep the shared tester API while supporting multiple registered apps."""
    identities = stream_user_app_ids(devices, camera)
    return identities[0] if identities else None
