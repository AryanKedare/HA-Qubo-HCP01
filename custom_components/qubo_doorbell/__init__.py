"""Qubo Doorbell integration (unofficial, built on qubopy)."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from qubopy import QuboAuth, QuboAuthError, QuboClient, QuboConnectionError, QuboMqttListener

from .const import (
    CLOUD_DISCOVERY_TIMEOUT,
    CLOUD_LOGIN_TIMEOUT,
    CONF_DEVICE_ID,
    DOMAIN,
    EVENT_QUBO,
    MAX_EVENT_LOG,
    SIGNAL_EVENT,
)
from .entity import is_camera_like
from .motion import MotionCapture
from .mqtt_runtime import async_connect_mqtt, MQTT_STOP_TIMEOUT
from .stream_identity import stream_user_app_id

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.IMAGE, Platform.CAMERA]


class QuboRuntime:
    """Holds the live Qubo session for one config entry."""

    def __init__(self, auth: Any, client: Any, devices: list[Any]) -> None:
        self.auth = auth
        self.client = client
        self.devices = devices
        self.listener: Any = None
        self.listener_task: asyncio.Task[None] | None = None
        self.events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENT_LOG)
        self.connected = False


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Log in, discover devices and start the real-time event listener."""
    session = async_get_clientsession(hass)
    auth = QuboAuth(device_id=entry.data[CONF_DEVICE_ID], session=session)
    _LOGGER.info("Qubo setup: authenticating with cloud")
    try:
        async with asyncio.timeout(CLOUD_LOGIN_TIMEOUT):
            await auth.login_with_email(
                entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD],
                device_attribute="Home Assistant",
            )
    except TimeoutError as err:
        _LOGGER.warning("Qubo cloud login timed out after %ds", CLOUD_LOGIN_TIMEOUT)
        raise ConfigEntryNotReady("Qubo cloud login timed out") from err
    except QuboAuthError as err:
        raise ConfigEntryAuthFailed("Qubo cloud login rejected credentials") from err
    except (QuboConnectionError, OSError) as err:
        raise ConfigEntryNotReady(
            f"Qubo cloud login could not connect ({type(err).__name__})"
        ) from err

    _LOGGER.info("Qubo setup: discovering devices")
    client = QuboClient(auth, session=session)
    try:
        async with asyncio.timeout(CLOUD_DISCOVERY_TIMEOUT):
            all_devices = await client.get_all_devices()
    except TimeoutError as err:
        _LOGGER.warning("Qubo cloud device discovery timed out after %ds", CLOUD_DISCOVERY_TIMEOUT)
        raise ConfigEntryNotReady("Qubo cloud device discovery timed out") from err
    except (QuboAuthError, QuboConnectionError, OSError) as err:
        raise ConfigEntryNotReady(
            f"Qubo cloud device discovery failed ({type(err).__name__})"
        ) from err
    devices = [
        d for d in all_devices
        if (d.info.model or "").lower() != "mobile"
        and not (d.info.name or "").startswith("MobileApp_")
    ]
    # Keep paired MobileApp records in all_devices for cloud authorization.
    # They are not exposed as Home Assistant entities.
    for device in devices:
        if is_camera_like(device) and hasattr(device, "start_stream"):
            device._ha_user_app_id = stream_user_app_id(all_devices, device)
    _LOGGER.info("Qubo setup: discovered %d device(s)", len(devices))

    rt = QuboRuntime(auth, client, devices)
    names = {d.info.uuid: d.info.name for d in devices}
    unit_uuids = sorted({d.info.unit_uuid for d in devices if d.info.unit_uuid})

    @callback
    def _on_event(ev: Any) -> None:
        data = {
            "device_uuid": ev.device_uuid,
            "device_name": names.get(ev.device_uuid, ev.device_uuid),
            "service": ev.service,
            "event_name": ev.event_name,
            "operation_state": ev.operation_state,
            "parameters": ev.parameters,
            "qubo_timestamp": ev.timestamp,
            "received": time.time(),
        }
        rt.events.appendleft(data)
        _LOGGER.info("Qubo event from %s: %s / %s", data["device_name"], ev.service, ev.event_name)
        hass.bus.async_fire(EVENT_QUBO, data)
        async_dispatcher_send(hass, f"{SIGNAL_EVENT}_{entry.entry_id}", data)

    async def _on_auth_failure() -> None:
        _LOGGER.warning("Qubo session expired; re-logging in")
        try:
            async with asyncio.timeout(CLOUD_LOGIN_TIMEOUT):
                await auth.login_with_email(
                    entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD],
                    device_attribute="Home Assistant",
                )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Qubo re-login failed (%s)", type(err).__name__)
            entry.async_start_reauth(hass)

    listener = QuboMqttListener(
        client, unit_uuids=unit_uuids or None, loop=hass.loop, on_auth_failure=_on_auth_failure
    )
    listener.add_event_listener(_on_event)
    # Do not gate entity setup on the MQTT broker. A healthy REST session
    # should expose the camera even when event transport is unavailable.
    rt.listener = listener

    async def _keep_token_fresh(_now: Any) -> None:
        try:
            await auth.get_valid_access_token()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Qubo token refresh failed (%s)", type(err).__name__)
            await _on_auth_failure()

    entry.async_on_unload(async_track_time_interval(hass, _keep_token_fresh, timedelta(minutes=20)))

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = rt
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    for d in devices:
        if is_camera_like(d) and hasattr(d, "start_stream"):
            cap = MotionCapture(hass, entry, d)
            entry.async_on_unload(async_dispatcher_connect(hass, f"{SIGNAL_EVENT}_{entry.entry_id}", cap.handle))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start/retry MQTT independently, after the camera and sensor entities
    # are available. QuboMqttListener handles subsequent reconnects itself.
    rt.listener_task = hass.async_create_background_task(
        async_connect_mqtt(
            listener,
            set_connected=lambda connected: setattr(rt, "connected", connected),
            logger=_LOGGER,
        ),
        f"{DOMAIN} MQTT connection",
    )
    _LOGGER.info(
        "Qubo cloud setup complete: %d device(s); MQTT connecting in background",
        len(devices),
    )
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ConfigEntry, device: Any) -> bool:
    """Allow removing stale devices from the UI."""
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop the listener and unload platforms."""
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    rt: QuboRuntime | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if rt and rt.listener_task:
        rt.listener_task.cancel()
        try:
            await rt.listener_task
        except asyncio.CancelledError:
            pass
    if rt and rt.listener:
        try:
            async with asyncio.timeout(MQTT_STOP_TIMEOUT):
                await rt.listener.stop()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Qubo MQTT disconnect failed (%s)", type(err).__name__)
    return ok
