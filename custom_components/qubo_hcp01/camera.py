"""Cloud video; HA shares one stream among its consumers."""

import asyncio
from contextlib import suppress
from time import monotonic

import certifi

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity
from .const import CONF_FORCE_HEVC, CONF_HARDWARE_H264
from .media import HevcBridge
from .state import as_bool


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(QuboCloudCamera(coordinator, key) for key in coordinator.devices)


class QuboCloudCamera(QuboEntity, Camera):
    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF

    def __init__(self, coordinator, device_id: str) -> None:
        Camera.__init__(self)
        QuboEntity.__init__(self, coordinator, device_id, "camera")
        self.stream_options = {"rtsp_transport": "tcp", "use_wallclock_as_timestamps": True}
        self._source_lock = asyncio.Lock()
        self._last_source_refresh = float("-inf")
        self._source_task: asyncio.Task | None = None
        self._hevc_bridge: HevcBridge | None = None

    @property
    def force_hevc(self) -> bool:
        entry = getattr(self.coordinator, "entry", None)
        return bool(entry and entry.options.get(CONF_FORCE_HEVC, False))

    @property
    def use_stream_for_stills(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return as_bool(self.camera_state.get("cameraFunction", "state")) is True

    async def async_turn_on(self) -> None:
        """Use the same confirmed privacy setting as the Qubo app."""
        await self.coordinator.async_write(self.device_id, "cameraFunction", "state", "enable")

    async def async_turn_off(self) -> None:
        await self.coordinator.async_write(self.device_id, "cameraFunction", "state", "disable")
        if self.stream:
            await self.stream.stop()
        if self._hevc_bridge:
            await self._hevc_bridge.async_close()
            self._hevc_bridge = None

    @property
    def available(self) -> bool:
        return (
            super().available
            and as_bool(self.camera_state.get("cameraFunction", "state")) is not None
            and (not self.is_on or self.stream is None or self.stream.available)
        )

    async def stream_source(self) -> str | None:
        if self.force_hevc:
            if self._hevc_bridge is None:
                self._hevc_bridge = HevcBridge(
                    self._ffmpeg_binary(),
                    lambda: self.coordinator.async_stream_source(self.device_id),
                    lambda source: self.coordinator.async_release_stream(self.device_id, source),
                    hardware_h264=bool(self.coordinator.entry.options.get(CONF_HARDWARE_H264, False)),
                )
            source = await self._hevc_bridge.async_start()
        else:
            source = await self.coordinator.async_stream_source(self.device_id)
        if source:
            self._last_source_refresh = monotonic()
        return source

    def _ffmpeg_binary(self) -> str:
        from homeassistant.components.ffmpeg import get_ffmpeg_manager

        return get_ffmpeg_manager(self.hass).binary

    async def async_create_stream(self):
        if not self.is_on or not self.camera_state.available:
            return None
        async with self._source_lock:
            existed = self.stream is not None
            stream = await super().async_create_stream()
            if stream is None:
                return None
            # HA's stream_options schema accepts only its own settings. The
            # Stream's public PyAV option dictionary accepts libav TLS options.
            stream.pyav_options.update(tls_verify="1", ca_file=certifi.where())
            stream.set_update_callback(self._handle_stream_update)
            if existed and not stream.outputs() and monotonic() - self._last_source_refresh > 2:
                if source := await self.stream_source():
                    stream.update_source(source)
            return stream

    @callback
    def _handle_stream_update(self) -> None:
        self.async_write_ha_state()
        if (
            self.stream is not None
            and not self.stream.available
            and not self.force_hevc
            and self.is_on
            and self.camera_state.available
            and monotonic() - self._last_source_refresh >= 30
            and (self._source_task is None or self._source_task.done())
        ):
            self._source_task = self.hass.async_create_task(self._async_renew_source())

    async def _async_renew_source(self) -> None:
        async with self._source_lock:
            # Record unsuccessful attempts too, to bound cloud requests.
            self._last_source_refresh = monotonic()
            try:
                source = await self.stream_source()
            except HomeAssistantError:
                return
            if source and self.stream:
                self.stream.update_source(source)

    async def async_will_remove_from_hass(self) -> None:
        if self._source_task and not self._source_task.done():
            self._source_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._source_task
        if self.stream:
            self.stream.set_update_callback(lambda: None)
            await self.stream.stop()
        if self._hevc_bridge:
            await self._hevc_bridge.async_close()
            self._hevc_bridge = None
        await super().async_will_remove_from_hass()
