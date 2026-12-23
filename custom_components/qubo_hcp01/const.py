"""Constants for the Qubo HCP01 integration."""

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "qubo_hcp01"
NAME: Final = "Qubo HCP01"
MANUFACTURER: Final = "Qubo / Hero Electronix"
LOGIN_DEVICE_NAME: Final = "Home Assistant HCP01"

CONF_ACCESS_TOKEN: Final = "access_token"
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_USER_UUID: Final = "user_uuid"
CONF_EXPIRES_AT: Final = "expires_at"
CONF_LOGIN_DEVICE_ID: Final = "login_device_id"
CONF_DEVICE_IDS: Final = "device_ids"
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_QUALITY: Final = "quality"
CONF_FORCE_HEVC: Final = "force_hevc"
CONF_HARDWARE_H264: Final = "hardware_h264"
CONF_H264_OUTPUT: Final = "h264_output"
VIDEO_OUTPUTS: Final = ("original", "software", "pi4")

DEFAULT_POLL_INTERVAL: Final = 60
MIN_POLL_INTERVAL: Final = 30
MAX_POLL_INTERVAL: Final = 300
DEFAULT_QUALITY: Final = "high"
STREAM_QUALITIES: Final = ("high", "low")
AUTH_TIMEOUT: Final = 60

PLATFORMS: Final = (
    Platform.CAMERA,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.EVENT,
)
