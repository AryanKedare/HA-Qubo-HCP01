"""PR #6 option placement, loopback ownership, and exact lease cleanup."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import pytest
from qubopy.models import LiveStreamUrl

from custom_components.qubo_hcp01.media import HevcBridge, ffmpeg_arguments


@pytest.mark.parametrize("force", [False, True])
def test_ffmpeg_arguments_match_pr6_and_keep_tls_verification(force):
    argv = ffmpeg_arguments("ffmpeg", "rtsps://example.invalid/signed", force_hevc=force)
    index = argv.index("-i")
    assert argv[argv.index("-tls_verify") + 1] == "1"
    assert argv[-3:] == ["-f", "mpegts", "pipe:1"]
    if force:
        assert argv[index - 2:index] == ["-c:v", "hevc"]
        assert argv.index("-copyinkf") > index
    else:
        assert "hevc" not in argv and "-copyinkf" not in argv


@pytest.mark.parametrize("source", ["file:///private/file", "http://example.invalid/video", "rtsps://"])
def test_only_cloud_rtsp_sources_are_accepted(source):
    with pytest.raises(ValueError):
        ffmpeg_arguments("ffmpeg", source)


async def connect(url):
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection(parsed.hostname, parsed.port)
    writer.write(f"GET {parsed.path} HTTP/1.0\r\nHost: {parsed.hostname}:{parsed.port}\r\n\r\n".encode())
    await writer.drain()
    return reader, writer


async def test_loopback_has_no_cloud_work_until_authenticated_consumer(monkeypatch):
    get_source = AsyncMock()
    release = AsyncMock()
    execute = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    bridge = HevcBridge("ffmpeg", get_source, release)
    url = await bridge.async_start()
    try:
        assert urlsplit(url).hostname == "127.0.0.1"
        get_source.assert_not_awaited()
        parsed = urlsplit(url)
        reader, writer = await connect(f"http://127.0.0.1:{parsed.port}/wrong")
        assert b"404 Not Found" in await asyncio.wait_for(reader.read(), 2)
        writer.close()
        await writer.wait_closed()
        execute.assert_not_awaited()
    finally:
        await bridge.async_close()
    release.assert_not_awaited()


async def test_http_bytes_are_remuxed_and_original_session_is_released(monkeypatch):
    source = LiveStreamUrl("rtsps://example.invalid/private-source", app_session_id="owned-session")
    process = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(side_effect=[b"\x47" + bytes(187), b""])), returncode=0)
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    release = AsyncMock()
    bridge = HevcBridge("ffmpeg", AsyncMock(return_value=source), release)
    url = await bridge.async_start()
    try:
        reader, writer = await connect(url)
        body = await asyncio.wait_for(reader.read(), 3)
        assert b"200 OK" in body and b"Content-Type: video/mp2t" in body
        assert body.endswith(b"\x47" + bytes(187))
        assert b"private-source" not in body
        argv = execute.await_args.args
        index = argv.index("-i")
        assert argv[index - 2:index] == ("-c:v", "hevc")
        release.assert_awaited_once_with(source)
        assert release.await_args.args[0].app_session_id == "owned-session"
        writer.close()
        await writer.wait_closed()
    finally:
        await bridge.async_close()


async def test_stalled_subprocess_is_terminated_and_released(monkeypatch):
    async def stalled_read(size):
        await asyncio.sleep(100)
    process = SimpleNamespace(stdout=SimpleNamespace(read=stalled_read), returncode=None, terminate=Mock(), wait=AsyncMock(return_value=0))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    release = AsyncMock()
    bridge = HevcBridge("ffmpeg", AsyncMock(return_value="rtsps://example.invalid/stream"), release, stall_timeout=0.02)
    url = await bridge.async_start()
    try:
        reader, writer = await connect(url)
        response = await asyncio.wait_for(reader.read(), 3)
        assert b"502 Bad Gateway" in response
        process.terminate.assert_called_once()
        release.assert_awaited_once()
        writer.close()
        await writer.wait_closed()
    finally:
        await bridge.async_close()


async def test_second_consumer_is_rejected_and_shutdown_cancels_owner(monkeypatch):
    started = asyncio.Event()
    async def source():
        started.set()
        return "rtsps://example.invalid/stream"
    async def stalled_read(size):
        await asyncio.sleep(100)
    process = SimpleNamespace(stdout=SimpleNamespace(read=stalled_read), returncode=None, terminate=Mock(), wait=AsyncMock(return_value=0))
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    release = AsyncMock()
    bridge = HevcBridge("ffmpeg", source, release)
    url = await bridge.async_start()
    reader1, writer1 = await connect(url)
    await asyncio.wait_for(started.wait(), 2)
    reader2, writer2 = await connect(url)
    assert b"409 Conflict" in await asyncio.wait_for(reader2.read(), 2)
    writer2.close()
    await writer2.wait_closed()
    await bridge.async_close()
    process.terminate.assert_called_once()
    release.assert_awaited_once()
    assert len(bridge._clients) == 0
    writer1.close()
    await writer1.wait_closed()
