"""Encoder preflight, failure cleanup, and a real H.264 media round trip."""

import asyncio
import io
import os
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import av
import pytest

from custom_components.qubo_hcp01 import media


def h264_sample(width=1920, height=1080, frames=35):
    result = io.BytesIO()
    with av.open(result, mode="w", format="mpegts") as output:
        video = output.add_stream("libx264", rate=15)
        video.width, video.height, video.pix_fmt = width, height, "yuv420p"
        video.options = {"preset": "ultrafast", "tune": "zerolatency"}
        video.codec_context.gop_size = 30
        video.codec_context.max_b_frames = 0
        for i in range(frames):
            frame = av.VideoFrame(width, height, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.pts = i
            output.mux(video.encode(frame))
        output.mux(video.encode())
    return result.getvalue()


def test_generated_sample_is_decodable_and_wrong_size_or_invalid_data_rejected():
    assert media._inspect_h264_sample(h264_sample())[0] == "passed"
    assert media._inspect_h264_sample(h264_sample(2304, 1296))[0] != "passed"
    assert media._inspect_h264_sample(b"not a video")[0] != "passed"


@pytest.mark.parametrize("frames,valid", [(30, False), (31, True), (34, True), (35, True)])
def test_probe_accepts_a_short_encoder_drain_only_with_later_keyframes(frames, valid):
    assert (media._inspect_h264_sample(h264_sample(frames=frames))[0] == "passed") is valid


@pytest.mark.parametrize("options,expected", [
    ({}, "original"), ({"hardware_h264": True}, "pi4"),
    ({"hardware_h264": False}, "original"),
    ({"hardware_h264": True, "h264_output": "software"}, "software"),
    ({"hardware_h264": True, "h264_output": "original"}, "original"),
    ({"h264_output": "software"}, "software"),
])
def test_saved_output_selection_keeps_034_hardware_settings(options, expected):
    assert media.video_output_mode(options) == expected


@pytest.mark.parametrize("stderr,status", [
    (b"Unknown encoder 'h264_v4l2m2m'", "encoder_missing"),
    (b"Could not find a valid device", "device_unavailable"),
    (b"/dev/video11: Permission denied", "permission_denied"),
    (b"Device or resource busy", "device_busy"),
    (b"Cannot allocate memory", "memory_unavailable"),
    (b"No such filter: fps", "filters_unavailable"),
    (b"unclassified failure", "encoder_failed"),
])
async def test_probe_exports_only_allowlisted_failure_labels(monkeypatch, stderr, status):
    private = b" rtsps://private-host.invalid/user?token=private-secret-value"
    process = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(b"", stderr + private)))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    result = await media.async_probe_h264("ffmpeg-test", "pi4")
    assert result.as_dict() == {"output": "pi4", "status": status, "return_code": 1, "decoded_frames": None}
    assert "private" not in str(result.as_dict())


async def test_failed_probe_is_available_in_diagnostics_without_raw_stderr():
    from custom_components.qubo_hcp01.diagnostics import async_get_config_entry_diagnostics
    result = media.H264ProbeResult("pi4", "device_unavailable", 1).as_dict()
    entry = SimpleNamespace(options={"force_hevc": True}, runtime_data=SimpleNamespace(
        detection_listener=None, last_update_success=True, devices={}, video_preflight=result,
    ))
    data = await async_get_config_entry_diagnostics(None, entry)
    assert data["video_preflight"] == result
    assert data["h264_output"] == "original"
    assert data["hardware_h264"] is False


@pytest.mark.parametrize("returncode,data,valid", [
    (0, "h264", True), (1, "h264", False), (0, "invalid", False),
])
async def test_encoder_check_requires_a_decodable_1080p_result(monkeypatch, returncode, data, valid):
    process = SimpleNamespace(returncode=returncode, communicate=AsyncMock(return_value=(h264_sample() if data == "h264" else b"broken", None)))
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    assert ((await media.async_probe_h264("ffmpeg-test", "pi4")).status == "passed") is valid
    args = execute.await_args.args
    assert args[args.index("-i") + 1] == "color=c=black:s=1920x1080:r=15"
    assert "h264_v4l2m2m" in args
    assert "rtsps" not in " ".join(args)
    assert execute.await_args.kwargs["stderr"] == asyncio.subprocess.PIPE


async def test_failed_or_missing_binary_leaves_hardware_disabled(monkeypatch):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=FileNotFoundError))
    assert (await media.async_probe_h264("missing", "pi4")).status != "passed"


@pytest.mark.parametrize("cancel", [False, True])
async def test_probe_timeout_or_cancellation_kills_and_reaps_process(monkeypatch, cancel):
    started = asyncio.Event()
    async def communicate():
        started.set()
        await asyncio.Future()
    process = SimpleNamespace(returncode=None, communicate=communicate, kill=Mock(), wait=AsyncMock(return_value=-9))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    task = asyncio.create_task(media.async_probe_h264("ffmpeg-test", "pi4", timeout=0.01 if not cancel else 10))
    await started.wait()
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert (await task).status == "timed_out"
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


@pytest.mark.parametrize("output", ["pi4", "software"])
def test_3mp_filter_and_late_joining_headers_with_real_ffmpeg(output):
    binary = os.environ.get("QUBO_TEST_FFMPEG") or shutil.which("ffmpeg")
    if not binary:
        import imageio_ffmpeg
        binary = imageio_ffmpeg.get_ffmpeg_exe()
    args = media.ffmpeg_arguments(binary, "rtsps://example.invalid/not-opened", h264_output=output)
    # Use synthetic video and a software H.264 encoder on non-Pi test runners;
    # retain the production scaling, FPS, GOP, headers and MPEG-TS arguments.
    output_args = args[args.index("-i") + 2:]
    if output == "pi4":
        output_args[output_args.index("h264_v4l2m2m")] = "libx264"
        output_args[-3:-3] = ["-preset", "ultrafast"]
    else:
        assert output_args[output_args.index("-preset") + 1] == "superfast"
        assert output_args[output_args.index("-threads:v") + 1] == "2"
    output_args[-3:-3] = ["-frames:v", "35"]
    result = subprocess.run([
        binary, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=s=2304x1296:r=15", *output_args,
    ], capture_output=True, timeout=30, check=True)
    assert media._inspect_h264_sample(result.stdout) == ("passed", 35)
    with av.open(io.BytesIO(result.stdout), format="mpegts") as stream:
        video = stream.streams.video[0]
        assert video.codec_context.name == "h264"
        assert video.average_rate == 15
        frames = list(stream.decode(video))
        assert len(frames) == 35
        assert all((f.width, f.height) == (1920, 1080) for f in frames)
        assert sum(f.key_frame for f in frames) >= 2
    # A viewer can start at the second GOP and still obtain SPS/PPS and decode.
    with av.open(io.BytesIO(result.stdout), format="mpegts") as stream:
        packets = [packet for packet in stream.demux(video=0) if packet.is_keyframe]
        assert len(packets) >= 2
        decoder = av.CodecContext.create("h264", "r")
        frames = decoder.decode(av.Packet(bytes(packets[1]))) + decoder.decode(None)
        assert frames and frames[0].width == 1920
