"""Allowlist diagnostics: never export tokens, stream URLs, or raw responses."""

from homeassistant.core import HomeAssistant

from . import QuboConfigEntry
from .const import CONF_FORCE_HEVC


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: QuboConfigEntry) -> dict:
    coordinator = entry.runtime_data
    return {
        "integration_version": "0.2.0",
        "force_hevc": entry.options.get(CONF_FORCE_HEVC, False),
        "cloud_read_success": coordinator.last_update_success,
        "cameras": [
            {
                "model": device.model,
                "available": coordinator.data[key].available,
                "has_handle_name": bool(device.info.extra_data.get("handleName")),
                "has_paired_stream_identity": key in coordinator.stream_user_app_ids,
                "attributes": [
                    {"service": service, "attribute": attribute, "has_enum": bool(item.options)}
                    for (service, attribute), item in sorted(coordinator.data[key].attributes.items())
                ],
            }
            for key, device in coordinator.devices.items()
        ],
    }
