"""Authenticated cloud polling and bounded HCP01 control operations."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
import logging
from math import ceil
import re
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from qubopy import QuboClient
from qubopy.devices.camera import QuboCamera
from qubopy.exceptions import QuboAuthError, QuboError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .auth import async_persist_tokens
from .api import async_fetch_event_history, async_reboot_camera, async_write_attribute
from .recordings import QuboMediaRecorder
from .const import CONF_DEVICE_IDS, CONF_POLL_INTERVAL, CONF_QUALITY, CONF_STREAM_USER_APP_IDS, DOMAIN
from .detections import QuboDetectionListener
from .ptz import PTZ_COMMANDS, async_send_ptz, ptz_available
from .state import CameraState, Detection, DetectionTracker, as_bool, parse_shadow, supported_model
from .stream_identity import stream_user_app_ids

_LOGGER = logging.getLogger(__name__)

_STREAM_ERROR_WORDS = frozenset("a an the is are was were be been being has have had do does did not no cannot unable invalid missing unknown unsupported rejected failed failure error user app application id device camera account profile unit entity stream session request response parameter parameters value values quality video primary live cloud rtsp rtsps found exist exists available unavailable active inactive enabled disabled expired permission permissions denied forbidden unauthorized authorized access allowed authorization authentication maximum limit quota exceeded too many already please try again later start stop create creation required registered register registration paired pair pairing wrong for from to of in on with and or this that supplied provided selected current another other busy service server internal bad token configuration type identifier source destination doesnotexist".split())


def stream_error_summary(error: Exception) -> str | None:
    """Keep only a closed vocabulary of technical words from a vendor error."""
    detail = str(error)[:4096].split(" on POST ", 1)[0].split(" on GET ", 1)[0].split(" on DELETE ", 1)[0]
    match = re.search(r"\bERR_STM_\d{3}\s*-\s*(.*)", detail)
    if not match:
        return None
    text = match[1].replace("doesn't", "does not").replace("can't", "cannot")
    text = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]+|\b[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}\b|\b[A-Za-z0-9_=-]{24,}\b|\b\S*[\d_]\S*\b|[\"'][^\"']*[\"']", " REDACTED ", text, flags=re.I)
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", text)
    safe = []
    for word in words[:64]:
        value = word.lower() if word.lower() in _STREAM_ERROR_WORDS else "[redacted]"
        if value != "[redacted]" or not safe or safe[-1] != value:
            safe.append(value)
    return " ".join(safe)[:240] or None


class QuboCoordinator(DataUpdateCoordinator[dict[str, CameraState]]):
    """Keep confirmed reported state; writes are never applied optimistically."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: QuboClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=entry.options.get(CONF_POLL_INTERVAL, 60)),
        )
        self.entry = entry
        self.client = client
        self.devices: dict[str, QuboCamera] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._stream_sessions: dict[str, set[str]] = {}
        self._stream_session_bindings: dict[tuple[str, str], dict] = {}
        self.stream_diagnostics: dict[str, dict] = {}
        self.stream_user_app_ids: dict[str, str] = {}
        self.stream_identity_diagnostics: dict[str, dict] = {}
        self._stream_candidates: dict[str, tuple[str, ...]] = {}
        self._stream_rejected_until: dict[tuple[str, str], float] = {}
        self._stream_candidates_tried: dict[str, set[str]] = {}
        self._identity_refresh_after = 0.0
        self._detection_trackers: dict[str, DetectionTracker] = {}
        self.events_available: dict[str, bool] = {}
        self.event_history_status: dict[str, str] = {}
        self.event_history_http_status: dict[str, int | None] = {}
        self.event_history_records: dict[str, int | None] = {}
        self.event_history_events_emitted: dict[str, int] = {}
        self.video_preflight: dict | None = None
        self.last_control_error: dict | None = None
        self.media = QuboMediaRecorder(hass, self, entry)
        self.detection_listener: QuboDetectionListener | None = None
        self._closed = False

    async def async_discover(self) -> None:
        async with asyncio.timeout(45):
            devices = await self.client.get_all_devices()
        selected = set(self.entry.data[CONF_DEVICE_IDS])
        self.devices = {
            dev.device_id: dev if isinstance(dev, QuboCamera) else QuboCamera(dev.info, self.client, dev.shadow)
            for dev in devices
            if supported_model(dev.model)
            and dev.device_id in selected
        }
        if selected - self.devices.keys():
            raise UpdateFailed("A selected HCP01 was not returned by cloud discovery")
        self._locks = {key: asyncio.Lock() for key in self.devices}
        self._detection_trackers = {key: DetectionTracker() for key in self.devices}
        for key in self.devices:
            self._select_stream_identity(key, devices)
        self._identity_refresh_after = monotonic() + 60

    def _select_stream_identity(self, device_id: str, discovered: list) -> None:
        device = self.devices[device_id]
        saved = self.entry.data.get(CONF_STREAM_USER_APP_IDS, {})
        saved = saved if isinstance(saved, dict) else {}
        candidates = stream_user_app_ids(discovered, device)
        remembered = saved.get(device_id)
        preferred = remembered if remembered in candidates else self.stream_user_app_ids.get(device_id)
        login = getattr(self.client.auth, "device_id", None)
        candidates = stream_user_app_ids(discovered, device, preferred=preferred, login_device_id=login)
        self._stream_candidates[device_id] = candidates
        self._stream_candidates_tried.setdefault(device_id, set()).intersection_update(candidates)
        for key in [key for key in self._stream_rejected_until if key[0] == device_id and key[1] not in candidates]:
            del self._stream_rejected_until[key]
        self.stream_identity_diagnostics[device_id] = {"candidate_count": len(candidates), "source": "discovered" if candidates else "sdk_default"}
        self._choose_stream_identity(device_id)

    def _choose_stream_identity(self, device_id: str) -> str | None:
        candidates = self._stream_candidates.get(device_id, ())
        now = monotonic()
        eligible = [identity for identity in candidates if self._stream_rejected_until.get((device_id, identity), 0) <= now]
        if eligible:
            identity = eligible[0]
            self.stream_user_app_ids[device_id] = identity
            saved = self.entry.data.get(CONF_STREAM_USER_APP_IDS, {})
            remembered = saved.get(device_id) if isinstance(saved, dict) else None
            login = getattr(self.client.auth, "device_id", None)
            source = "remembered" if identity == remembered else "registered_login" if identity == f"{login}_{device_id}" else "discovered"
        elif candidates:
            self.stream_user_app_ids[device_id] = candidates[0]
            source = "registered_rejected"
        else:
            self.stream_user_app_ids.pop(device_id, None)
            source = "sdk_default"
        self.stream_identity_diagnostics[device_id] = {"candidate_count": len(candidates), "source": source}
        return eligible[0] if eligible else None

    def stream_identity_data(self, device_id: str) -> dict:
        candidates = self._stream_candidates.get(device_id, ())
        now = monotonic()
        rejected = [self._stream_rejected_until.get((device_id, identity), 0) for identity in candidates]
        quarantined = sum(deadline > now for deadline in rejected)
        all_rejected = bool(candidates) and quarantined == len(candidates)
        return {
            **self.stream_identity_diagnostics.get(device_id, {"candidate_count": 0, "source": "not_discovered"}),
            "candidates_tried": len(self._stream_candidates_tried.get(device_id, set()) & set(candidates)),
            "quarantined_count": quarantined, "all_rejected": all_rejected,
            "retry_in_seconds": max(0, ceil(min(rejected) - now)) if all_rejected else 0,
        }

    async def _async_refresh_stream_identity(self, device_id: str) -> None:
        if monotonic() < self._identity_refresh_after:
            return
        self._identity_refresh_after = monotonic() + 60
        try:
            async with asyncio.timeout(15):
                discovered = await self.client.get_all_devices()
            self._select_stream_identity(device_id, discovered)
        except (QuboError, TimeoutError):
            # Keep the original stream error; discovery may also be unavailable.
            return

    def _remember_stream_identity(self, device_id: str) -> None:
        if not (identity := self.stream_user_app_ids.get(device_id)):
            return
        candidates = self._stream_candidates.get(device_id, ())
        if identity in candidates:
            self._stream_candidates[device_id] = (identity, *(value for value in candidates if value != identity))
        saved = self.entry.data.get(CONF_STREAM_USER_APP_IDS, {})
        saved = saved if isinstance(saved, dict) else {}
        if saved.get(device_id) != identity:
            self.hass.config_entries.async_update_entry(self.entry, data={
                **self.entry.data, CONF_STREAM_USER_APP_IDS: {**saved, device_id: identity},
            })

    async def async_start_detections(self) -> None:
        """Start monitor telemetry in the background after entities are ready."""
        self.detection_listener = QuboDetectionListener(
            self.client,
            {key: device.unit_id for key, device in self.devices.items()},
            self._detection_trackers,
            self._async_detection_update,
            lambda: self.entry.async_start_reauth(self.hass),
        )
        await self.detection_listener.async_start()

    @callback
    def _async_detection_update(self, device_id: str, events: tuple[Detection, ...]) -> None:
        """Deliver a push without marking failed shadow polling as successful."""
        if self._closed or not self.data or device_id not in self.data:
            return
        self.data[device_id] = replace(self.data[device_id], detections=events)
        self.async_update_listeners()
        if events and (media := getattr(self, "media", None)) is not None:
            media.on_detections(device_id, events)
        try:
            async_persist_tokens(self.hass, self.entry, self.client.auth)
        except QuboAuthError:
            self.entry.async_start_reauth(self.hass)

    async def _async_update_data(self) -> dict[str, CameraState]:
        result: dict[str, CameraState] = {}
        for key, device in self.devices.items():
            try:
                async with asyncio.timeout(30):
                    shadow = await device.refresh()
                result[key] = parse_shadow(shadow)
            except QuboAuthError as err:
                raise ConfigEntryAuthFailed("Qubo session expired; sign in again") from err
            except (QuboError, TimeoutError, ValueError, TypeError):
                old = (self.data or {}).get(key, CameraState())
                result[key] = CameraState(attributes=old.attributes, available=False)
        # The native dashboard uses device-bound /event-history, with explicit
        # millisecond bounds. Poll only for enabled detection entities. Each
        # tracker rejects events from before its startup and suppresses repeats.
        event_devices: set[str] = set()
        for item in self.async_contexts():
            if not isinstance(item, tuple) or len(item) != 2:
                continue
            key, context = item
            if context == "detection" and key in self.devices:
                event_devices.add(key)
        for key in sorted(event_devices):
            try:
                async with asyncio.timeout(30):
                    records = await async_fetch_event_history(self.client, self.devices[key])
                events = self._detection_trackers[key].consume(records, key)
                result[key] = replace(result[key], detections=events)
                self.events_available[key] = True
                self.event_history_status[key] = "ok"
                self.event_history_http_status[key] = None
                self.event_history_records[key] = len(records)
                self.event_history_events_emitted[key] = self.event_history_events_emitted.get(key, 0) + len(events)
                if events:
                    # Preserve a history event even if another shadow read
                    # fails; MQTT and REST share its original identity.
                    self._async_detection_update(key, events)
            except QuboAuthError as err:
                self.event_history_status[key] = "authentication_required"
                self.event_history_http_status[key] = None
                self.event_history_records[key] = None
                raise ConfigEntryAuthFailed("Qubo session expired; sign in again") from err
            except (QuboError, TimeoutError, ValueError, TypeError) as err:
                self.events_available[key] = False
                self.event_history_status[key] = type(err).__name__
                match = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(err))
                self.event_history_http_status[key] = int(match[1]) if match else None
                self.event_history_records[key] = None
        async_persist_tokens(self.hass, self.entry, self.client.auth)
        if not result or not any(state.available for state in result.values()):
            raise UpdateFailed("Could not read the selected HCP01 camera state")
        return result

    async def async_write(self, device_id: str, service: str, attribute: str, value: str) -> None:
        """Write using the client's string attribute envelope, then read the result."""
        if not self.data[device_id].available:
            raise HomeAssistantError("Camera state is unavailable")
        async with self._locks[device_id]:
            try:
                async with asyncio.timeout(30):
                    await async_write_attribute(self.client, self.devices[device_id], service, attribute, value)
                    self.last_control_error = None
            except QuboAuthError as err:
                self.last_control_error = {"operation": "attribute", "service": service, "attribute": attribute, "error": "authentication_required"}
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError("Qubo sign-in is required") from None
            except (QuboError, TimeoutError) as err:
                match = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(err))
                status = int(match[1]) if match else None
                self.last_control_error = {"operation": "attribute", "service": service, "attribute": attribute, "error": type(err).__name__, "http_status": status}
                suffix = f" (HTTP {status})" if status is not None else ""
                raise HomeAssistantError(f"Qubo rejected the setting or did not respond{suffix}") from None
            finally:
                async_persist_tokens(self.hass, self.entry, self.client.auth)
        if service == "cameraFunction" and attribute == "state" and value == "disable":
            media = getattr(self, "media", None)
            camera = media.cameras.get(device_id) if media is not None else None
            if camera is not None:
                await camera.async_stop_media()
        await self.async_request_refresh()

    async def async_command(self, device_id: str, command: str) -> None:
        """Only the four app PTZ commands and the declared reboot are exposed."""
        device = self.devices[device_id]
        is_ptz = command in PTZ_COMMANDS
        if is_ptz:
            if not ptz_available(device, self.data[device_id]):
                raise HomeAssistantError("Confirm the camera is available with privacy mode off and its cloud binding is complete before moving it")
        elif command == "reboot":
            if not device.unit_id or not device.entity_id or not device.device_id:
                raise HomeAssistantError("Cloud discovery did not provide the camera binding")
        else:
            raise HomeAssistantError("Unsupported camera command")
        async with self._locks[device_id]:
            try:
                async with asyncio.timeout(30):
                    if is_ptz:
                        await async_send_ptz(self.client, device, command)
                    else:
                        await async_reboot_camera(self.client, device)
                    self.last_control_error = None
            except QuboAuthError as err:
                self.last_control_error = {"operation": "command", "command": command, "error": "authentication_required"}
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError("Qubo sign-in is required") from None
            except (QuboError, TimeoutError) as err:
                match = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(err))
                status = int(match[1]) if match else None
                self.last_control_error = {"operation": "command", "command": command, "error": type(err).__name__, "http_status": status}
                suffix = f" (HTTP {status})" if status is not None else ""
                raise HomeAssistantError(f"Qubo rejected the command or did not respond{suffix}") from None
            finally:
                async_persist_tokens(self.hass, self.entry, self.client.auth)
        await self.async_request_refresh()

    async def async_stream_source(self, device_id: str) -> str | None:
        """Mint a fresh cloud URL when HA opens/reconnects its shared stream."""
        info = self.stream_diagnostics.setdefault(device_id, {
            "status": "not_requested", "start_attempts": 0, "last_error": None,
        })
        state = self.data.get(device_id)
        if state is None or not state.available:
            info["status"] = "camera_unavailable"
            return None
        if as_bool(state.get("cameraFunction", "state")) is not True:
            info["status"] = "privacy_or_unknown"
            return None
        async with self._locks[device_id]:
            try:
                if self._stream_candidates.get(device_id) and self._choose_stream_identity(device_id) is None:
                    info["status"] = "registered_apps_rejected"
                    return None
                info["status"] = "starting"
                info["start_attempts"] += 1
                async with asyncio.timeout(30):
                    kwargs = {"quality": self.entry.options.get(CONF_QUALITY, "high")}
                    if identity := self.stream_user_app_ids.get(device_id):
                        kwargs["user_app_id"] = identity
                        if identity in self._stream_candidates.get(device_id, ()):
                            self._stream_candidates_tried.setdefault(device_id, set()).add(identity)
                    url = await self.devices[device_id].start_stream(**kwargs)
                session_id = getattr(url, "app_session_id", None)
                if session_id:
                    self._stream_sessions.setdefault(device_id, set()).add(session_id)
                    self._stream_session_bindings[(device_id, session_id)] = {
                        "quality": kwargs["quality"], "user_app_id": kwargs.get("user_app_id"),
                    }
                try:
                    parsed = urlsplit(str(url))
                    usable = parsed.scheme in ("rtsp", "rtsps") and bool(parsed.hostname)
                except ValueError:
                    usable = False
                if not usable:
                    info["status"] = "failed"
                    info["last_error"] = {"error": "invalid_source", "http_status": None, "vendor_code": None}
                    # The SDK may mint a lease even with an empty/invalid URL.
                    # The bridge cannot release a source it never received.
                    if session_id:
                        with suppress(QuboError, TimeoutError):
                            async with asyncio.timeout(5):
                                stopped = await self.devices[device_id].stop_stream(
                                    app_session_id=session_id, **kwargs,
                                )
                                if stopped:
                                    self._stream_sessions[device_id].discard(session_id)
                                    self._stream_session_bindings.pop((device_id, session_id), None)
                    raise HomeAssistantError("Qubo did not return a usable stream URL")
                info["status"] = "ready"
                info["last_error"] = None
                for key in [key for key in self._stream_rejected_until if key[0] == device_id]:
                    del self._stream_rejected_until[key]
                self._remember_stream_identity(device_id)
                return url
            except QuboAuthError as err:
                info["status"] = "authentication_required"
                info["last_error"] = {"error": "QuboAuthError", "http_status": None, "vendor_code": None}
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError("Qubo sign-in is required") from None
            except (QuboError, TimeoutError) as err:
                status = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(err))
                code = re.search(r"\bERR_STM_\d{3}\b", str(err))
                info["status"] = "failed"
                info["last_error"] = {"error": type(err).__name__, "http_status": int(status[1]) if status else None, "vendor_code": code[0] if code else None, "summary": stream_error_summary(err)}
                if status and status[1] == "400" and code and code[0] == "ERR_STM_003":
                    if (identity := kwargs.get("user_app_id")) in self._stream_candidates.get(device_id, ()):
                        self._stream_rejected_until[(device_id, identity)] = monotonic() + 60
                        self._choose_stream_identity(device_id)
                    await self._async_refresh_stream_identity(device_id)
                raise HomeAssistantError("The Qubo live stream could not be opened") from None
            finally:
                async_persist_tokens(self.hass, self.entry, self.client.auth)

    async def async_release_stream(self, device_id: str, source: str) -> None:
        """Release the exact cloud lease owned by a finished bridge connection."""
        session_id = getattr(source, "app_session_id", None)
        if not session_id:
            return
        async with self._locks[device_id]:
            try:
                async with asyncio.timeout(5):
                    binding = self._stream_session_bindings.get((device_id, session_id), {
                        "quality": self.entry.options.get(CONF_QUALITY, "high"),
                        "user_app_id": self.stream_user_app_ids.get(device_id),
                    })
                    stopped = await self.devices[device_id].stop_stream(
                        app_session_id=session_id, **binding,
                    )
                if stopped:
                    self._stream_sessions.get(device_id, set()).discard(session_id)
                    self._stream_session_bindings.pop((device_id, session_id), None)
            finally:
                async_persist_tokens(self.hass, self.entry, self.client.auth)

    async def async_shutdown(self) -> None:
        """Close cloud stream leases without closing HA's shared HTTP session."""
        await super().async_shutdown()
        if self._closed:
            return
        self._closed = True
        if listener := getattr(self, "detection_listener", None):
            await listener.async_close()
        if media := getattr(self, "media", None):
            await media.async_close()
        try:
            async with asyncio.timeout(10):
                for key, sessions in self._stream_sessions.items():
                    for session_id in sessions:
                        await self.devices[key].stop_stream(
                            app_session_id=session_id,
                            **self._stream_session_bindings.get((key, session_id), {
                                "quality": self.entry.options.get(CONF_QUALITY, "high"),
                                "user_app_id": self.stream_user_app_ids.get(key),
                            }),
                        )
        except (QuboError, TimeoutError):
            pass
        self._stream_sessions.clear()
        self._stream_session_bindings.clear()
        await self.client.close()
