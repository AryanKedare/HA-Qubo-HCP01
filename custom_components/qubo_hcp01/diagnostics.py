"""Allowlist diagnostics: never export tokens, stream URLs, or raw responses."""

from homeassistant.core import HomeAssistant

from . import QuboConfigEntry
from .const import CONF_FORCE_HEVC, CONF_POLL_INTERVAL, CONF_QUALITY, CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE, CONF_CLIP_DURATION, CONF_RELAY_URL, CONF_RELAY_CAMERA, CONF_RELAY_MICROPHONE
from .ptz import ptz_available
from .media import video_output_mode


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: QuboConfigEntry) -> dict:
    coordinator = entry.runtime_data
    listener = getattr(coordinator, "detection_listener", None)
    media = getattr(coordinator, "media", None)
    return {
        "integration_version": "0.5.0",
        "video_route": entry.options.get(CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE),
        "force_hevc": entry.options.get(CONF_FORCE_HEVC, False),
        "hardware_h264": video_output_mode(entry.options) == "pi4",
        "h264_output": video_output_mode(entry.options),
        "video_preflight": getattr(coordinator, "video_preflight", None),
        "quality": entry.options.get(CONF_QUALITY, "high"),
        "poll_interval": entry.options.get(CONF_POLL_INTERVAL, 60),
        "cloud_read_success": coordinator.last_update_success,
        "last_control_error": getattr(coordinator, "last_control_error", None),
        "local_media": {
            "storage_status": media.storage_status if media is not None else "not_started",
            "retention_days": 5,
            "clip_duration": entry.options.get(CONF_CLIP_DURATION, 30),
            "active_recordings": len(media._tasks) if media is not None else 0,
        },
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
                "event_history_http_status": getattr(coordinator, "event_history_http_status", {}).get(key),
                "event_history_records": getattr(coordinator, "event_history_records", {}).get(key),
                "event_history_events_emitted": getattr(coordinator, "event_history_events_emitted", {}).get(key, 0),
                "has_paired_stream_identity": key in coordinator.stream_user_app_ids,
                "stream": {
                    **getattr(coordinator, "stream_diagnostics", {}).get(key, {
                        "status": "not_requested", "start_attempts": 0, "last_error": None,
                    }),
                    "app_connection": coordinator.app_route_data(key) if hasattr(coordinator, "app_route_data") else {},
                    "owned_session_count": len(getattr(coordinator, "_stream_sessions", {}).get(key, ())),
                    "unreleased_session_count": len(getattr(coordinator, "_stream_unreleased", {}).get(key, ())),
                    "identity": coordinator.stream_identity_data(key),
                    "bridge": media.cameras[key].stream_diagnostic_data() if media is not None and key in media.cameras else {"status": "not_started"},
                },
                "recording_enabled": media.enabled_for(key) if media is not None else False,
                "recording_status": media.state(key).status if media is not None else "not_started",
                "has_saved_clip": bool(media.state(key).last_video) if media is not None else False,
                "has_saved_snapshot": bool(media.state(key).last_snapshot) if media is not None else False,
                "relay_configured": bool(entry.options.get(CONF_RELAY_URL) and entry.options.get(CONF_RELAY_CAMERA) == key),
                "relay_microphone_enabled": bool(entry.options.get(CONF_RELAY_URL) and entry.options.get(CONF_RELAY_CAMERA) == key and entry.options.get(CONF_RELAY_MICROPHONE)),
                "attributes": [
                    {"service": service, "attribute": attribute, "has_enum": bool(item.options)}
                    for (service, attribute), item in sorted(coordinator.data[key].attributes.items())
                ],
            }
            for key, device in coordinator.devices.items()
        ],
    }
