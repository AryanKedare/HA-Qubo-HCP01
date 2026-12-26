"""The app video route against a local fake cloud, relay and camera."""

import asyncio
from fractions import Fraction
import io
import json
import os
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import av
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from homeassistant.exceptions import HomeAssistantError
import pytest
from qubopy.exceptions import QuboAuthError, QuboCommandError
from qubopy.models import LiveStreamUrl

from custom_components.qubo_hcp01 import app_video
from custom_components.qubo_hcp01.app_video import (
    AppVideoError, AppVideoFeed, Decryptor, Depacketizer, audio_frames, build_message, parse_candidates, parse_message,
)
from custom_components.qubo_hcp01.media import HevcBridge, ffmpeg_arguments
from test_coordinator import co  # noqa: F401  (shared fixture)

pytestmark = pytest.mark.app_route
KEY, IV = bytes([0x11]) * 16, bytes([0x22]) * 16
START = b"\x00\x00\x00\x01"


@pytest.fixture(scope="module")
def pictures():
    """Synthetic H.265 pictures, each a list of NAL units without start codes."""
    encoder = av.CodecContext.create("libx265", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 320, 192, "yuv420p"
    encoder.time_base, encoder.framerate = Fraction(1, 15), Fraction(15)
    encoder.options = {
        "preset": "ultrafast", "tune": "zerolatency",
        "x265-params": "keyint=5:min-keyint=5:repeat-headers=1:log-level=none",
    }
    packets = []
    for index in range(30):
        frame = av.VideoFrame(320, 192, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes([index * 7 % 255]) * plane.buffer_size)
        frame.pts = index
        packets += encoder.encode(frame)
    packets += encoder.encode(None)
    result = []
    for packet in packets:
        data = bytes(packet).replace(START, START[1:])
        result.append([unit for unit in data.split(START[1:]) if unit])
    return result


@pytest.fixture(scope="module")
def sound():
    """Synthetic 16 kHz AAC in the camera's RFC 3640 + ADTS form."""
    encoder = av.CodecContext.create("aac", "w")
    encoder.sample_rate, encoder.layout, encoder.format = 16000, "mono", "fltp"
    packets = []
    for index in range(40):
        frame = av.AudioFrame(format="fltp", layout="mono", samples=1024)
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        frame.sample_rate, frame.pts = 16000, index * 1024
        packets += [bytes(item) for item in encoder.encode(frame)]
    result = []
    for data in packets:
        size = len(data) + 7
        adts = bytes([0xFF, 0xF1, 0x60, 0x40 | size >> 11, size >> 3 & 0xFF, (size & 7) << 5 | 0x1F, 0xFC]) + data
        result.append(struct.pack("!HH", 16, size << 3) + adts)
    return result


def rtp(kind, seq, stamp, payload, marker=True):
    header = struct.pack("!BBHII", 0x80, marker << 7 | kind, seq & 0xFFFF, stamp & 0xFFFFFFFF, 7)
    nonce = Decryptor(KEY, IV).nonce(header, seq >> 16)
    return header + AESGCM(KEY).encrypt(nonce, payload, header)


def fragments(unit, size=60):
    if len(unit) <= size:
        yield unit, True
        return
    body, head = unit[2:], bytes([unit[0] & 0x81 | 49 << 1, unit[1]])
    parts = [body[pos:pos + size] for pos in range(0, len(body), size)]
    for index, part in enumerate(parts):
        flags = (index == 0) << 7 | (index == len(parts) - 1) << 6 | unit[0] >> 1 & 0x3F
        yield head + bytes([flags]) + part, index == len(parts) - 1


def packets(pictures, sound, with_sound=True):
    """Yield RTP the way HCP01 sends it: every header unit carries a marker."""
    seq = 65530  # Cross the sequence rollover early on.
    for index, units in enumerate(pictures):
        for unit in units:
            for part, last in fragments(unit):
                yield rtp(96, seq, index * 6000, part, last)
                seq += 1
        if with_sound and index < len(sound):
            # The camera stamps sound unevenly around its true 1024-sample pace.
            yield rtp(97, index, index * 1024 - 864 + index % 2 * 300, sound[index])


class Camera(asyncio.DatagramProtocol):
    """Answers signed checks, as the camera does through the relay, then sends."""

    def __init__(self, media):
        self.media, self.checks, self.task, self.silent = media, 0, None, False

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        message = parse_message(data, KEY)
        assert message is not None, "unsigned message from the integration"
        self.checks += 1
        if self.silent or message[0] != 0x0001:
            return
        self.transport.sendto(data, addr)  # The relay also echoes our own check.
        self.transport.sendto(build_message(0x0101, message[1], KEY), addr)
        if self.task is None:
            self.task = asyncio.create_task(self.send(addr))

    async def send(self, addr):
        for packet in self.media:
            self.transport.sendto(packet, addr)
            await asyncio.sleep(0.002)


class Listener:
    """Stands in for the MQTT connection."""

    current = None
    subscribed = True

    def __init__(self, client, unit_uuid):
        self.commands, self.stopped, self.on_message = [], False, None
        Listener.current = self

    async def start(self, connect_timeout):
        pass

    async def wait_subscribed(self):
        return Listener.subscribed

    async def publish_service_command(self, *args, timeout):
        self.commands.append(args)

    async def stop(self):
        self.stopped = True


@pytest.fixture
async def setup(monkeypatch):
    """Return a function that starts the fake camera and builds a feed."""
    monkeypatch.setattr(app_video, "_CallListener", Listener)
    monkeypatch.setattr(app_video, "_RETRY_DELAY", 0.01)
    monkeypatch.setattr(Listener, "subscribed", True)
    opened = []

    async def build(media=()):
        camera = Camera(media)
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: camera, local_addr=("127.0.0.1", 0)
        )
        opened.append((transport, camera))
        requests = []

        async def request(method, path, params=None, json_data=None):
            requests.append((method, path, params, json_data))
            if method == "POST" and path.endswith("/p2p"):
                return {
                    "appSessionId": "session-1", "aesKey": KEY.hex(), "iv": IV.hex(),
                    "serverIP": "127.0.0.1", "serverPort": str(transport.get_extra_info("sockname")[1]),
                }
            return {}

        client = SimpleNamespace(
            auth=SimpleNamespace(device_id="ha-login"), sp_id="SP", request=AsyncMock(side_effect=request),
        )
        feed = AppVideoFeed(
            client, SimpleNamespace(device_id="cam", unit_id="unit"), quality="high", app_id="phone",
        )
        return SimpleNamespace(feed=feed, client=client, requests=requests, camera=camera)

    yield build
    for transport, camera in opened:
        if camera.task is not None:
            camera.task.cancel()
        transport.close()


async def collect(feed, seconds=1.0):
    data = bytearray()
    try:
        async with asyncio.timeout(seconds):
            while chunk := await feed.read():
                data += chunk
    except TimeoutError:
        pass
    return bytes(data)


def decode(data):
    """Count decoded frames and return packet times for each track."""
    counts, times = {}, {}
    with av.open(io.BytesIO(data), format="mpegts") as container:
        codecs = [stream.codec_context.name for stream in container.streams]
        for packet in container.demux():
            if packet.dts is None:
                continue
            kind = packet.stream.type
            times.setdefault(kind, []).append(float(packet.pts * packet.time_base))
            try:
                counts[kind] = counts.get(kind, 0) + len(packet.decode())
            except av.error.InvalidDataError:
                pass
    return codecs, counts, times


async def test_relayed_picture_and_sound_become_playable_mpegts(setup, pictures, sound):
    env = await setup(packets(pictures, sound))
    await env.feed.async_open()
    codecs, counts, times = decode(await collect(env.feed))
    assert codecs == ["hevc", "aac"]
    assert counts["video"] >= 28 and counts["audio"] >= 25
    assert abs(times["video"][0] - times["audio"][0]) < 0.1
    # The uneven stamps are smoothed to each frame's real 64 ms length.
    assert all(abs(b - a - 0.064) < 0.001 for a, b in zip(times["audio"], times["audio"][1:]))
    info = env.feed.diagnostic_data()
    assert info["path"] == "relay" and info["codec"] == "hevc" and info["has_sound"]
    assert info["undecrypted_packets"] == info["lost_video_packets"] == 0
    assert env.feed.hevc is True

    call = next(body for _, path, _, body in env.requests if path.endswith("/p2pCall"))
    assert call["mobileUUID"] == "phone" and call["srcDeviceId"] == "ha-login"
    assert call["sessionId"] == "session-1" and call["streamSourceQuality"] == "high"
    assert call["mediaStreams"] == "both"
    # A viewer ID of its own must not replace the phone's live view.
    assert env.requests[0][2:] == ({"isPTT": "false"}, {"userAppID": "ha-login_cam"})

    await env.feed.async_close()
    await env.feed.async_close()
    assert Listener.current.commands == [("cam", "p2pStreaming", "endP2pCall", {"sessionId": "session-1"})]
    assert Listener.current.stopped
    released = [body for method, _, _, body in env.requests if method == "PUT"]
    assert released == [{"userAppID": "ha-login_cam", "appSessionId": "session-1", "isPTT": False}]
    assert await env.feed.read() == b""
    assert all(secret not in repr(info) for secret in ("127.0.0.1", "session-1", KEY.hex()))


async def test_a_camera_without_sound_still_plays(setup, pictures, sound, monkeypatch):
    monkeypatch.setattr(app_video, "_SOUND_GRACE", 0.05)
    env = await setup(packets(pictures, sound, with_sound=False))
    await env.feed.async_open()
    codecs, counts, _ = decode(await collect(env.feed))
    assert codecs == ["hevc"] and counts["video"] >= 25
    assert not env.feed.diagnostic_data()["has_sound"]
    await env.feed.async_close()


async def test_a_viewer_can_join_after_the_start(setup, pictures, sound):
    env = await setup(packets(pictures, sound))
    await env.feed.async_open()
    await env.feed.read()
    codecs, counts, _ = decode(await collect(env.feed))
    assert sorted(codecs) == ["aac", "hevc"] and counts["video"] > 0
    await env.feed.async_close()


async def test_a_lost_packet_drops_one_picture_not_the_stream(setup, pictures, sound):
    # The last video packet of a keyframe in the middle of the stream.
    media = list(packets(pictures, sound))
    video = [index for index, item in enumerate(media) if item[1] & 0x7F == 96]
    del media[video[len(video) // 2]]
    env = await setup(media)
    await env.feed.async_open()
    _, counts, times = decode(await collect(env.feed, 1.5))
    assert env.feed.diagnostic_data()["lost_video_packets"] == 1
    assert len(times["video"]) >= len(pictures) - 2 and counts["video"] >= 20
    await env.feed.async_close()


async def test_viewer_limit_is_reported_after_a_few_tries_without_calling(setup):
    env = await setup()
    env.client.request.side_effect = QuboCommandError(
        "HTTP 400: ERR_STM_019 - P2P session limit reached on POST https://x/secret"
    )
    with pytest.raises(AppVideoError) as error:
        await env.feed.async_open()
    assert error.value.reason == "viewer_limit" and "secret" not in str(error.value)
    assert env.client.request.await_count == 3
    assert Listener.current.commands == [] and Listener.current.stopped


async def test_intermittent_server_errors_are_retried(setup, pictures, sound):
    env = await setup(packets(pictures, sound))
    answer, failures = env.client.request.side_effect, iter([True, True, False, True])

    async def flaky(*args, **kwargs):
        if next(failures, False):
            raise QuboCommandError("HTTP 404: ERR_UNKNOWN_001 - Unable to process your request")
        return await answer(*args, **kwargs)

    env.client.request.side_effect = flaky
    await env.feed.async_open()
    await env.feed.async_close()


@pytest.mark.parametrize("silent, reason", [(True, "no_connection"), (False, "no_video")])
async def test_a_camera_that_never_plays_is_hung_up(setup, monkeypatch, silent, reason):
    monkeypatch.setattr(app_video, "OPEN_TIMEOUT", 0.5)
    env = await setup()
    env.camera.silent = silent
    with pytest.raises(AppVideoError) as error:
        await env.feed.async_open()
    assert error.value.reason == reason and env.camera.checks
    assert Listener.current.commands and env.requests[-1][0] == "PUT"


async def test_open_session_is_released_when_messages_are_unavailable(setup, monkeypatch):
    monkeypatch.setattr(Listener, "subscribed", False)
    env = await setup()
    with pytest.raises(AppVideoError) as error:
        await env.feed.async_open()
    assert error.value.reason == "messages_unavailable"
    assert [method for method, *_ in env.requests] == ["POST", "PUT"]


async def test_only_replies_to_this_session_are_accepted(setup):
    env = await setup()
    env.camera.silent = True
    task = asyncio.create_task(env.feed.async_open())
    while not env.camera.checks:
        await asyncio.sleep(0.01)

    def event(name, session):
        offer = json.dumps([{"host": "192.0.2.5:4000", "protocol": "UDP"}])
        return {"events": {name: {"sessionId": session, "offerResponse": offer}}}

    Listener.current.on_message(event("p2pCallCancelled", "a-phone"))
    assert ("192.0.2.5", 4000) not in env.feed._link._remotes and env.feed._refusal is None
    Listener.current.on_message(event("p2pCallStarted", "session-1"))
    assert ("192.0.2.5", 4000) in env.feed._link._remotes
    Listener.current.on_message(event("p2pMaxLimitError", "session-1"))
    with pytest.raises(AppVideoError, match="viewer_limit"):
        await task


async def test_reading_ends_when_the_camera_stops(setup, pictures, sound, monkeypatch):
    monkeypatch.setattr(app_video, "_STALL_TIMEOUT", 0.3)
    env = await setup(packets(pictures, sound))
    await env.feed.async_open()
    async with asyncio.timeout(5):
        while await env.feed.read():
            pass
    await env.feed.async_close()


def test_messages_need_a_valid_signature():
    message = build_message(0x0001, b"abcdefghijkl", KEY, (0x7002,))
    assert parse_message(message, KEY) == (0x0001, b"abcdefghijkl", {0x7002})
    assert parse_message(message, IV) is None
    assert parse_message(message[:-1] + bytes([message[-1] ^ 1]), KEY) is None
    assert parse_message(bytes(8), KEY) is None


@pytest.mark.parametrize("value", [
    None, "not json", "{}", 5, [1], [{"host": "camera.local:80"}], [{"host": "1.2.3.4:0"}],
    [{"host": "1.2.3.4:5", "protocol": "TCP"}],
])
def test_unusable_camera_addresses_are_ignored(value):
    assert parse_candidates(value) == []


def test_decryption_rejects_altered_packets_and_survives_rollover():
    decryptor = Decryptor(KEY, IV)
    assert decryptor.open(rtp(96, 65535, 0, b"first"))[0] == 65535
    assert decryptor.open(rtp(96, 65536, 0, b"next"))[::3] == (65536, b"next")
    assert decryptor.open(rtp(96, 65534, 0, b"late"))[0] == 65534
    altered = bytearray(rtp(96, 65537, 0, b"altered"))
    altered[-1] ^= 1
    assert decryptor.open(bytes(altered)) is None


def test_headers_marked_as_pictures_are_put_before_keyframes():
    frames, headers = Depacketizer(), [bytes([kind << 1, 1, kind]) for kind in (32, 33, 34)]
    frames.hevc = True
    keyframe, picture = bytes([19 << 1, 1, 9]), bytes([1 << 1, 1, 8])
    out = []
    for seq, unit in enumerate([keyframe, *headers, keyframe, picture, keyframe]):
        out += frames.push(seq, True, seq, unit)
    joined = b"".join(START + unit for unit in headers)
    # Nothing can start at a keyframe whose headers have not arrived.
    assert [item[1] for item in out] == [False, True, False, True]
    assert out[1][2] == out[3][2] == joined + START + keyframe
    assert out[2][2] == START + picture


@pytest.mark.parametrize("payload", [
    b"", b"\x00\x10\x00", b"\x00\x10\xff\xff\xff\xf1", b"\x00\x10\x00\x50" + bytes(10), b"\xff\xff" + bytes(4),
])
def test_unusable_sound_packets_are_ignored(payload):
    assert audio_frames(payload) == []


# The shared local bridge


class Feed:
    async def read(self):
        await asyncio.sleep(0.01)
        return b"\x47" + bytes(187)


async def view(url):
    parts = urlsplit(url)
    reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    writer.write(f"GET {parts.path} HTTP/1.0\r\n\r\n".encode())
    async with asyncio.timeout(2):
        assert b"200 OK" in await reader.readuntil(b"\r\n\r\n")
        assert (await reader.readexactly(188))[0] == 0x47
    return writer


async def leave(writer):
    writer.transport.abort()
    await asyncio.sleep(0.1)


async def test_bridge_reuses_a_recent_session_then_releases_it(monkeypatch):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError("FFmpeg not needed")))
    monkeypatch.setattr(HevcBridge, "_LINGER", 0.4)
    feed = Feed()
    get_source, release = AsyncMock(return_value=feed), AsyncMock()
    bridge = HevcBridge("ffmpeg", get_source, release)
    url = await bridge.async_start()
    try:
        await leave(await view(url))
        release.assert_not_awaited()
        second = await view(url)
        await asyncio.sleep(0.5)  # The first viewer's timer must not end this one.
        release.assert_not_awaited()
        await leave(second)
        async with asyncio.timeout(3):
            while not release.await_count:
                await asyncio.sleep(0.02)
        get_source.assert_awaited_once()
        release.assert_awaited_once_with(feed)
    finally:
        await bridge.async_close()


async def test_closing_the_bridge_ends_an_idle_session_at_once():
    feed, release = Feed(), AsyncMock()
    bridge = HevcBridge("ffmpeg", AsyncMock(return_value=feed), release)
    await leave(await view(await bridge.async_start()))
    release.assert_not_awaited()
    async with asyncio.timeout(1):
        await bridge.async_close()
    release.assert_awaited_once_with(feed)


def test_h264_output_reads_the_app_route_from_a_pipe():
    argv = ffmpeg_arguments("ffmpeg", None, force_hevc=True, h264_output="software")
    assert argv[argv.index("-i") + 1] == "pipe:0" and "-rtsp_transport" not in argv
    assert "hevc" not in argv and "libx264" in argv


async def test_h264_output_converts_the_app_route(setup, pictures, sound):
    import imageio_ffmpeg

    env = await setup(packets(pictures, sound))
    await env.feed.async_open()
    chunks = [await collect(env.feed), b""]
    source = SimpleNamespace(read=AsyncMock(side_effect=chunks))
    bridge = HevcBridge(
        os.environ.get("QUBO_TEST_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe(),
        AsyncMock(return_value=source), AsyncMock(), h264_output="software",
    )
    parts = urlsplit(await bridge.async_start())
    try:
        reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
        writer.write(f"GET {parts.path} HTTP/1.0\r\n\r\n".encode())
        async with asyncio.timeout(15):
            body = (await reader.read()).split(b"\r\n\r\n", 1)[1]
        writer.close()
        codecs, counts, _ = decode(body)
        assert codecs == ["h264", "aac"] and counts["video"] > 20 and counts["audio"] > 20
    finally:
        await bridge.async_close()
        await env.feed.async_close()


@pytest.mark.parametrize("output_mode, codec", [("original", "hevc"), ("software", "h264")])
async def test_home_assistant_stream_plays_the_app_route(pictures, sound, tmp_path, output_mode, codec):
    """Use HA's real stream worker with the camera entity's own options."""
    import imageio_ffmpeg
    from homeassistant.components import stream as ha_stream
    from homeassistant.components.camera import DynamicStreamSettings
    from homeassistant.core import HomeAssistant

    from custom_components.qubo_hcp01.camera import QuboCloudCamera

    def options(route):
        coordinator = SimpleNamespace(
            entry=SimpleNamespace(options={"video_route": route}), devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        )
        return QuboCloudCamera(coordinator, "cam").stream_options

    assert options("cloud")["use_wallclock_as_timestamps"] and options("auto") == options("app")
    link = app_video.CameraLink(KEY, IV)

    async def play():
        for index, packet in enumerate(packets(pictures[:25] * 5, sound * 4)):
            link.datagram_received(packet, ("192.0.2.1", 1))
            if index % 4 == 0:
                await asyncio.sleep(0.005)

    playing = asyncio.create_task(play())
    bridge = HevcBridge(
        os.environ.get("QUBO_TEST_FFMPEG") or imageio_ffmpeg.get_ffmpeg_exe(),
        AsyncMock(return_value=link), AsyncMock(), h264_output=output_mode,
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.components.add("stream")
    hass.http = Mock()
    await ha_stream.async_setup(hass, {})
    stream = ha_stream.create_stream(hass, await bridge.async_start(), options("auto"), DynamicStreamSettings(), "test")
    output = stream.add_provider("hls")
    try:
        await stream.start()
        async with asyncio.timeout(20):
            while not any(segment.complete for segment in output.get_segments()):
                await asyncio.sleep(0.05)
        assert stream.available
        segment = output.get_segments()[0]
        with av.open(io.BytesIO(segment.init + b"".join(part.data for part in segment.parts))) as container:
            assert [item.codec_context.name for item in container.streams] == [codec, "aac"]
            assert sum(1 for _ in container.decode(video=0)) > 20
    finally:
        await stream.stop()
        playing.cancel()
        await bridge.async_close()
        await hass.async_stop(force=True)


# Choosing a route


@pytest.fixture
def route(co, monkeypatch):  # noqa: F811
    """Replace only the network parts of the feed."""
    opened, closed = AsyncMock(), AsyncMock()
    monkeypatch.setattr(AppVideoFeed, "async_open", lambda self: opened())
    monkeypatch.setattr(AppVideoFeed, "async_close", lambda self: closed(self))
    return SimpleNamespace(co=co, opened=opened, closed=closed)


async def test_app_route_is_used_before_the_cloud_stream(route):
    co = route.co
    co.stream_user_app_ids = {"cam": "phone_cam"}
    feed = await co.async_stream_source("cam")
    assert isinstance(feed, AppVideoFeed) and feed._app_id == "phone"
    co.devices["cam"].start_stream.assert_not_awaited()
    assert co.stream_diagnostics["cam"]["status"] == "ready" and co.stream_diagnostics["cam"]["route"] == "app"
    assert co.stream_is_hevc("cam") is True
    await co.async_release_stream("cam", feed)
    route.closed.assert_awaited_once_with(feed)
    assert co._app_feeds == {} and co.stream_diagnostics["cam"]["app_route"]["status"] == "closed"


async def test_controls_are_not_blocked_while_video_connects(route):
    co, finish = route.co, asyncio.Event()
    route.opened.side_effect = finish.wait
    task = asyncio.create_task(co.async_stream_source("cam"))
    await asyncio.sleep(0.01)
    assert route.opened.await_count == 1 and not co._locks["cam"].locked()
    finish.set()
    await task


async def test_automatic_route_falls_back_to_the_cloud_stream(route):
    co = route.co
    route.opened.side_effect = AppVideoError("no_connection")
    assert isinstance(await co.async_stream_source("cam"), LiveStreamUrl)
    info = co.stream_diagnostics["cam"]
    assert info["route"] == "cloud" and info["status"] == "ready"
    assert info["app_route"]["last_error"] == "no_connection"
    assert co.stream_is_hevc("cam") is None and co._app_feeds == {}


async def test_app_only_route_never_opens_a_cloud_stream(route):
    co = route.co
    co.entry.options["video_route"] = "app"
    route.opened.side_effect = QuboCommandError("HTTP 500 private-id")
    with pytest.raises(HomeAssistantError) as error:
        await co.async_stream_source("cam")
    assert "private-id" not in str(error.value) + repr(co.stream_diagnostics)
    co.devices["cam"].start_stream.assert_not_awaited()


async def test_cloud_only_route_never_opens_the_app_route(route):
    co = route.co
    co.entry.options["video_route"] = "cloud"
    assert isinstance(await co.async_stream_source("cam"), LiveStreamUrl)
    route.opened.assert_not_awaited()


async def test_expired_sign_in_is_not_hidden_by_the_fallback(route):
    co = route.co
    route.opened.side_effect = QuboAuthError("expired")
    with pytest.raises(HomeAssistantError):
        await co.async_stream_source("cam")
    co.entry.async_start_reauth.assert_called_once()
    co.devices["cam"].start_stream.assert_not_awaited()


async def test_viewer_leaving_during_connection_does_not_leak_the_session(route):
    co, finish = route.co, asyncio.Event()
    route.opened.side_effect = finish.wait
    viewer = asyncio.create_task(co.async_stream_source("cam"))
    await asyncio.sleep(0.01)
    viewer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await viewer
    finish.set()
    while co._stream_tasks:
        await asyncio.wait(set(co._stream_tasks))
    route.closed.assert_awaited_once()
    assert co._app_feeds == {}


async def test_shutdown_hangs_up_the_app_route(route, monkeypatch):
    monkeypatch.setattr(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.async_shutdown", AsyncMock()
    )
    co = route.co
    feed = await co.async_stream_source("cam")
    co.media = SimpleNamespace(async_close=AsyncMock(), cameras={})
    co.client.close = AsyncMock(side_effect=lambda: route.closed.assert_awaited_once_with(feed))
    await co.async_shutdown()
    co.client.close.assert_awaited_once()


async def test_privacy_blocks_the_app_route(route):
    from custom_components.qubo_hcp01.state import Attribute, CameraState

    route.co.data = {"cam": CameraState({("cameraFunction", "state"): Attribute("disable")})}
    assert await route.co.async_stream_source("cam") is None
    route.opened.assert_not_awaited()


def test_recordings_are_tagged_with_the_real_codec():
    from custom_components.qubo_hcp01.camera import QuboCloudCamera

    camera = object.__new__(QuboCloudCamera)
    camera.device_id = "cam"
    camera.coordinator = SimpleNamespace(
        entry=SimpleNamespace(options={}), stream_is_hevc=Mock(return_value=True),
    )
    assert camera.source_is_hevc and not camera.force_hevc
    camera.coordinator.stream_is_hevc.return_value = None
    assert not camera.source_is_hevc
