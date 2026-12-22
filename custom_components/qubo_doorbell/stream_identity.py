"""Select the paired Qubo mobile-app stream identity without exposing it as an entity.

Qubo Wowza streams are scoped to a paired app identity and a camera UUID.
Prefer a MobileApp device from the same unit, and never guess across units.
"""
from __future__ import annotations

from typing import Any


def _mobile_app_base(device: Any) -> str | None:
    name = str(getattr(getattr(device, "info", None), "name", "") or "")
    for prefix in ("MobileApp_", "Mobile App - "):
        if name.startswith(prefix):
            value = name[len(prefix):].strip()
            return value or None
    return None


def stream_user_app_id(all_devices: list[Any], camera: Any) -> str | None:
    """Return '<paired-app-id>_<camera-uuid>' for the camera's unit.

    Only use a cross-unit fallback when exactly one registered mobile app
    exists on the account; otherwise let qubopy choose its own safe default.
    """
    info = camera.info
    camera_uuid = str(info.uuid)
    unit_uuid = getattr(info, "unit_uuid", None)
    mobiles = [d for d in all_devices if _mobile_app_base(d)]
    same_unit = [
        d for d in mobiles
        if unit_uuid and getattr(d.info, "unit_uuid", None) == unit_uuid
    ]
    chosen = same_unit[0] if same_unit else (mobiles[0] if len(mobiles) == 1 else None)
    if chosen is None:
        return None
    base = _mobile_app_base(chosen)
    return f"{base}_{camera_uuid}" if base else None
