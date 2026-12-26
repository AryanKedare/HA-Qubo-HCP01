"""Local clip lifecycle, privacy gates, bounded FFmpeg and restart retention."""

import asyncio
from datetime import datetime, timedelta, timezone
import io
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import av
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.qubo_hcp01 import recordings
from custom_components.qubo_hcp01.recordings import QuboMediaRecorder, recording_arguments
from custom_components.qubo_hcp01.state import CameraState, Detection


def small_mp4():
    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=15)
        stream.width, stream.height, stream.pix_fmt = 128, 96, "yuv420p"
        stream.options = {"preset": "ultrafast", "tune": "zerolatency"}
        frame = av.VideoFrame(128, 96, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        frame.pts = 0
        container.mux(stream.encode(frame))
        container.mux(stream.encode())
    return output.getvalue()


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    async def executor(function, *args):
        return await asyncio.to_thread(function, *args)
    entry = SimpleNamespace(entry_id="test-entry", options={"force_hevc": True, "clip_duration": 10})
    def update_entry(target, *, options):
        target.options = options
    hass = SimpleNamespace(
        config=SimpleNamespace(media_dirs={"local": str(tmp_path.resolve())}),
        async_add_executor_job=executor,
        async_create_task=lambda coro, *args: asyncio.create_task(coro),
        async_create_background_task=lambda coro, *args: asyncio.create_task(coro),
        config_entries=SimpleNamespace(async_update_entry=update_entry),
        bus=SimpleNamespace(async_fire=Mock()),
    )
    co = SimpleNamespace(_closed=False, async_update_listeners=Mock(), devices={"cam": None, "second": None})
    value = QuboMediaRecorder(hass, co, entry)
    cam = SimpleNamespace(
        entity_id="camera.test", is_on=True, force_hevc=True, source_is_hevc=True, camera_state=CameraState(),
        async_write_ha_state=Mock(),
        stream_source=AsyncMock(return_value="http://127.0.0.1:1234/private/stream.ts"),
    )
    value.register_camera("cam", cam)
    monkeypatch.setattr(recordings, "async_track_time_interval", lambda *args: Mock())
    value._ffmpeg_binary = lambda: "test-ffmpeg"
    await value.async_setup()
    assert value.ready
    yield value
    await value.async_close()


def fake_process(monkeypatch, *, payload=None, block=False, returncode=0):
    started = asyncio.Event()
    release = asyncio.Event()
    process = SimpleNamespace(returncode=None)
    async def execute(*args, **kwargs):
        process.args = args
        process.output = Path(args[-1])
        started.set()
        return process
    async def wait():
        if block:
            await release.wait()
        if process.returncode is None:
            if payload is not None:
                process.output.write_bytes(payload)
            process.returncode = returncode
        return process.returncode
    def terminate():
        process.returncode = -15
        release.set()
    process.wait = wait
    process.terminate = Mock(side_effect=terminate)
    process.kill = Mock(side_effect=terminate)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    return process, started, release


async def test_manual_clip_commits_valid_video_and_emits_only_media_reference(manager, monkeypatch):
    process, started, _ = fake_process(monkeypatch, payload=small_mp4())
    assert manager.start_recording("cam")
    task = manager._tasks["cam"]
    await task
    state = manager.state("cam")
    assert state.status == "saved" and not state.recording
    assert manager._library.stats()["count"] == 1
    assert state.last_video.kind == "manual"
    args = process.args
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-t") + 1] == "10"
    assert int(args[args.index("-fs") + 1]) <= 256 * 1024 * 1024
    event, data = manager.hass.bus.async_fire.call_args.args
    assert event == "qubo_hcp01_media_saved"
    assert data["camera_entity_id"] == "camera.test"
    assert data["media_content_id"].startswith("media-source://media_source/local/qubo_hcp01/")
    assert "private/stream.ts" not in str(data)


async def test_detection_clips_are_singleflight_and_dont_block_events(manager, monkeypatch):
    process, started, release = fake_process(monkeypatch, payload=small_mp4(), block=True)
    event = Detection("person", datetime.now(timezone.utc), ("cam", "time", "person"))
    manager.on_detections("cam", (event,))
    await started.wait()
    task = manager._tasks["cam"]
    manager.on_detections("cam", (event,))
    assert manager._tasks["cam"] is task
    manager.cameras["cam"].stream_source.assert_awaited_once()
    release.set()
    await task
    assert manager.state("cam").last_video.kind == "person"


async def test_other_events_do_not_start_motion_clips(manager):
    manager.on_detections("cam", (SimpleNamespace(kind="stream_started"),))
    assert not manager._tasks
    manager.cameras["cam"].stream_source.assert_not_awaited()


async def test_recording_switch_is_per_camera_and_manual_record_remains_available(manager, monkeypatch):
    await manager.async_set_enabled("cam", False)
    assert not manager.enabled_for("cam") and manager.enabled_for("second")
    manager.on_detections("cam", (SimpleNamespace(kind="motion"),))
    assert not manager._tasks
    fake_process(monkeypatch, payload=small_mp4())
    assert manager.start_recording("cam")
    await manager._tasks["cam"]
    assert manager.state("cam").last_video.kind == "manual"
    manager.entry.options = {"record_detections": False}
    await manager.async_set_enabled("cam", True)
    assert manager.enabled_for("cam") and not manager.enabled_for("second")


async def test_disable_cancels_an_automatic_clip_and_discards_partial(manager, monkeypatch):
    process, started, _ = fake_process(monkeypatch, payload=small_mp4(), block=True)
    manager.on_detections("cam", (SimpleNamespace(kind="motion"),))
    await started.wait()
    task = manager._tasks["cam"]
    await manager.async_set_enabled("cam", False)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager._library.stats()["count"] == 0
    assert not process.output.exists()
    process.terminate.assert_called_once()


@pytest.mark.parametrize("bad_video,returncode", [(True, 0), (False, 1)])
async def test_failed_clips_are_not_registered(manager, monkeypatch, bad_video, returncode):
    fake_process(monkeypatch, payload=b"broken" if bad_video else small_mp4(), returncode=returncode)
    manager.start_recording("cam")
    await manager._tasks["cam"]
    assert manager.state("cam").status == "recording_failed"
    assert manager._library.stats()["count"] == 0
    assert not list(manager._library.root.glob("**/*.mp4"))


async def test_privacy_or_unavailable_camera_prevents_all_media_requests(manager):
    manager.cameras["cam"].is_on = False
    with pytest.raises(HomeAssistantError, match="privacy"):
        manager.start_recording("cam")
    with pytest.raises(HomeAssistantError, match="privacy"):
        await manager.async_capture("cam")
    manager.cameras["cam"].stream_source.assert_not_awaited()


async def test_snapshot_is_saved_and_five_day_cleanup_removes_old_owned_media(manager, monkeypatch):
    monkeypatch.setattr(recordings, "async_get_image", AsyncMock(return_value=SimpleNamespace(content=b"synthetic-image")))
    await manager.async_capture("cam")
    assert manager.state("cam").last_snapshot.kind == "snapshot"
    old = await manager.hass.async_add_executor_job(
        manager._library.save_snapshot, "cam", b"old-owned-image", datetime.now(timezone.utc) - timedelta(days=6)
    )
    await manager._async_cleanup()
    assert manager._library.stats()["count"] == 1
    assert not (manager._library.root / old.relative_path).exists()


def test_recording_arguments_reject_external_sources_and_invalid_bounds(tmp_path):
    with pytest.raises(ValueError):
        recording_arguments("ffmpeg", "https://example.invalid/video", tmp_path / "file.mp4", 30, 1024, hevc=False)
    with pytest.raises(ValueError):
        recording_arguments("ffmpeg", "http://127.0.0.1/local", tmp_path / "file.mp4", 121, 1024, hevc=False)


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_actual_ffmpeg_copies_local_video_into_playable_bounded_mp4(tmp_path, codec):
    import imageio_ffmpeg

    # CI selects Ubuntu's maintained FFmpeg. The imageio Linux static binary
    # crashes during these HTTP recording round trips; retain the full test
    # against the distribution executable rather than skipping either codec.
    binary = os.environ.get("QUBO_TEST_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe()
    video_encoder = "libx264" if codec == "h264" else "libx265"
    encoder_options = [] if codec == "h264" else ["-x265-params", "pools=1:frame-threads=1:log-level=error"]
    generated = subprocess.run([
        binary, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=s=128x96:r=15",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
        "-t", "1", "-c:v", video_encoder, "-preset", "ultrafast", *encoder_options,
        "-c:a", "aac", "-ac", "1", "-f", "mpegts", "pipe:1",
    ], capture_output=True, timeout=30, check=True).stdout
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Content-Length", str(len(generated)))
            self.end_headers()
            self.wfile.write(generated)
        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        path = tmp_path / "bounded.partial.mp4"
        source = f"http://127.0.0.1:{server.server_port}/synthetic.ts"
        args = recording_arguments(binary, source, path, 10, 512 * 1024, hevc=codec == "hevc")
        subprocess.run(args, capture_output=True, timeout=30, check=True)
        assert path.stat().st_size < 512 * 1024
        assert recordings._valid_recording(path)
        with av.open(str(path)) as container:
            assert container.streams.video[0].codec_context.name == codec
            audio = container.streams.audio[0].codec_context
            assert audio.name == "aac" and audio.sample_rate == 16000
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
