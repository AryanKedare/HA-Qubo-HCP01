"""Dependency-free regression tests using small HA boundary doubles.

These exercise our lifecycle and coordination logic, not HA's media pipeline.
Run: python -m unittest discover -s tests -v
"""
import asyncio
from enum import IntFlag
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "qubo_doorbell"


class Features(IntFlag):
    ON_OFF = 1
    STREAM = 2


class Entity:
    def async_write_ha_state(self):
        pass

    async def async_will_remove_from_hass(self):
        pass


class Camera(Entity):
    def __init__(self):
        self.stream = None
        self.stream_options = {}

    async def async_create_stream(self):
        if self.stream is None:
            # Use the HA method name, so misnaming it async_stream_source fails.
            source = await self.stream_source()
            if not source:
                return None
            self.stream = types.SimpleNamespace(
                _thread=None, stop=AsyncMock(), update_source=Mock(),
                get_diagnostics=Mock(return_value={"worker_error": 0}),
                available=True,
                dynamic_stream_settings=types.SimpleNamespace(preload_stream=False),
            )
        return self.stream

    async def stream_source(self):
        return None


class StreamUrl(str):
    app_session_id = "owned-session"


class HomeAssistantError(Exception):
    pass


def module(name, **attrs):
    result = types.ModuleType(name)
    result.__dict__.update(attrs)
    return result


def load_modules():
    package = "custom_components.qubo_doorbell"
    stubs = {
        "custom_components": module("custom_components", __path__=[]),
        package: module(package, __path__=[str(ROOT)]),
        "homeassistant": module("homeassistant", __path__=[]),
        "homeassistant.components": module("homeassistant.components", __path__=[]),
        "homeassistant.components.camera": module("camera", Camera=Camera, CameraEntityFeature=Features),
        "homeassistant.config_entries": module("config_entries", ConfigEntry=object),
        "homeassistant.core": module("core", HomeAssistant=object, callback=lambda fn: fn),
        "homeassistant.exceptions": module("exceptions", HomeAssistantError=HomeAssistantError),
        "homeassistant.helpers": module("helpers", __path__=[]),
        "homeassistant.helpers.entity": module("entity", Entity=Entity),
        "homeassistant.helpers.device_registry": module("device_registry", DeviceInfo=dict),
        "homeassistant.helpers.entity_platform": module("entity_platform", AddEntitiesCallback=object),
        "homeassistant.util": module("util", dt=types.SimpleNamespace()),
        f"{package}.history": module("history", async_save_clip_to_history=AsyncMock(), async_save_to_history=AsyncMock()),
    }
    loaded = {}
    with patch.dict(sys.modules, stubs):
        for name in ("const", "entity", "camera", "motion"):
            spec = importlib.util.spec_from_file_location(f"{package}.{name}", ROOT / f"{name}.py")
            obj = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = obj
            spec.loader.exec_module(obj)
            loaded[name] = obj
    return loaded


MODULES = load_modules()
camera = MODULES["camera"]
motion = MODULES["motion"]
const = MODULES["const"]


class CameraTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = types.SimpleNamespace(
            info=types.SimpleNamespace(uuid="test-device", name="Doorbell", model="HCD04C", device_type="doorbell"),
            start_stream=AsyncMock(return_value=StreamUrl("rtsps://example.invalid/live?token=private")),
            stop_stream=AsyncMock(return_value=False),
            _ha_user_app_id="paired-mobile_test-device",
        )
        self.camera = camera.QuboLiveCamera("test-entry", self.device)

    async def test_device_link_and_tcp_transport(self):
        self.assertEqual(self.camera._attr_unique_id, "test-device_live_stream")
        self.assertEqual(self.camera._attr_device_info["identifiers"], {("qubo_doorbell", "test-device")})
        self.assertEqual(self.camera.stream_options, {
            "rtsp_transport": "tcp",
            "use_wallclock_as_timestamps": True,
        })
        self.assertEqual(self.camera._user_app_id, "paired-mobile_test-device")
        self.device.start_stream.assert_not_awaited()

    async def test_initial_requests_share_stream_before_worker_starts(self):
        first, second = await asyncio.gather(self.camera.async_create_stream(), self.camera.async_create_stream())
        self.assertIs(first, second)
        self.device.start_stream.assert_awaited_once_with(quality="high", user_app_id="paired-mobile_test-device")
        self.assertTrue(self.camera.has_active_viewer)

    async def test_running_worker_is_reused_after_startup_grace(self):
        first = await self.camera.async_create_stream()
        first._thread = Mock(is_alive=Mock(return_value=True))
        self.camera._stream_requested_at = float("-inf")
        self.assertIs(first, await self.camera.async_create_stream())
        self.device.start_stream.assert_awaited_once()

    async def test_failed_worker_with_live_thread_gets_fresh_url(self):
        """A Qubo 404/DTS error must not pin HA to its expired RTSPS URL."""
        stream = await self.camera.async_create_stream()
        stream._thread = Mock(is_alive=Mock(return_value=True))
        stream.get_diagnostics.return_value = {"worker_error": 1}
        self.assertFalse(self.camera.has_active_viewer)

        self.assertIs(stream, await self.camera.async_create_stream())
        stream.stop.assert_awaited_once()
        stream.update_source.assert_called_once()
        self.assertEqual(self.device.start_stream.await_count, 2)
        self.device.stop_stream.assert_awaited_once_with(
            app_session_id="owned-session",
            quality="high",
            user_app_id="paired-mobile_test-device",
        )
        self.assertTrue(self.camera.has_active_viewer)

    async def test_unavailable_worker_refreshes_after_startup_grace(self):
        stream = await self.camera.async_create_stream()
        stream._thread = Mock(is_alive=Mock(return_value=True))
        stream.available = False
        self.camera._stream_requested_at = float("-inf")
        self.assertFalse(self.camera.has_active_viewer)
        self.assertIs(stream, await self.camera.async_create_stream())
        self.assertEqual(self.device.start_stream.await_count, 2)

    async def test_idle_worker_gets_fresh_url(self):
        first = await self.camera.async_create_stream()
        self.camera._stream_requested_at = float("-inf")
        self.assertIs(first, await self.camera.async_create_stream())
        first.stop.assert_awaited_once()
        first.update_source.assert_called_once()
        self.assertEqual(self.device.start_stream.await_count, 2)

    async def test_off_stops_consumer_and_on_allows_reconnect(self):
        first = await self.camera.async_create_stream()
        await self.camera.async_turn_off()
        first.stop.assert_awaited_once()
        self.device.stop_stream.assert_awaited_once_with(
            app_session_id="owned-session", quality="high", user_app_id="paired-mobile_test-device"
        )
        self.assertFalse(self.camera.is_on)
        self.assertIsNone(await self.camera.async_create_stream())
        await self.camera.async_turn_on()
        self.assertIsNotNone(await self.camera.async_create_stream())
        self.assertEqual(self.device.start_stream.await_count, 2)

    async def test_off_forces_preloaded_worker_to_stop(self):
        stream = await self.camera.async_create_stream()
        stream.dynamic_stream_settings.preload_stream = True
        await self.camera.async_turn_off()
        self.assertFalse(stream.dynamic_stream_settings.preload_stream)
        stream.stop.assert_awaited_once()

    async def test_idle_renewal_uses_owned_session_id(self):
        await self.camera.async_create_stream()
        self.camera._stream_requested_at = float("-inf")
        await self.camera.async_create_stream()
        self.device.stop_stream.assert_awaited_once_with(
            app_session_id="owned-session", quality="high", user_app_id="paired-mobile_test-device"
        )

    async def test_direct_homekit_requests_do_not_steal_ongoing_stream(self):
        await self.camera.async_create_stream()
        with self.assertRaises(HomeAssistantError):
            await self.camera.stream_source()
        self.device.start_stream.assert_awaited_once()

    async def test_repeated_direct_homekit_requests_do_not_self_block(self):
        """HomeKit retries source acquisition before we see viewer teardown."""
        first = await self.camera.stream_source()
        self.assertTrue(self.camera.has_active_viewer)
        second = await self.camera.stream_source()
        self.assertEqual(first, second)
        self.assertEqual(self.device.start_stream.await_count, 2)
        self.device.stop_stream.assert_awaited_once_with(
            app_session_id="owned-session", quality="high", user_app_id="paired-mobile_test-device"
        )
        self.assertTrue(self.camera._source_is_direct)

    async def test_concurrent_direct_homekit_requests_are_serialized(self):
        first, second = await asyncio.gather(
            self.camera.stream_source(), self.camera.stream_source()
        )
        self.assertEqual(first, second)
        self.assertEqual(self.device.start_stream.await_count, 2)
        self.device.stop_stream.assert_awaited_once()

    async def test_ha_view_replaces_old_direct_homekit_source(self):
        await self.camera.stream_source()
        self.assertTrue(self.camera._source_is_direct)
        stream = await self.camera.async_create_stream()
        self.assertIsNotNone(stream)
        self.assertEqual(self.device.start_stream.await_count, 2)
        self.assertFalse(self.camera._source_is_direct)

    async def test_direct_homekit_source_replaces_idle_ha_source(self):
        stream = await self.camera.async_create_stream()
        self.camera._stream_requested_at = float("-inf")
        await self.camera.stream_source()
        self.assertTrue(self.camera._source_is_direct)
        await self.camera.async_create_stream()
        self.assertEqual(self.device.start_stream.await_count, 3)
        stream.update_source.assert_called_once()

    async def test_error_does_not_expose_signed_url(self):
        self.device.start_stream.side_effect = RuntimeError("rtsps://example.invalid/?token=private")
        with self.assertLogs(camera._LOGGER, level="WARNING") as logs:
            with self.assertRaises(HomeAssistantError) as error:
                await self.camera.async_create_stream()
        self.assertNotIn("private", str(error.exception) + str(logs.output))
        self.assertFalse(self.camera.has_active_viewer)

    async def test_empty_url_is_rejected(self):
        self.device.start_stream.return_value = None
        with self.assertRaises(HomeAssistantError):
            await self.camera.async_create_stream()
        self.assertIsNone(self.camera.stream)

    async def test_cancelled_start_releases_reservation(self):
        self.device.start_stream.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.camera.async_create_stream()
        self.assertFalse(self.camera.has_active_viewer)

    async def test_thumbnail_reads_saved_photo_without_opening_video(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test-device_last_visitor.jpg"
            path.write_bytes(b"visitor-image")

            async def executor(fn):
                return fn()

            self.camera.hass = types.SimpleNamespace(
                config=types.SimpleNamespace(path=lambda *parts: str(path)),
                async_add_executor_job=executor,
            )
            self.assertEqual(await self.camera.async_camera_image(), b"visitor-image")
            path.unlink()
            self.assertIsNone(await self.camera.async_camera_image())
        self.device.start_stream.assert_not_awaited()

    async def test_unload_never_stops_an_unowned_motion_stream(self):
        await self.camera.async_will_remove_from_hass()
        self.device.stop_stream.assert_not_awaited()
        self.assertFalse(hasattr(self.device, "_ha_live_camera"))

    async def test_motion_capture_and_live_start_are_mutually_exclusive(self):
        entry = types.SimpleNamespace(options={const.CONF_HISTORY_ENABLED: True, const.CONF_MOTION_SNAPSHOTS: True})
        tasks = Mock(side_effect=lambda coro, *args: coro.close())
        capture = motion.MotionCapture(types.SimpleNamespace(async_create_background_task=tasks), entry, self.device)
        capture._last_grab = capture._last_ring = capture._last_viewer = float("-inf")
        event = {"device_uuid": "test-device", "service": "recordingControl", "event_name": "stateChanged", "parameters": {"cause": "MOTION_DETECTED"}}
        self.camera._starting = True
        capture.handle(event)
        tasks.assert_not_called()
        self.camera._starting = False
        capture.handle(event)
        tasks.assert_called_once()
        self.assertTrue(capture._busy)
        with self.assertRaises(HomeAssistantError):
            await self.camera.stream_source()
        self.device.start_stream.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
