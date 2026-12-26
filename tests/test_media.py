"""PR #6 option placement, loopback ownership, and exact lease cleanup."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

import pytest
from qubopy.models import LiveStreamUrl
from homeassistant.exceptions import HomeAssistantError

from custom_components.qubo_hcp01.media import HevcBridge, ffmpeg_arguments


@pytest.mark.parametrize("force", [False, True])
def test_ffmpeg_arguments_match_pr6_and_keep_tls_verification(force):
    argv = ffmpeg_arguments("ffmpeg", "rtsps://example.invalid/signed", force_hevc=force)
    index = argv.index("-i")
    assert argv[argv.index("-tls_verify") + 1] == "1"
    assert argv[-3:] == ["-f", "mpegts", "pipe:1"]
    assert argv[argv.index("-mpegts_flags") + 1] == "+pat_pmt_at_frames"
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


@pytest.mark.parametrize("output", ["original", "pi4", "software"])
async def test_http_bytes_are_remuxed_and_original_session_is_released(monkeypatch, output):
    source = LiveStreamUrl("rtsps://example.invalid/private-source", app_session_id="owned-session")
    process = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(side_effect=[b"\x47" + bytes(187), b""])), returncode=0)
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    release = AsyncMock()
    bridge = HevcBridge("ffmpeg", AsyncMock(return_value=source), release, h264_output=output)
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
        assert ("h264_v4l2m2m" in argv) is (output == "pi4")
        assert ("libx264" in argv) is (output == "software")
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


async def test_two_consumers_share_single_cloud_session_and_receive_video(monkeypatch):
    started = asyncio.Event()
    deliver = asyncio.Event()
    chunks = [b"\x47" + bytes(187), b""]

    async def read(_size):
        started.set()
        await deliver.wait()
        return chunks.pop(0)

    source = LiveStreamUrl("rtsps://example.invalid/stream", app_session_id="shared-session")
    process = SimpleNamespace(stdout=SimpleNamespace(read=read), returncode=0)
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    get_source = AsyncMock(return_value=source)
    release = AsyncMock()
    bridge = HevcBridge("ffmpeg", get_source, release)
    url = await bridge.async_start()

    async def wait_for_two_viewers():
        while len(bridge._subscribers) < 2:
            await asyncio.sleep(0.001)

    try:
        reader1, writer1 = await connect(url)
        await asyncio.wait_for(started.wait(), 2)
        reader2, writer2 = await connect(url)
        await asyncio.wait_for(wait_for_two_viewers(), 2)
        deliver.set()
        responses = await asyncio.wait_for(
            asyncio.gather(reader1.read(), reader2.read()), 3
        )
        for response in responses:
            assert b"200 OK" in response
            assert b"Content-Type: video/mp2t" in response
            assert response.endswith(b"\x47" + bytes(187))
            assert b"409 Conflict" not in response
        get_source.assert_awaited_once()
        execute.assert_awaited_once()
        release.assert_awaited_once_with(source)
        writer1.close()
        writer2.close()
        await writer1.wait_closed()
        await writer2.wait_closed()
    finally:
        await bridge.async_close()


async def test_shutdown_cancels_shared_producer_and_releases_lease(monkeypatch):
    started = asyncio.Event()

    async def stalled_read(size):
        started.set()
        await asyncio.sleep(100)

    process = SimpleNamespace(
        stdout=SimpleNamespace(read=stalled_read),
        returncode=None,
        terminate=Mock(),
        wait=AsyncMock(return_value=0),
    )
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    release = AsyncMock()
    get_source = AsyncMock(return_value="rtsps://example.invalid/stream")
    bridge = HevcBridge("ffmpeg", get_source, release)
    url = await bridge.async_start()
    reader1, writer1 = await connect(url)
    await asyncio.wait_for(started.wait(), 2)
    reader2, writer2 = await connect(url)

    async def wait_for_two_viewers():
        while len(bridge._subscribers) < 2:
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait_for_two_viewers(), 2)
    await bridge.async_close()
    process.terminate.assert_called_once()
    release.assert_awaited_once()
    get_source.assert_awaited_once()
    execute.assert_awaited_once()
    assert len(bridge._clients) == 0
    assert len(bridge._subscribers) == 0
    writer1.close()
    writer2.close()
    await writer1.wait_closed()
    await writer2.wait_closed()


async def test_new_viewer_waits_for_cancelled_producer_cleanup(monkeypatch):
    """Late HomeKit viewers must not inherit the previous producer's EOF."""
    started = asyncio.Event()
    release_entered = asyncio.Event()
    allow_release = asyncio.Event()
    source = "rtsps://example.invalid/stream"

    async def stalled_read(size):
        started.set()
        await asyncio.sleep(100)

    first = SimpleNamespace(
        stdout=SimpleNamespace(read=stalled_read),
        returncode=None,
        terminate=Mock(),
        wait=AsyncMock(return_value=0),
    )
    second = SimpleNamespace(
        stdout=SimpleNamespace(
            read=AsyncMock(side_effect=[b"\x47" + bytes(187), b""])
        ),
        returncode=0,
    )
    execute = AsyncMock(side_effect=[first, second])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)

    release_count = 0

    async def release(_source):
        nonlocal release_count
        release_count += 1
        if release_count == 1:
            release_entered.set()
            await allow_release.wait()

    get_source = AsyncMock(return_value=source)
    bridge = HevcBridge("ffmpeg", get_source, release)
    url = await bridge.async_start()

    try:
        reader1, writer1 = await connect(url)
        await asyncio.wait_for(started.wait(), 2)
        bridge._producer.cancel()
        await asyncio.wait_for(release_entered.wait(), 2)

        reader2, writer2 = await connect(url)
        read_second = asyncio.create_task(reader2.read())
        await asyncio.sleep(0)
        # The old producer is still releasing its lease; the new reader
        # must not join its final EOF notification.
        assert not read_second.done()
        allow_release.set()
        response = await asyncio.wait_for(read_second, 3)
        assert b"200 OK" in response
        assert response.endswith(b"\x47" + bytes(187))
        assert get_source.await_count == 2
        assert execute.await_count == 2
        assert release_count == 2
        writer1.close()
        writer2.close()
        await writer1.wait_closed()
        await writer2.wait_closed()
        await asyncio.wait_for(reader1.read(), 2)
    finally:
        allow_release.set()
        await bridge.async_close()


def test_homekit_reader_has_bounded_burst_capacity():
    """HomeKit transcoding startup should not immediately overflow the queue."""
    bridge = HevcBridge("ffmpeg", AsyncMock(), AsyncMock())
    assert 8 < bridge._QUEUE_SIZE <= 128
    subscriber = asyncio.Queue(maxsize=bridge._QUEUE_SIZE)
    bridge._subscribers.add(subscriber)
    for _ in range(32):
        bridge._broadcast(b"\x47" + bytes(187))
    assert subscriber in bridge._subscribers
    assert subscriber.qsize() == 32


async def test_failed_source_is_shared_and_retries_are_bounded(monkeypatch, caplog):
    clock = [100.0]
    monkeypatch.setattr("custom_components.qubo_hcp01.media.monotonic", lambda: clock[0])
    source = AsyncMock(side_effect=HomeAssistantError("https://secret.invalid/token signed-secret"))
    bridge = HevcBridge("ffmpeg", source, AsyncMock())
    url = await bridge.async_start()

    async def request():
        reader, writer = await connect(url)
        try:
            return await asyncio.wait_for(reader.read(), 2)
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        for attempt, delay in enumerate([5, 10, 20, 40, 60, 60, 60], 1):
            response = await request()
            assert b"502 Bad Gateway" in response
            data = bridge.diagnostic_data()
            assert data["retry_in_seconds"] == delay
            assert data["last_failure"]["reason"] == "source_error"
            assert source.await_count == attempt
            blocked = await asyncio.gather(*(request() for _ in range(3)))
            assert all(b"503 Service Unavailable" in r and b"Retry-After:" in r for r in blocked)
            assert source.await_count == attempt
            clock[0] += delay + 1
        assert all(secret not in caplog.text + repr(bridge.diagnostic_data()) for secret in ("secret.invalid", "signed-secret"))
    finally:
        await bridge.async_close()


async def test_next_viewer_recovers_after_retry_deadline(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("custom_components.qubo_hcp01.media.monotonic", lambda: clock[0])
    source = LiveStreamUrl("rtsps://example.invalid/new", app_session_id="new-session")
    get_source = AsyncMock(side_effect=[HomeAssistantError("offline"), source])
    release = AsyncMock()
    chunks = [b"\x47" + bytes(187)]

    async def read(size):
        if chunks:
            return chunks.pop()
        await asyncio.sleep(100)

    process = SimpleNamespace(stdout=SimpleNamespace(read=read), returncode=None, terminate=Mock(), wait=AsyncMock(return_value=0))
    execute = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    bridge = HevcBridge("ffmpeg", get_source, release)
    url = await bridge.async_start()
    writers = []
    try:
        reader, writer = await connect(url)
        writers.append(writer)
        assert b"502 Bad Gateway" in await asyncio.wait_for(reader.read(), 2)
        clock[0] += 6
        reader, writer = await connect(url)
        writers.append(writer)
        assert b"200 OK" in await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
        assert (await asyncio.wait_for(reader.readexactly(188), 2)).startswith(b"\x47")
        assert bridge.diagnostic_data()["status"] == "streaming"
        assert bridge.diagnostic_data()["consecutive_failures"] == 0
        assert bridge.diagnostic_data()["last_failure"] is None
        assert get_source.await_count == 2
        execute.assert_awaited_once()
    finally:
        await bridge.async_close()
        for writer in writers:
            writer.close()
            await writer.wait_closed()
    release.assert_awaited_once_with(source)


async def test_second_cancel_does_not_interrupt_the_lease_release():
    """Closing right after the last viewer left used to skip the release."""
    released = []
    started, terminated, exited = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Process:
        returncode = None
        stdout = SimpleNamespace(read=lambda _size: asyncio.Event().wait())

        def terminate(self):
            terminated.set()

        async def wait(self):
            await exited.wait()

    async def spawn(*_args, **_kwargs):
        started.set()
        return Process()

    async def release(source):
        released.append(source)

    bridge = HevcBridge("ffmpeg", AsyncMock(return_value="rtsps://example.invalid/stream"), release)
    bridge._subscribers.add(asyncio.Queue())
    with patch("custom_components.qubo_hcp01.media.asyncio.create_subprocess_exec", spawn):
        bridge._producer = asyncio.create_task(bridge._pump_shared())
        await started.wait()
        await asyncio.sleep(0)
        bridge._cancel_producer()
        await terminated.wait()
        closing = asyncio.create_task(bridge.async_close())
        await asyncio.sleep(0)
        exited.set()
        await closing
    assert released == ["rtsps://example.invalid/stream"]


async def test_close_ends_a_connected_viewer_and_releases_its_lease(tmp_path):
    """wait_closed() waits for open connections, so viewers must be ended first."""
    binary = tmp_path / "ffmpeg"
    binary.write_text("#!/bin/sh\nwhile :; do echo 0123456789; sleep 0.02; done\n")
    binary.chmod(0o700)
    source = LiveStreamUrl("rtsps://example.invalid/stream", app_session_id="owned")
    release = AsyncMock()
    bridge = HevcBridge(str(binary), AsyncMock(return_value=source), release)
    parsed = urlsplit(await bridge.async_start())
    reader, writer = await asyncio.open_connection(parsed.hostname, parsed.port)
    writer.write(f"GET {parsed.path} HTTP/1.0\r\n\r\n".encode())
    assert b"200 OK" in await reader.readline()
    await asyncio.wait_for(bridge.async_close(), 3)
    release.assert_awaited_once_with(source)
    assert bridge._producer is None
    writer.close()
