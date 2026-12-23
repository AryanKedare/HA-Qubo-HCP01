"""On-demand cloud video for Qubo cameras and doorbells."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import time
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import QuboEntity, is_camera_like
from .session import get_session_gate

_LOGGER = logging.getLogger(__name__)
START_TIMEOUT = 25
STOP_TIMEOUT = 10
STARTUP_GRACE = 30


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Attach a live camera to each existing camera-like device."""
    runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        QuboLiveCamera(entry.entry_id, device)
        for device in runtime.devices
        if is_camera_like(device) and hasattr(device, "start_stream")
    )


class QuboLiveCamera(QuboEntity, Camera):
    """Share one authenticated cloud stream through Home Assistant."""

    _attr_name = "Live stream"
    _attr_icon = "mdi:doorbell-video"
    _attr_supported_features = CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF

    def __init__(self, entry_id: str, device: Any) -> None:
        QuboEntity.__init__(self, entry_id, device)
        Camera.__init__(self)
        self._attr_unique_id = f"{self._uuid}_live_stream"
        self.stream_options["rtsp_transport"] = "tcp"
        # Qubo's Wowza packets can lack decoding timestamps. Let PyAV
        # generate timestamps from packet arrival time instead.
        self.stream_options["use_wallclock_as_timestamps"] = True
        self._user_app_id: str | None = getattr(device, "_ha_user_app_id", None)
        self._view_lock = asyncio.Lock()
        self._session_gate = get_session_gate(device)
        self._session_id: str | None = None
        self._source_url: str | None = None
        self._source_is_direct = False
        self._live_enabled = True
        self._starting = False
        self._cloud_session_open = False
        self._stream_requested_at = float("-inf")
        self._stream_worker_errors = 0
        device._ha_live_camera = self

    @property
    def is_on(self) -> bool:
        return self._live_enabled

    def _worker_error_count(self) -> int:
        """Number of errors reported by HA's stream worker for this stream."""
        if self.stream is None:
            return 0
        diagnostics = getattr(self.stream, "get_diagnostics", None)
        if not callable(diagnostics):
            return 0
        try:
            return int(diagnostics().get("worker_error", 0))
        except (TypeError, ValueError, AttributeError):
            return 0

    @property
    def has_active_viewer(self) -> bool:
        """Keep valid sessions; don't reserve a failed stream worker forever."""
        if self._starting:
            return True
        if self._source_is_direct and time.monotonic() - self._stream_requested_at < 300:
            return True
        if self.stream is None:
            return False
        # A worker can remain alive while retrying the same expired signed
        # URL after "No dts" or HTTP 404. Treat errors after the latest
        # source as recoverable by a fresh HA viewing request.
        if self._worker_error_count() > self._stream_worker_errors:
            return False
        if time.monotonic() - self._stream_requested_at < STARTUP_GRACE:
            return True
        if not getattr(self.stream, "available", True):
            return False
        worker = getattr(self.stream, "_thread", None)
        return bool(worker and worker.is_alive())

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Use the saved visitor photo; thumbnail polling must not start video."""
        path = Path(self.hass.config.path(DOMAIN, f"{self._uuid}_last_visitor.jpg"))

        def read() -> bytes | None:
            try:
                return path.read_bytes()
            except OSError:
                return None

        return await self.hass.async_add_executor_job(read)

    async def stream_source(self) -> str | None:
        """Mint an ephemeral URL only when Home Assistant requests live video."""
        if not self._live_enabled:
            return None
        motion = getattr(self._device, "_ha_motion_capture", None)
        if motion is not None and motion._busy:
            raise HomeAssistantError("Qubo motion capture is in progress; retry shortly.")
        # HomeKit calls this method directly, sometimes more than once for the
        # same camera. Do not treat our own direct source lease as a competing
        # client: replace the old owned cloud session instead.
        #
        # A *running HA HLS worker* is different: starting a second FFmpeg
        # consumer would interrupt it on Qubo's single-consumer cloud relay.
        if (
            self.stream is not None
            and not self._source_is_direct
            and not getattr(self, "_inside_create", False)
            and self.has_active_viewer
        ):
            raise HomeAssistantError(
                "Home Assistant is already playing this Qubo camera. "
                "Close that live view before opening Apple Home."
            )
        self._starting = True
        try:
            async with self._session_gate.lock:
                # A direct HomeKit request can arrive after an idle HLS session.
                # Explicitly tear down only the old session this entity owns.
                old_session = self._session_id
                self._session_id = None
                self._cloud_session_open = False
                self._source_url = None
                self._source_is_direct = False
                if old_session is not None:
                    try:
                        async with asyncio.timeout(STOP_TIMEOUT):
                            await self._device.stop_stream(
                                app_session_id=old_session, quality="high",
                                user_app_id=self._user_app_id,
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("Previous Qubo session stop failed")
                async with asyncio.timeout(START_TIMEOUT):
                    url = await self._device.start_stream(quality="high", user_app_id=self._user_app_id)
                if not url:
                    raise HomeAssistantError("Qubo did not return a live stream.")
                self._cloud_session_open = True
                self._session_id = getattr(url, "app_session_id", None) or getattr(
                    self._device, "active_stream_session", None
                )
                self._source_url = str(url)
                self._stream_requested_at = time.monotonic()
                # HomeKit calls stream_source directly; there is no stop callback.
                self._source_is_direct = not getattr(self, "_inside_create", False)
                return self._source_url
        except Exception as err:  # noqa: BLE001
            # Exceptions can contain signed URLs. Only log the exception type.
            _LOGGER.warning("Qubo live stream could not start (%s)", type(err).__name__)
            raise HomeAssistantError(
                "Could not start Qubo live video. Close the Qubo app and retry."
            ) from None
        finally:
            self._starting = False

    async def async_create_stream(self):
        """Reuse active video; refresh signed URLs after the idle worker stops."""
        async with self._view_lock:
            if not self._live_enabled:
                return None
            if self.stream is not None:
                # A direct HomeKit request may have superseded the old HA
                # source while its Stream object still exists. Do not return
                # that stale stream; renew it for the new HA viewing request.
                if self.has_active_viewer and not self._source_is_direct:
                    return self.stream
                # Reuse the registered HA Stream object; avoid accumulating
                # stopped Stream objects and expired URLs in hass.data.
                await self._async_stop_live()
                self._inside_create = True
                try:
                    url = await self.stream_source()
                finally:
                    self._inside_create = False
                if url:
                    self.stream.update_source(url)
                    self._stream_worker_errors = self._worker_error_count()
                return self.stream
            self._inside_create = True
            try:
                new_stream = await super().async_create_stream()
                self._stream_worker_errors = self._worker_error_count()
                return new_stream
            finally:
                self._inside_create = False

    async def _async_stop_live(self) -> None:
        """Stop the local consumer and attempt cloud session teardown."""
        if self.stream is not None:
            # HA's Stream.stop does not stop preloaded workers. Force a
            # predictable local release for this on-demand camera.
            settings = getattr(self.stream, "dynamic_stream_settings", None)
            if settings is not None:
                settings.preload_stream = False
            await self.stream.stop()
        async with self._session_gate.lock:
            owned_session = self._session_id
            self._session_id = None
            self._source_url = None
            self._source_is_direct = False
            self._stream_requested_at = float("-inf")
            self._cloud_session_open = False
            # Never stop a session started by motion capture or another client.
            if owned_session is None:
                return
            try:
                async with asyncio.timeout(STOP_TIMEOUT):
                    stopped = await self._device.stop_stream(
                        app_session_id=owned_session, quality="high",
                        user_app_id=self._user_app_id,
                    )
                if not stopped:
                    _LOGGER.debug("Qubo cloud stream stop was not acknowledged")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Qubo cloud stream stop was not acknowledged")

    async def async_turn_off(self) -> None:
        """Release live video and prevent new viewers until turned on."""
        self._live_enabled = False
        async with self._view_lock:
            await self._async_stop_live()
        self.async_write_ha_state()

    async def async_turn_on(self) -> None:
        self._live_enabled = True
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Release resources on integration unload."""
        self._live_enabled = False
        async with self._view_lock:
            await self._async_stop_live()
        if getattr(self._device, "_ha_live_camera", None) is self:
            del self._device._ha_live_camera
        await super().async_will_remove_from_hass()
