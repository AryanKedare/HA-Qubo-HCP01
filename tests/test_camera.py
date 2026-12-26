"""Exercise the actual HA camera class without opening a network stream."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import asyncio

from homeassistant.components.camera import CameraEntityFeature
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.qubo_hcp01.camera import QuboCloudCamera, QuboRelayCamera, async_setup_entry
from custom_components.qubo_hcp01.state import Attribute, CameraState

LOCAL_SOURCE = "http://127.0.0.1:1234/private/stream.ts"


@pytest.fixture(autouse=True)
def bridge_factory(monkeypatch):
    bridge = SimpleNamespace(async_start=AsyncMock(return_value=LOCAL_SOURCE), async_close=AsyncMock())
    factory = Mock(return_value=bridge)
    monkeypatch.setattr("custom_components.qubo_hcp01.camera.HevcBridge", factory)
    monkeypatch.setattr(QuboCloudCamera, "_ffmpeg_binary", lambda _: "ffmpeg-test")
    return factory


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


async def test_direct_mjpeg_image_fallback_uses_shared_ha_stream(monkeypatch):
    co = SimpleNamespace(devices={"cam": SimpleNamespace(model="HCP01", name="Test")}, data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})}, last_update_success=True)
    entity = QuboCloudCamera(co, "cam")
    stream = SimpleNamespace(async_get_image=AsyncMock(return_value=b"jpeg"))
    create = AsyncMock(return_value=stream)
    monkeypatch.setattr(entity, "async_create_stream", create)
    assert await entity.async_camera_image(width=320, height=180) == b"jpeg"
    stream.async_get_image.assert_awaited_once_with(width=320, height=180, wait_for_next_keyframe=False)
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("disable")})
    assert await entity.async_camera_image() is None
    assert create.await_count == 1


@pytest.mark.parametrize("error", [HomeAssistantError("private source error"), TimeoutError()])
async def test_failed_mjpeg_fallback_returns_no_image_without_base_notimplemented(monkeypatch, error):
    co = SimpleNamespace(devices={"cam": SimpleNamespace(model="HCP01", name="Test")}, data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})}, last_update_success=True)
    entity = QuboCloudCamera(co, "cam")
    monkeypatch.setattr(entity, "async_create_stream", AsyncMock(side_effect=error))
    assert await entity.async_camera_image() is None


async def test_real_ha_mjpeg_fallback_does_not_raise_http_500(monkeypatch):
    import aiohttp
    from aiohttp import web
    co = SimpleNamespace(devices={"cam": SimpleNamespace(model="HCP01", name="Test")}, data={"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})}, last_update_success=True)
    entity = QuboCloudCamera(co, "cam")
    monkeypatch.setattr(entity, "async_create_stream", AsyncMock(side_effect=HomeAssistantError("source unavailable")))
    app = web.Application()
    app.router.add_get("/preview", entity.handle_async_mjpeg_stream)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{port}/preview") as response:
                assert response.status == 200
                assert await response.read() == b""
    finally:
        await runner.cleanup()


async def test_camera_is_initialized_and_defers_cloud_open_to_shared_bridge(bridge_factory):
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
    assert await entity.stream_source() == LOCAL_SOURCE
    co.async_stream_source.assert_not_awaited()
    assert bridge_factory.call_args.kwargs == {"h264_output": "original", "force_hevc": False}
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("disable")})
    assert entity.is_on is False
    entity.stream = SimpleNamespace(available=False)
    # A stopped stream must not block turning a privacy-disabled camera on.
    assert entity.available is True
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("enable")})
    # Keep controls and a fresh viewing attempt accessible after a media failure.
    assert entity.available is True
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
    stream.update_source.assert_called_once_with(LOCAL_SOURCE)
    assert stream.pyav_options["tls_verify"] == "1"
    assert stream.pyav_options["ca_file"]
    await entity.async_create_stream()
    co.async_stream_source.assert_not_awaited()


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
    stream.update_source.assert_called_once_with(LOCAL_SOURCE)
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
    assert factory.call_args.kwargs == {"h264_output": output, "force_hevc": True}
    co.async_stream_source.assert_not_awaited()
    assert await factory.call_args.args[1]() == "rtsps://example.invalid/session"
    await factory.call_args.args[2]("owned-source")
    co.async_release_stream.assert_awaited_once_with("cam", "owned-source")
    await entity.async_will_remove_from_hass()
    bridge.async_close.assert_awaited_once()


@pytest.mark.parametrize("microphone", [False, True])
async def test_only_selected_relay_camera_uses_native_webrtc(microphone):
    options = {"relay_url": "http://relay.invalid:1984", "relay_stream": "known_camera", "relay_camera": "cam", "relay_microphone": microphone}
    co = SimpleNamespace(entry=SimpleNamespace(options=options),
        devices={key: SimpleNamespace(model="HCP01", name=key) for key in ("cam", "other")})
    added = []
    await async_setup_entry(None, SimpleNamespace(runtime_data=co, options=options), lambda rows: added.extend(rows))
    assert type(added[0]) is QuboRelayCamera and type(added[1]) is QuboCloudCamera
    assert added[0].camera_entity_capabilities.two_way_audio is microphone
    assert added[1].camera_entity_capabilities.two_way_audio is False
    assert added[0]._supports_native_async_webrtc and not added[1]._supports_native_async_webrtc


async def test_relay_offer_is_privacy_gated_and_close_releases_sessions():
    co = SimpleNamespace(entry=SimpleNamespace(options={}),
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState({("cameraFunction", "state"): Attribute("disable")})})
    entity = QuboRelayCamera(co, "cam")
    relay = SimpleNamespace(async_handle_offer=AsyncMock(), async_on_candidate=AsyncMock(), close_session=Mock(), async_close=AsyncMock())
    entity._relay = relay
    send = Mock()
    await entity.async_handle_async_webrtc_offer("synthetic-offer", "session", send)
    relay.async_handle_offer.assert_not_awaited()
    assert send.call_args.args[0].code == "qubo_camera_unavailable"
    co.data["cam"] = CameraState({("cameraFunction", "state"): Attribute("enable")})
    entity.async_get_webrtc_client_configuration = Mock(return_value=SimpleNamespace(configuration=SimpleNamespace(ice_servers=[])))
    await entity.async_handle_async_webrtc_offer("synthetic-offer", "session", send)
    relay.async_handle_offer.assert_awaited_once_with("synthetic-offer", "session", send, ice_servers=[])
    await entity.async_on_webrtc_candidate("session", "synthetic-candidate")
    relay.async_on_candidate.assert_awaited_once_with("session", "synthetic-candidate")
    entity.close_webrtc_session("session")
    relay.close_session.assert_called_once_with("session")
    await entity.async_stop_media()
    relay.async_close.assert_awaited_once()
    assert entity._relay is None
