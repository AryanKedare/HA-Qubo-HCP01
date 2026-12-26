"""Cloud video; HA shares one stream among its consumers."""

import asyncio
from contextlib import suppress
from time import monotonic

import certifi

from homeassistant.components.camera import Camera, CameraEntityCapabilities, CameraEntityFeature, WebRTCError
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import QuboConfigEntry
from .entity import QuboEntity
from .const import CONF_FORCE_HEVC, CONF_RELAY_URL, CONF_RELAY_STREAM, CONF_RELAY_CAMERA, CONF_RELAY_MICROPHONE, CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE
from .media import HevcBridge, video_output_mode
from .relay import QuboRelayController
from .state import as_bool


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        (QuboRelayCamera if entry.options.get(CONF_RELAY_URL) and entry.options.get(CONF_RELAY_CAMERA) == key else QuboCloudCamera)(coordinator, key)
        for key in coordinator.devices
    )


class QuboCloudCamera(QuboEntity, Camera):
    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF

    def __init__(self, coordinator, device_id: str) -> None:
        Camera.__init__(self)
        QuboEntity.__init__(self, coordinator, device_id, "camera")
        self.stream_options = {"rtsp_transport": "tcp"}
        entry = getattr(coordinator, "entry", None)
        if entry and entry.options.get(CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE) == "cloud":
            # The app route has accurate times of its own. Replacing them with
            # arrival times gives frames sent together the same time, and HA's
            # stream worker then rejects the video.
            self.stream_options["use_wallclock_as_timestamps"] = True
        self._source_lock = asyncio.Lock()
        self._last_source_refresh = float("-inf")
        self._source_task: asyncio.Task | None = None
        self._hevc_bridge: HevcBridge | None = None

    @property
    def force_hevc(self) -> bool:
        entry = getattr(self.coordinator, "entry", None)
        return bool(entry and entry.options.get(CONF_FORCE_HEVC, False))

    @property
    def source_is_hevc(self) -> bool:
        """The app route reports its codec; the cloud route depends on the option."""
        detect = getattr(self.coordinator, "stream_is_hevc", None)
        actual = detect(self.device_id) if detect is not None else None
        return self.force_hevc if actual is None else actual

    @property
    def use_stream_for_stills(self) -> bool:
        return True

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        """Serve the direct MJPEG fallback through the existing shared stream."""
        if not self.is_on or not self.camera_state.available:
            return None
        try:
            async with asyncio.timeout(10):
                if stream := await self.async_create_stream():
                    return await stream.async_get_image(width=width, height=height, wait_for_next_keyframe=False)
        except (HomeAssistantError, TimeoutError):
            pass
        return None

    @property
    def is_on(self) -> bool:
        return as_bool(self.camera_state.get("cameraFunction", "state")) is True

    async def async_turn_on(self) -> None:
        """Use the same confirmed privacy setting as the Qubo app."""
        await self.coordinator.async_write(self.device_id, "cameraFunction", "state", "enable")

    async def async_turn_off(self) -> None:
        await self.coordinator.async_write(self.device_id, "cameraFunction", "state", "disable")
        await self.async_stop_media()

    async def async_stop_media(self) -> None:
        """Stop the camera's media readers when privacy is enabled."""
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
        )

    def stream_diagnostic_data(self) -> dict:
        return self._hevc_bridge.diagnostic_data() if self._hevc_bridge else {"status": "not_started"}

    async def stream_source(self) -> str | None:
        if self._hevc_bridge is None:
            entry = getattr(self.coordinator, "entry", None)
            self._hevc_bridge = HevcBridge(
                self._ffmpeg_binary(),
                lambda: self.coordinator.async_stream_source(self.device_id),
                lambda source: self.coordinator.async_release_stream(self.device_id, source),
                h264_output=video_output_mode(entry.options if entry is not None else {}),
                force_hevc=self.force_hevc,
            )
        source = await self._hevc_bridge.async_start()
        if source:
            self._last_source_refresh = monotonic()
        return source

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if media := getattr(self.coordinator, "media", None):
            media.register_camera(self.device_id, self)

    @property
    def is_recording(self) -> bool:
        media = getattr(self.coordinator, "media", None)
        return media.state(self.device_id).recording if media is not None else False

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
        if media := getattr(self.coordinator, "media", None):
            media.unregister_camera(self.device_id)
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


class QuboRelayCamera(QuboCloudCamera):
    """Native HA WebRTC for one explicitly configured, existing relay source."""

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._relay: QuboRelayController | None = None
        self._attr_camera_entity_capabilities = CameraEntityCapabilities(
            two_way_audio=bool(coordinator.entry.options.get(CONF_RELAY_MICROPHONE, False))
        )

    def _controller(self) -> QuboRelayController:
        if self._relay is None:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            options = self.coordinator.entry.options
            self._relay = QuboRelayController(
                self.hass, async_get_clientsession(self.hass), options[CONF_RELAY_URL], options[CONF_RELAY_STREAM]
            )
        return self._relay

    async def async_handle_async_webrtc_offer(self, offer_sdp, session_id, send_message) -> None:
        if not self.is_on or not self.camera_state.available:
            send_message(WebRTCError("qubo_camera_unavailable", "Camera unavailable or privacy enabled"))
            return
        await self._controller().async_handle_offer(
            offer_sdp, session_id, send_message,
            ice_servers=self.async_get_webrtc_client_configuration().configuration.ice_servers,
        )

    async def async_on_webrtc_candidate(self, session_id, candidate) -> None:
        if self._relay is not None:
            await self._relay.async_on_candidate(session_id, candidate)

    @callback
    def close_webrtc_session(self, session_id) -> None:
        if self._relay is not None:
            self._relay.close_session(session_id)

    async def async_stop_media(self) -> None:
        if self._relay is not None:
            relay, self._relay = self._relay, None
            await relay.async_close()
        await super().async_stop_media()

    async def async_will_remove_from_hass(self) -> None:
        if self._relay is not None:
            relay, self._relay = self._relay, None
            await relay.async_close()
        await super().async_will_remove_from_hass()
