"""Authenticated cloud polling and bounded HCP01 control operations."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
import logging
import re
from time import monotonic
from urllib.parse import urlsplit

# qubopy imports these only when a stream opens, which would block the event
# loop. Home Assistant loads this module in a worker thread instead.
import av  # noqa: F401
import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401
import paho.mqtt.client  # noqa: F401
from qubopy import QuboAppStream, QuboClient
from qubopy.devices.camera import QuboCamera
from qubopy.exceptions import QuboAuthError, QuboError, QuboStreamError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .auth import async_persist_tokens
from .api import (
    async_fetch_event_history, async_fetch_stream_users, async_reboot_camera, async_stop_stream,
    async_write_attribute, stream_users_summary,
)
from .recordings import QuboMediaRecorder
from .const import (
    CONF_DEVICE_IDS, CONF_POLL_INTERVAL, CONF_QUALITY, CONF_STREAM_USER_APP_IDS, CONF_VIDEO_ROUTE,
    DEFAULT_VIDEO_ROUTE, DOMAIN,
)
from .detections import QuboDetectionListener
from .ptz import PTZ_COMMANDS, async_send_ptz, ptz_available
from .state import CameraState, Detection, DetectionTracker, as_bool, parse_shadow, supported_model
from .stream_identity import stream_user_app_ids

_LOGGER = logging.getLogger(__name__)

_STREAM_ERROR_WORDS = frozenset("a an the is are was were be been being has have had do does did not no cannot unable invalid missing unknown unsupported rejected failed failure error user app application id device camera account profile unit entity stream session request response parameter parameters value values quality video primary live cloud rtsp rtsps found exist exists available unavailable active inactive enabled disabled expired permission permissions denied forbidden unauthorized authorized access allowed authorization authentication maximum limit quota exceeded too many already please try again later start stop create creation required registered register registration paired pair pairing wrong for from to of in on with and or this that supplied provided selected current another other busy service server internal bad token configuration type identifier source destination doesnotexist reached viewer viewers viewing users streams sessions devices concurrent simultaneous closed count more than your per day daily hour time plan subscription upgrade".split())

# The app shows its "Video Limit reached" message for 003 and 015, and clears
# its own sessions before starting again for 002.
_STREAM_LIMIT_CODES = frozenset({"ERR_STM_002", "ERR_STM_003", "ERR_STM_015"})
_STREAM_CLOSED_CODE = "ERR_STM_005"
_STREAM_CLEANUP_COOLDOWN = 120
_STREAM_RETRY_DELAY = 2


def stream_error_code(error: Exception) -> str | None:
    match = re.search(r"\bERR_STM_\d{3}\b", str(error))
    return match[0] if match else None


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
        self._stream_unreleased: dict[str, set[str]] = {}
        self._stream_cleanup_after: dict[str, float] = {}
        self._stream_tasks: set[asyncio.Task] = set()
        self._app_feeds: dict[str, QuboAppStream] = {}
        self._app_locks: dict[str, asyncio.Lock] = {}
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
        if candidates:
            identity = self.stream_user_app_ids[device_id] = candidates[0]
            source = "remembered" if identity == remembered else "registered_login" if identity == f"{login}_{device_id}" else "discovered"
        else:
            self.stream_user_app_ids.pop(device_id, None)
            source = "sdk_default"
        self.stream_identity_diagnostics[device_id] = {"candidate_count": len(candidates), "source": source}

    def stream_identity_data(self, device_id: str) -> dict:
        return dict(self.stream_identity_diagnostics.get(device_id, {"candidate_count": 0, "source": "not_discovered"}))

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
            except QuboAuthError:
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
            except QuboAuthError:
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

    def _track_stream_task(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._stream_tasks.add(task)
        task.add_done_callback(self._stream_tasks.discard)
        return task

    async def async_stream_source(self, device_id: str) -> str | QuboAppStream | None:
        """Open the app route or mint a cloud URL when HA's shared stream starts.

        A viewer can leave while Qubo is still answering. The request then runs
        to completion in the background, so the session it opens can be closed.
        """
        if self._closed:
            return None
        task = self._track_stream_task(self._async_open_stream(device_id))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            self._track_stream_task(self._async_release_abandoned(device_id, task))
            raise

    async def _async_release_abandoned(self, device_id: str, task: asyncio.Task) -> None:
        await asyncio.wait({task})
        if not task.cancelled() and task.exception() is None and task.result():
            await self.async_release_stream(device_id, task.result())

    async def _async_open_app_video(self, device_id: str, info: dict) -> QuboAppStream | None:
        """Connect as the Qubo app does; None when this route is unavailable.

        The controls lock is not held, so the camera can be moved meanwhile.
        """
        result = info.setdefault("app_route", {"status": "not_requested", "attempts": 0, "last_error": None})
        async with self._app_locks.setdefault(device_id, asyncio.Lock()):
            if self._closed:
                return None
            await self._async_close_app_video(device_id)
            # Drop the last session's counts, but keep its codec until video starts.
            for key in result.keys() - {"attempts", "codec", "last_error", "status"}:
                del result[key]
            result["attempts"] += 1
            result["status"] = "starting"
            app_id = self.stream_user_app_ids.get(device_id)
            camera = self.devices[device_id]
            feed = QuboAppStream(
                self.client, camera.unit_id, camera.device_id,
                quality=self.entry.options.get(CONF_QUALITY, "high"),
                mobile_uuid=app_id.removesuffix(f"_{device_id}") if app_id else None,
            )
            reason = None
            try:
                await feed.open()
            except QuboStreamError as err:
                reason = err.reason
            except QuboAuthError:
                result.update(status="failed", last_error="authentication_required")
                info["status"] = "authentication_required"
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError("Qubo sign-in is required") from None
            except Exception as err:
                # Never surface a vendor message; it can contain account IDs.
                reason = type(err).__name__
            finally:
                result.update(feed.stats)
                with suppress(QuboAuthError):
                    async_persist_tokens(self.hass, self.entry, self.client.auth)
            if reason is not None:
                result.update(status="failed", last_error=reason)
                return None
            self._app_feeds[device_id] = feed
            result.update(status="ready", last_error=None)
            return feed

    async def _async_close_app_video(self, device_id: str, feed: QuboAppStream | None = None) -> None:
        """Hang up one app-route session, or whichever this camera still has."""
        current = self._app_feeds.get(device_id)
        if (feed := feed or current) is None:
            return
        if feed is current:
            self._app_feeds.pop(device_id, None)
        if route := self.stream_diagnostics.get(device_id, {}).get("app_route"):
            route.update(feed.stats)
            if route["status"] == "ready" and feed is current:
                route["status"] = "closed"
        await feed.close()

    def app_route_data(self, device_id: str) -> dict:
        """Current packet counts, without addresses or session details."""
        feed = self._app_feeds.get(device_id)
        return feed.stats if feed is not None else {}

    def stream_is_hevc(self, device_id: str) -> bool | None:
        """The app route's real codec; None when the cloud route is in use."""
        info = self.stream_diagnostics.get(device_id, {})
        if self.entry.options.get(CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE) == "cloud" or info.get("route") == "cloud":
            return None
        feed = self._app_feeds.get(device_id)
        codec = feed.stats.get("codec") if feed is not None else None
        # HCP01 sends H.265 here; assume it until the first stream shows.
        return (codec or info.get("app_route", {}).get("codec") or "hevc") == "hevc"

    async def _async_open_stream(self, device_id: str) -> str | QuboAppStream | None:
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
        route = self.entry.options.get(CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE)
        if route != "cloud":
            if feed := await self._async_open_app_video(device_id, info):
                info.update(status="ready", route="app", last_error=None)
                return feed
            if self._closed:
                return None
            if route == "app":
                info.update(status="failed", route="app")
                raise HomeAssistantError("The Qubo camera did not answer over the app's video route")
        info["route"] = "cloud"
        async with self._locks[device_id]:
            was_limited = info["status"] == "stream_limit_reached"
            try:
                for session_id in tuple(self._stream_unreleased.get(device_id, ())):
                    await self._async_stop_session(device_id, session_id)
                info["status"] = "starting"
                try:
                    url = await self._async_start_session(device_id, info)
                except QuboError as err:
                    if stream_error_code(err) not in _STREAM_LIMIT_CODES or not await self._async_clear_stale_streams(device_id, info):
                        raise
                    await asyncio.sleep(_STREAM_RETRY_DELAY)
                    url = await self._async_start_session(device_id, info)
                    info["stale_cleanup"]["recovered"] = True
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
                    if session_id := getattr(url, "app_session_id", None):
                        await self._async_stop_session(device_id, session_id)
                    raise HomeAssistantError("Qubo did not return a usable stream URL")
                info["status"] = "ready"
                info["last_error"] = None
                self._remember_stream_identity(device_id)
                return url
            except QuboAuthError:
                info["status"] = "authentication_required"
                info["last_error"] = {"error": "QuboAuthError", "http_status": None, "vendor_code": None}
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError("Qubo sign-in is required") from None
            except (QuboError, TimeoutError) as err:
                status = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(err))
                code = stream_error_code(err)
                info["last_error"] = {"error": type(err).__name__, "http_status": int(status[1]) if status else None, "vendor_code": code, "summary": stream_error_summary(err)}
                if code in _STREAM_LIMIT_CODES:
                    info["status"] = "stream_limit_reached"
                    if not was_limited:
                        _LOGGER.warning(
                            "Qubo refused live video because this camera's stream limit is reached (%s). "
                            "Close live view in the Qubo app and on other devices; Home Assistant keeps retrying while a viewer is open",
                            code,
                        )
                    raise HomeAssistantError("The Qubo camera's stream limit is reached") from None
                info["status"] = "failed"
                raise HomeAssistantError("The Qubo live stream could not be opened") from None
            finally:
                async_persist_tokens(self.hass, self.entry, self.client.auth)

    async def _async_start_session(self, device_id: str, info: dict) -> str:
        """Send one start request and record the session it opens."""
        info["start_attempts"] += 1
        kwargs = {"quality": self.entry.options.get(CONF_QUALITY, "high")}
        if identity := self.stream_user_app_ids.get(device_id):
            kwargs["user_app_id"] = identity
        async with asyncio.timeout(30):
            url = await self.devices[device_id].start_stream(**kwargs)
        if session_id := getattr(url, "app_session_id", None):
            self._stream_sessions.setdefault(device_id, set()).add(session_id)
            self._stream_session_bindings[(device_id, session_id)] = {
                "quality": kwargs["quality"], "user_app_id": identity,
            }
        return url

    async def _async_clear_stale_streams(self, device_id: str, info: dict) -> bool:
        """Close sessions left open by this integration, as the app does for its own.

        Only IDs this integration streams with are used. They end in the camera
        ID, unlike the phone app's own ID, so a phone's live view is not named.
        """
        if monotonic() < self._stream_cleanup_after.get(device_id, 0):
            return False
        self._stream_cleanup_after[device_id] = monotonic() + _STREAM_CLEANUP_COOLDOWN
        login = getattr(self.client.auth, "device_id", None)
        saved = self.entry.data.get(CONF_STREAM_USER_APP_IDS, {})
        # A phone removed from Qubo is no longer discovered, but sessions
        # opened with its ID can remain. The last ID that worked is saved.
        remembered = saved.get(device_id) if isinstance(saved, dict) else None
        identities = dict.fromkeys((
            *self._stream_candidates.get(device_id, ()), *([remembered] if remembered else []),
            *([f"{login}_{device_id}"] if login else []),
        ))
        # The app always sends "low" here; also name the quality used by HA.
        qualities = dict.fromkeys(("low", self.entry.options.get(CONF_QUALITY, "high")))
        result = info["stale_cleanup"] = {"accepted": 0, "nothing_open": 0, "failed": 0, "recovered": False}
        viewers = info["viewers"] = {"before_cleanup": await self._async_stream_users(device_id), "after_cleanup": None}
        with suppress(TimeoutError):
            async with asyncio.timeout(15):
                for identity in identities:
                    for quality in qualities:
                        for version in ("v2", "v1"):
                            # An accepted request does not prove a slot was freed.
                            try:
                                await async_stop_stream(
                                    self.client, self.devices[device_id], version=version,
                                    session_id="", quality=quality, user_app_id=identity,
                                )
                                result["accepted"] += 1
                            except QuboError as err:
                                result["nothing_open" if stream_error_code(err) == _STREAM_CLOSED_CODE else "failed"] += 1
        viewers["after_cleanup"] = await self._async_stream_users(device_id)
        return result["accepted"] > 0

    async def _async_stream_users(self, device_id: str) -> dict:
        """Ask Qubo who it counts, for diagnostics only."""
        try:
            async with asyncio.timeout(5):
                response = await async_fetch_stream_users(self.client, self.devices[device_id])
            return stream_users_summary(response, device_id)
        except (QuboError, TimeoutError) as err:
            status = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(err))
            return {"error": type(err).__name__, "http_status": int(status[1]) if status else None, "vendor_code": stream_error_code(err)}

    async def async_release_stream(self, device_id: str, source: str | QuboAppStream) -> None:
        """Release the exact session owned by a finished bridge connection."""
        if isinstance(source, QuboAppStream):
            await asyncio.shield(self._track_stream_task(self._async_close_app_video(device_id, source)))
            return
        session_id = getattr(source, "app_session_id", None)
        if not session_id:
            return

        async def release() -> None:
            async with self._locks[device_id]:
                await self._async_stop_session(device_id, session_id)

        # The bridge stops waiting after five seconds; the release continues.
        await asyncio.shield(self._track_stream_task(release()))

    async def _async_stop_session(self, device_id: str, session_id: str) -> bool:
        """Close one session; keep it for another try unless Qubo confirms.

        v1 is the app's request for an RTSP session and v2 the SDK's. Both are
        sent because a v2 success was seen while the limit stayed in place.
        """
        binding = self._stream_session_bindings.get((device_id, session_id), {
            "quality": self.entry.options.get(CONF_QUALITY, "high"),
            "user_app_id": self.stream_user_app_ids.get(device_id),
        })
        closed = False
        for version in ("v1", "v2"):
            try:
                async with asyncio.timeout(4):
                    await async_stop_stream(
                        self.client, self.devices[device_id], version=version, session_id=session_id, **binding,
                    )
                closed = True
            except (QuboError, TimeoutError) as err:
                closed = closed or stream_error_code(err) == _STREAM_CLOSED_CODE
        with suppress(QuboAuthError):
            async_persist_tokens(self.hass, self.entry, self.client.auth)
        if not closed:
            self._stream_unreleased.setdefault(device_id, set()).add(session_id)
            return False
        self._stream_sessions.get(device_id, set()).discard(session_id)
        self._stream_unreleased.get(device_id, set()).discard(session_id)
        self._stream_session_bindings.pop((device_id, session_id), None)
        return True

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
            # On unload the cameras are already gone; on HA stop they are not.
            for camera in tuple(media.cameras.values()):
                with suppress(Exception):
                    async with asyncio.timeout(6):
                        await camera.async_stop_media()
        for key in tuple(self._app_feeds):
            self._track_stream_task(self._async_close_app_video(key))
        with suppress(TimeoutError):
            async with asyncio.timeout(6):
                while self._stream_tasks:
                    await asyncio.wait(set(self._stream_tasks))
        for task in tuple(self._stream_tasks):
            task.cancel()
        try:
            async with asyncio.timeout(9):
                await asyncio.gather(*(
                    self._async_stop_session(key, session_id)
                    for key, sessions in self._stream_sessions.items() for session_id in sessions
                ))
        except TimeoutError:
            pass
        self._stream_sessions.clear()
        self._stream_session_bindings.clear()
        self._stream_unreleased.clear()
        await self.client.close()
