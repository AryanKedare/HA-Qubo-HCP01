"""Exercise the actual HA camera class without opening a network stream."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import asyncio

from homeassistant.components.camera import CameraEntityFeature
import pytest

from custom_components.qubo_hcp01.camera import QuboCloudCamera
from custom_components.qubo_hcp01.state import Attribute, CameraState


async def test_camera_power_uses_privacy_api_and_closes_media_on_off():
    co = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})},
        async_write=AsyncMock(), last_update_success=True,
    )
    entity = QuboCloudCamera(co, "cam")
    entity.stream = SimpleNamespace(stop=AsyncMock())
    bridge = entity._hevc_bridge = SimpleNamespace(async_close=AsyncMock())
    await entity.async_turn_off()
    co.async_write.assert_awaited_once_with("cam", "cameraFunction", "state", "disable")
    entity.stream.stop.assert_awaited_once()
    bridge.async_close.assert_awaited_once()
    # State stays reported; accepting a write does not prove the device changed.
    assert entity.is_on
    await entity.async_turn_on()
    assert co.async_write.await_args.args == ("cam", "cameraFunction", "state", "enable")


async def test_camera_is_initialized_and_delegates_stream_open():
    co = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})},
        async_stream_source=AsyncMock(return_value="rtsps://example.invalid/session"),
        last_update_success=True,
    )
    entity = QuboCloudCamera(co, "cam")
    assert entity.access_tokens
    assert entity.use_stream_for_stills is True
    assert entity.supported_features == CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF
    assert entity.is_on is True
    assert entity.available is True
    assert entity.stream_options == {"rtsp_transport": "tcp", "use_wallclock_as_timestamps": True}
    assert await entity.stream_source() == "rtsps://example.invalid/session"
    co.async_stream_source.assert_awaited_once_with("cam")
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("disable")})
    assert entity.is_on is False
    entity.stream = SimpleNamespace(available=False)
    # A stopped stream must not block turning a privacy-disabled camera on.
    assert entity.available is True
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("enable")})
    assert entity.available is False
    entity.stream = None
    co.data["cam"] = CameraState()
    assert entity.available is False


async def test_cached_idle_stream_gets_a_new_authenticated_source(monkeypatch):
    co = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})},
        async_stream_source=AsyncMock(return_value="rtsps://example.invalid/new-session"),
        last_update_success=True,
    )
    entity = QuboCloudCamera(co, "cam")
    stream = SimpleNamespace(pyav_options={}, set_update_callback=Mock(), outputs=lambda: {}, update_source=Mock())
    entity.stream = stream
    monkeypatch.setattr("homeassistant.components.camera.Camera.async_create_stream", AsyncMock(return_value=stream))
    assert await entity.async_create_stream() is stream
    stream.update_source.assert_called_once_with("rtsps://example.invalid/new-session")
    assert stream.pyav_options["tls_verify"] == "1"
    assert stream.pyav_options["ca_file"]
    await entity.async_create_stream()
    assert co.async_stream_source.await_count == 1


async def test_failed_stream_source_is_renewed_once_and_removal_stops_it():
    co = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})},
        async_stream_source=AsyncMock(return_value="rtsps://example.invalid/replacement"),
        last_update_success=True,
    )
    entity = QuboCloudCamera(co, "cam")
    entity.hass = SimpleNamespace(async_create_task=asyncio.create_task)
    entity.async_write_ha_state = Mock()
    stream = SimpleNamespace(available=False, update_source=Mock(), set_update_callback=Mock(), stop=AsyncMock())
    entity.stream = stream
    entity._handle_stream_update()
    task = entity._source_task
    assert task is not None
    await task
    stream.update_source.assert_called_once_with("rtsps://example.invalid/replacement")
    entity._handle_stream_update()
    assert entity._source_task is task
    await entity.async_will_remove_from_hass()
    stream.stop.assert_awaited_once()


async def test_privacy_blocks_cached_stream_reuse():
    co = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("disable")})},
    )
    entity = QuboCloudCamera(co, "cam")
    entity.stream = SimpleNamespace()
    assert await entity.async_create_stream() is None


@pytest.mark.parametrize("output", ["original", "pi4", "software"])
async def test_force_hevc_uses_bridge_without_preminting_cloud_source(monkeypatch, output):
    co = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})},
        entry=SimpleNamespace(options={"force_hevc": True, "h264_output": output}),
        async_stream_source=AsyncMock(return_value="rtsps://example.invalid/session"),
        async_release_stream=AsyncMock(), last_update_success=True,
    )
    bridge = SimpleNamespace(async_start=AsyncMock(return_value="http://127.0.0.1:1234/private/stream.ts"), async_close=AsyncMock())
    factory = Mock(return_value=bridge)
    monkeypatch.setattr("custom_components.qubo_hcp01.camera.HevcBridge", factory)
    entity = QuboCloudCamera(co, "cam")
    entity._ffmpeg_binary = lambda: "ffmpeg"
    assert await entity.stream_source() == "http://127.0.0.1:1234/private/stream.ts"
    assert factory.call_args.kwargs == {"h264_output": output}
    co.async_stream_source.assert_not_awaited()
    assert await factory.call_args.args[1]() == "rtsps://example.invalid/session"
    await factory.call_args.args[2]("owned-source")
    co.async_release_stream.assert_awaited_once_with("cam", "owned-source")
    await entity.async_will_remove_from_hass()
    bridge.async_close.assert_awaited_once()
