"""Bounded local event clips and snapshots from the camera's shared producer."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
import hashlib
import logging
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from homeassistant.components.camera import async_get_image
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval

from .const import CONF_CLIP_DURATION, CONF_RECORD_DETECTIONS, CONF_RECORD_DISABLED, DEFAULT_CLIP_DURATION
from .media_library import LocalMediaLibrary, MediaItem, MediaLibraryError, MediaStorageFullError

_LOGGER = logging.getLogger(__name__)


def recording_arguments(binary: str, source: str, path: Path, duration: int, max_bytes: int, *, hevc: bool) -> list[str]:
    """Record only the integration's local MPEG-TS endpoint, with hard bounds."""
    parsed = urlsplit(source)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1":
        raise ValueError("A shared local Qubo stream is required")
    if not 10 <= duration <= 120 or max_bytes <= 0:
        raise ValueError("Invalid recording bounds")
    return [
        binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-rw_timeout", "15000000", "-f", "mpegts", "-i", source,
        "-t", str(duration), "-fs", str(max_bytes),
        "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
        *(["-tag:v", "hvc1"] if hevc else []),
        "-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "64k",
        "-movflags", "+faststart", "-f", "mp4", str(path),
    ]


def _valid_recording(path: Path) -> bool:
    import av

    try:
        with av.open(str(path)) as container:
            video = container.streams.video[0]
            if video.codec_context.name not in ("h264", "hevc"):
                return False
            frame = next(container.decode(video))
            return frame.width > 0 and frame.height > 0
    except (av.error.FFmpegError, OSError, IndexError, StopIteration, ValueError):
        return False


@dataclass
class MediaState:
    recording: bool = False
    status: str = "idle"
    last_video: MediaItem | None = None
    last_snapshot: MediaItem | None = None


class QuboMediaRecorder:
    """Keep one bounded clip per camera; notifications never await a recording."""

    def __init__(self, hass, coordinator, entry) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.entry = entry
        self.cameras: dict[str, Any] = {}
        self.states: dict[str, MediaState] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._task_kinds: dict[str, str] = {}
        self._captures: set[str] = set()
        self._capture_tasks: dict[str, asyncio.Task] = {}
        self._library: LocalMediaLibrary | None = None
        self._media_key = "local"
        self._entry_key = hashlib.sha256(entry.entry_id.encode()).hexdigest()[:16]
        self._cancel_cleanup = None
        self._setup_task: asyncio.Task | None = None
        self.ready = False
        self.closed = False
        self.storage_status = "not_started"

    @property
    def enabled(self) -> bool:
        return bool(self.entry.options.get(CONF_RECORD_DETECTIONS, True))

    def enabled_for(self, device_id: str) -> bool:
        return self.enabled and device_id not in self.entry.options.get(CONF_RECORD_DISABLED, [])

    def state(self, device_id: str) -> MediaState:
        return self.states.setdefault(device_id, MediaState())

    @callback
    def register_camera(self, device_id: str, camera) -> None:
        self.cameras[device_id] = camera
        self.state(device_id)

    @callback
    def unregister_camera(self, device_id: str) -> None:
        self.cameras.pop(device_id, None)

    @callback
    def start_setup(self) -> None:
        """Storage indexing must not hold cloud integration setup open."""
        if self._setup_task is None and not self.closed:
            self.storage_status = "starting"
            self._setup_task = self.hass.async_create_background_task(self.async_setup(), "Qubo local media setup")

    async def async_setup(self) -> None:
        try:
            media_dirs = self.hass.config.media_dirs
            if not media_dirs:
                raise ValueError("Local media storage is not configured")
            self._media_key = "local" if "local" in media_dirs else next(iter(media_dirs))
            root = Path(media_dirs[self._media_key]) / "qubo_hcp01" / self._entry_key
            self._library = LocalMediaLibrary(root)
            await self.hass.async_add_executor_job(self._library.prepare)
            await self.hass.async_add_executor_job(self._library.purge_expired)
            for device_id in self.cameras:
                state = self.state(device_id)
                state.last_video = await self.hass.async_add_executor_job(self._library.latest, device_id, "mp4")
                state.last_snapshot = await self.hass.async_add_executor_job(self._library.latest, device_id, "jpg")
                if not state.recording:
                    state.status = "idle"
            self.ready = True
            self.storage_status = "ready"
            self._cancel_cleanup = async_track_time_interval(self.hass, self._async_cleanup, timedelta(hours=1))
        except Exception as err:
            self.storage_status = "storage_unavailable"
            _LOGGER.warning("Qubo local media storage unavailable (%s)", type(err).__name__)
        self._notify()

    @callback
    def _notify(self) -> None:
        if self.closed or getattr(self.coordinator, "_closed", False):
            return
        self.coordinator.async_update_listeners()
        for camera in self.cameras.values():
            if camera.entity_id:
                camera.async_write_ha_state()

    async def async_set_enabled(self, device_id: str, enabled: bool) -> None:
        disabled = set(self.entry.options.get(CONF_RECORD_DISABLED, []))
        if enabled and not self.enabled:
            disabled.update(self.coordinator.devices)
        if enabled:
            disabled.discard(device_id)
        else:
            disabled.add(device_id)
        options = {**self.entry.options, CONF_RECORD_DISABLED: sorted(disabled)}
        if enabled:
            options[CONF_RECORD_DETECTIONS] = True
        self.hass.config_entries.async_update_entry(self.entry, options=options)
        if not enabled and self._task_kinds.get(device_id) != "manual":
            if task := self._tasks.get(device_id):
                task.cancel()
        self._notify()

    def _camera(self, device_id: str):
        camera = self.cameras.get(device_id)
        if self.closed or not self.ready or self._library is None:
            raise HomeAssistantError("Qubo local media storage is unavailable")
        if camera is None or not camera.is_on or not camera.camera_state.available:
            raise HomeAssistantError("The camera must be available with privacy mode off")
        return camera

    @callback
    def on_detections(self, device_id: str, events) -> None:
        if self.closed or not self.enabled_for(device_id) or not events:
            return
        kinds = {event.kind for event in events} & {"person", "motion"}
        if not kinds:
            return
        kind = "person" if "person" in kinds else "motion"
        try:
            self.start_recording(device_id, kind)
        except HomeAssistantError:
            self.state(device_id).status = "recording_unavailable"
            self._notify()

    @callback
    def start_recording(self, device_id: str, kind: str = "manual") -> bool:
        self._camera(device_id)
        if device_id in self._tasks:
            return False
        state = self.state(device_id)
        state.recording = True
        state.status = "recording"
        task = self.hass.async_create_task(self._async_record(device_id, kind), f"Qubo {kind} clip")
        self._tasks[device_id] = task
        self._task_kinds[device_id] = kind
        self._notify()
        return True

    def _ffmpeg_binary(self) -> str:
        from homeassistant.components.ffmpeg import get_ffmpeg_manager

        return get_ffmpeg_manager(self.hass).binary

    async def _async_record(self, device_id: str, kind: str) -> None:
        from .media import video_output_mode

        process = None
        ticket = None
        state = self.state(device_id)
        try:
            camera = self._camera(device_id)
            assert self._library is not None
            ticket = await self.hass.async_add_executor_job(self._library.reserve_recording, device_id, kind)
            duration = int(self.entry.options.get(CONF_CLIP_DURATION, DEFAULT_CLIP_DURATION))
            async with asyncio.timeout(duration + 35):
                source = await camera.stream_source()
                if not source:
                    raise HomeAssistantError("The camera did not open a shared stream")
                args = recording_arguments(
                    self._ffmpeg_binary(), source, ticket.path, duration, ticket.max_bytes,
                    hevc=camera.source_is_hevc and video_output_mode(self.entry.options) == "original",
                )
                process = await asyncio.create_subprocess_exec(
                    *args, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                if await process.wait() != 0:
                    raise HomeAssistantError("The video recorder failed")
                if not await self.hass.async_add_executor_job(_valid_recording, ticket.path):
                    raise HomeAssistantError("The recording did not contain usable video")
                state.last_video = await self.hass.async_add_executor_job(self._library.complete_recording, ticket)
                ticket = None
                state.status = "saved"
                self._saved_event(device_id, state.last_video)
        except asyncio.CancelledError:
            state.status = "cancelled"
            raise
        except Exception as err:
            state.status = "storage_full" if isinstance(err, MediaStorageFullError) else "recording_failed"
            _LOGGER.warning("Qubo local recording failed (%s)", type(err).__name__)
        finally:
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    with suppress(TimeoutError):
                        await asyncio.wait_for(process.wait(), 3)
            if ticket is not None and self._library is not None:
                with suppress(OSError, ValueError, MediaLibraryError):
                    await self.hass.async_add_executor_job(self._library.discard_recording, ticket)
            state.recording = False
            self._tasks.pop(device_id, None)
            self._task_kinds.pop(device_id, None)
            self._notify()

    async def async_capture(self, device_id: str) -> None:
        camera = self._camera(device_id)
        if device_id in self._captures:
            raise HomeAssistantError("A snapshot is already being captured")
        self._captures.add(device_id)
        if task := asyncio.current_task():
            self._capture_tasks[device_id] = task
        try:
            async with asyncio.timeout(35):
                image = await async_get_image(self.hass, camera.entity_id, timeout=30)
            if not image.content or len(image.content) > 12 * 1024 * 1024:
                raise HomeAssistantError("The camera did not return a usable snapshot")
            assert self._library is not None
            self.state(device_id).last_snapshot = await self.hass.async_add_executor_job(self._library.save_snapshot, device_id, image.content)
            self.state(device_id).status = "snapshot_saved"
            self._saved_event(device_id, self.state(device_id).last_snapshot)
        except Exception as err:
            self.state(device_id).status = "storage_full" if isinstance(err, MediaStorageFullError) else "capture_failed"
            raise HomeAssistantError("The Qubo snapshot could not be saved") from None
        finally:
            self._captures.discard(device_id)
            self._capture_tasks.pop(device_id, None)
            self._notify()

    def media_content_id(self, item: MediaItem) -> str:
        path = f"qubo_hcp01/{self._entry_key}/{item.relative_path}"
        return f"media-source://media_source/{quote(self._media_key, safe='')}/{quote(path, safe='/')}"

    @callback
    def _saved_event(self, device_id: str, item: MediaItem) -> None:
        camera = self.cameras.get(device_id)
        if camera is not None:
            self.hass.bus.async_fire("qubo_hcp01_media_saved", {
                "camera_entity_id": camera.entity_id, "kind": item.kind,
                "media_content_id": self.media_content_id(item),
                "created_at": item.created_at.isoformat(),
            })

    async def _async_cleanup(self, _now=None) -> None:
        if self.closed or self._library is None:
            return
        try:
            await self.hass.async_add_executor_job(self._library.purge_expired)
            for device_id, state in self.states.items():
                state.last_video = await self.hass.async_add_executor_job(self._library.latest, device_id, "mp4")
                state.last_snapshot = await self.hass.async_add_executor_job(self._library.latest, device_id, "jpg")
            self.storage_status = "ready"
        except Exception:
            self.storage_status = "cleanup_failed"
        self._notify()

    async def async_close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._setup_task is not None and not self._setup_task.done():
            self._setup_task.cancel()
            await asyncio.gather(self._setup_task, return_exceptions=True)
        if self._cancel_cleanup is not None:
            self._cancel_cleanup()
        tasks = list(self._tasks.values()) + list(self._capture_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._task_kinds.clear()
        self._capture_tasks.clear()
        for state in self.states.values():
            state.recording = False
        if self._library is not None:
            await self.hass.async_add_executor_job(self._library.close)
        self.ready = False
