"""Allowlist diagnostics: never export tokens, stream URLs, or raw responses."""

from homeassistant.core import HomeAssistant

from . import QuboConfigEntry
from .const import CONF_FORCE_HEVC, CONF_POLL_INTERVAL, CONF_QUALITY
from .ptz import ptz_available
from .media import video_output_mode


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: QuboConfigEntry) -> dict:
    coordinator = entry.runtime_data
    listener = getattr(coordinator, "detection_listener", None)
    return {
        "integration_version": "0.3.5",
        "force_hevc": entry.options.get(CONF_FORCE_HEVC, False),
        "hardware_h264": video_output_mode(entry.options) == "pi4",
        "h264_output": video_output_mode(entry.options),
        "video_preflight": getattr(coordinator, "video_preflight", None),
        "quality": entry.options.get(CONF_QUALITY, "high"),
        "poll_interval": entry.options.get(CONF_POLL_INTERVAL, 60),
        "cloud_read_success": coordinator.last_update_success,
        "live_detections": {
            "status": listener.status if listener is not None else "not_started",
            "events_received": listener.events_received if listener is not None else 0,
            "last_event_status": listener.last_event_status if listener is not None else "waiting",
            "telemetry": listener.diagnostic_data() if listener is not None else None,
        },
        "cameras": [
            {
                "model": device.model,
                "available": coordinator.data[key].available,
                "has_handle_name": bool(device.info.extra_data.get("handleName")),
                "pan_tilt_available": ptz_available(device, coordinator.data[key]),
                "event_history_available": coordinator.events_available.get(key, False),
                "event_history_status": coordinator.event_history_status.get(key, "not_requested"),
                "has_paired_stream_identity": key in coordinator.stream_user_app_ids,
                "attributes": [
                    {"service": service, "attribute": attribute, "has_enum": bool(item.options)}
                    for (service, attribute), item in sorted(coordinator.data[key].attributes.items())
                ],
            }
            for key, device in coordinator.devices.items()
        ],
    }
