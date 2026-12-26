"""Live video and sound over the route the Qubo app itself uses.

Qubo's cloud opens a viewing session and passes our address to the camera. The
camera then sends encrypted RTP straight to us or, from another network,
through the relay server named in the session. This is separate from the cloud
RTSP stream and its ERR_STM_003 limit. See evidence/app-video-route-0.5.0.md.

The result is ordinary MPEG-TS. Session keys, addresses and IDs are never
logged; errors carry fixed labels only. Nothing here imports Home Assistant.
"""

from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from fractions import Fraction
import hashlib
import hmac
import json
import secrets
import socket
import string
import struct
from time import monotonic
from typing import Any
from urllib.parse import quote

import av
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from qubopy.exceptions import QuboAuthError, QuboError
from qubopy.mqtt import QuboMqttListener

OPEN_TIMEOUT = 40
_REQUEST_TIMEOUT = 10
_RETRY_DELAY = 1
_LIMIT_TRIES = 3
_STALL_TIMEOUT = 10
_CLOSE_TIMEOUT = 4
_SOUND_GRACE = 1
_COALESCE = 0.1
_MAX_BUFFER = 16 * 1024 * 1024

_COOKIE = 0x244A2112  # Qubo's own value; standard STUN uses 0x2112A442.
_CHECK, _CHECK_OK = 0x0001, 0x0101
_ATTR_INTEGRITY, _ATTR_NOMINATE, _ATTR_QUBO = 0x0008, 0x0025, 0x7002
_VIDEO_TYPE, _AUDIO_TYPE = 96, 97
_VIDEO_CLOCK = 90000
_ADTS_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
_START = b"\x00\x00\x00\x01"

type Address = tuple[str, int]


class AppVideoError(Exception):
    """The app route could not be used; ``reason`` is a fixed label."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Connection messages


def build_message(kind: int, txid: bytes, key: bytes, attrs: tuple[int, ...] = ()) -> bytes:
    """Build a signed connection check or reply."""
    body = b"".join(struct.pack("!HHI", attr, 4, 0) for attr in attrs)
    # The signature covers everything before it, and the length includes it.
    signed = struct.pack("!HHI", kind, len(body) + 24, _COOKIE) + txid + body
    return signed + struct.pack("!HH", _ATTR_INTEGRITY, 20) + hmac.new(key, signed, hashlib.sha1).digest()


def parse_message(data: bytes, key: bytes) -> tuple[int, bytes, set[int]] | None:
    """Return (kind, transaction, attributes) only for a correctly signed message."""
    if len(data) < 20:
        return None
    kind, length, cookie = struct.unpack_from("!HHI", data)
    if cookie != _COOKIE or length + 20 != len(data):
        return None
    attrs: set[int] = set()
    pos = 20
    while pos + 4 <= len(data):
        attr, size = struct.unpack_from("!HH", data, pos)
        if attr == _ATTR_INTEGRITY:
            digest = hmac.new(key, data[:pos], hashlib.sha1).digest()
            valid = hmac.compare_digest(digest, data[pos + 4:pos + 4 + size])
            return (kind, data[8:20], attrs) if valid else None
        attrs.add(attr)
        pos += 4 + (size + 3 & ~3)
    return None


def parse_candidates(value: Any) -> list[Address]:
    """Read the camera's address list; ignore anything malformed."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    found: list[Address] = []
    for entry in value if isinstance(value, list) else []:
        if not isinstance(entry, dict) or str(entry.get("protocol", "UDP")).upper() != "UDP":
            continue
        for name, text in entry.items():
            if name != "host" and not name.startswith("srflx"):
                continue
            ip, _, port = str(text).rpartition(":")
            try:
                socket.inet_pton(socket.AF_INET, ip)
                address = (ip, int(port))
            except (OSError, ValueError):
                continue
            if 0 < address[1] < 65536 and address not in found:
                found.append(address)
    return found[:16]


def find_values(data: Any, name: str):
    """Yield every value stored under a key, at any depth."""
    if isinstance(data, dict):
        for key, value in data.items():
            if key == name:
                yield value
            else:
                yield from find_values(value, name)
    elif isinstance(data, list):
        for item in data:
            yield from find_values(item, name)


# Media packets


def _signed(value: int, bits: int) -> int:
    """Interpret the low bits of a wrapped difference as a signed number."""
    half = 1 << bits - 1
    return (value + half & (1 << bits) - 1) - half


class Decryptor:
    """AES-128-GCM; the nonce combines the RTP header, rollover count and IV."""

    def __init__(self, key: bytes, iv: bytes) -> None:
        self._aes, self._iv = AESGCM(key), iv
        self._highest: dict[tuple[int, int], int] = {}

    def nonce(self, header: bytes, rollover: int) -> bytes:
        return bytes(a ^ b for a, b in zip(header + struct.pack("<I", rollover), self._iv))

    def open(self, packet: bytes) -> tuple[int, bool, int, bytes] | None:
        """Return (extended sequence, marker, timestamp, payload), or None."""
        if len(packet) < 29:
            return None
        first, second, seq, stamp, ssrc = struct.unpack_from("!BBHII", packet)
        # Sound and video share one sender ID but number packets separately.
        track = (ssrc, second & 0x7F)
        top = self._highest.get(track)
        extended = seq if top is None else top + _signed(seq - top, 16)
        if extended < 0:
            extended = seq
        header = packet[:12]
        try:
            body = self._aes.decrypt(self.nonce(header, extended >> 16), packet[12:], header)
        except InvalidTag:
            return None
        self._highest[track] = max(extended, top or 0)
        pos = 4 * (first & 0x0F)
        if first & 0x10 and len(body) >= pos + 4:
            pos += 4 + 4 * struct.unpack_from("!H", body, pos + 2)[0]
        end = len(body) - body[-1] if first & 0x20 and body else len(body)
        return extended, bool(second & 0x80), stamp, body[pos:end]


def looks_hevc(payload: bytes) -> bool | None:
    """Tell H.265 from H.264 by the payload header; None if it cannot say."""
    if len(payload) < 2:
        return None
    if payload[1] == 1:
        return True if payload[0] >> 1 in (32, 33, 34, 48, 49) else None
    if payload[0] & 0x1F in (5, 7, 8, 24, 28) and not payload[0] & 0x80:
        return False
    return None


class Depacketizer:
    """Reorder packets and rebuild whole frames, dropping damaged ones.

    HCP01 marks its stream headers as if each were a finished picture. They are
    collected separately and put in front of every keyframe, so that a viewer
    can start at any of them.
    """

    _WINDOW = 256
    _MAX_WAIT = 0.25

    def __init__(self) -> None:
        self.hevc: bool | None = None
        self.lost = 0
        self._waiting: dict[int, tuple[bool, int, bytes]] = {}
        self._next: int | None = None
        self._gap_since: float | None = None
        self._stamp: int | None = None
        self._unit = bytearray()
        self._headers: dict[int, bytes] = {}
        self._picture = False
        self._key = False
        self._damaged = False

    def push(self, seq: int, marker: bool, stamp: int, payload: bytes) -> list[tuple[int, bool, bytes]]:
        """Add a packet; return finished (timestamp, is keyframe, frame) items."""
        if self._next is None:
            self._next = seq
        if seq < self._next:
            return []
        self._waiting[seq] = (marker, stamp, payload)
        out: list[tuple[int, bool, bytes]] = []
        while self._waiting:
            if self._next in self._waiting:
                out += self._take(*self._waiting.pop(self._next))
                self._next += 1
                self._gap_since = None
                continue
            now = monotonic()
            if self._gap_since is None:
                self._gap_since = now
            if len(self._waiting) < self._WINDOW and now - self._gap_since < self._MAX_WAIT:
                break
            skip_to = min(self._waiting)
            self.lost += skip_to - self._next
            self._next, self._damaged = skip_to, True
        return out

    def _finish(self) -> list[tuple[int, bool, bytes]]:
        unit, key = bytes(self._unit), self._key
        usable = self._picture and not self._damaged
        self._unit.clear()
        self._picture = self._key = self._damaged = False
        if not usable:
            return []
        if key:
            needed = (32, 33, 34) if self.hevc else (7, 8)
            key = all(kind in self._headers for kind in needed)
            unit = b"".join(self._headers[kind] for kind in needed if kind in self._headers) + unit
        return [(self._stamp or 0, key, unit)]

    def _take(self, marker: bool, stamp: int, payload: bytes) -> list[tuple[int, bool, bytes]]:
        out = []
        if self._stamp is not None and stamp != self._stamp:
            out += self._finish()
        self._stamp = stamp
        if self.hevc is None:
            self.hevc = looks_hevc(payload)
        if self.hevc is not None and len(payload) > 2:
            self._unpack(payload)
        if marker:
            out += self._finish()
        return out

    def _add(self, header: bytes, rest: bytes) -> None:
        kind = header[0] >> 1 & 0x3F if self.hevc else header[0] & 0x1F
        if kind in ((32, 33, 34) if self.hevc else (7, 8)):
            self._headers[kind] = _START + header + rest
            return
        self._picture = self._picture or (kind < 32 if self.hevc else 1 <= kind <= 5)
        self._key = self._key or (16 <= kind <= 21 if self.hevc else kind == 5)
        self._unit += _START + header + rest

    def _unpack(self, data: bytes) -> None:
        kind = data[0] >> 1 & 0x3F if self.hevc else data[0] & 0x1F
        aggregate, fragment, size = (48, 49, 2) if self.hevc else (24, 28, 1)
        if kind == aggregate:
            pos = size
            while pos + 2 <= len(data):
                length = struct.unpack_from("!H", data, pos)[0]
                unit = data[pos + 2:pos + 2 + length]
                if len(unit) >= size:
                    self._add(unit[:size], unit[size:])
                pos += 2 + length
        elif kind == fragment:
            flags = data[size]
            if flags & 0x80:
                self._add(
                    bytes([data[0] & 0x81 | (flags & 0x3F) << 1, data[1]]) if self.hevc
                    else bytes([data[0] & 0xE0 | flags & 0x1F]),
                    data[size + 1:],
                )
            elif self._unit:
                self._unit += data[size + 1:]
            else:
                self._damaged = True  # Joined partway through, or lost the start.
        else:
            self._add(data[:size], data[size:])


def audio_frames(payload: bytes) -> list[bytes]:
    """Split an RFC 3640 AAC payload into its self-describing ADTS frames."""
    if len(payload) < 4:
        return []
    bits = struct.unpack_from("!H", payload)[0]
    pos = 2 + (bits + 7) // 8
    frames = []
    for index in range(bits // 16):
        if 4 + 2 * index > len(payload):
            break
        size = struct.unpack_from("!H", payload, 2 + 2 * index)[0] >> 3
        frame = payload[pos:pos + size]
        pos += size
        if (
            len(frame) == size and size > 7
            and struct.unpack_from("!H", frame)[0] & 0xFFF6 == 0xFFF0
            and frame[2] >> 2 & 0x0F < len(_ADTS_RATES)
        ):
            frames.append(frame)
    return frames


class _Clock:
    """Unwrap 32-bit RTP timestamps."""

    def __init__(self) -> None:
        self._last: int | None = None

    def ticks(self, stamp: int) -> int:
        # Qubo starts both tracks near zero, sound slightly below it.
        self._last = _signed(stamp, 32) if self._last is None else self._last + _signed(stamp - self._last, 32)
        return self._last


class TsMuxer:
    """Write received frames into MPEG-TS without re-encoding them."""

    def __init__(self, sink: Callable[[bytes], None]) -> None:
        self._sink = sink
        self._clocks = {"video": _Clock(), "audio": _Clock()}
        self._first: dict[str, tuple[float, float]] = {}
        self._held: list[tuple[str, float, bool, bytes]] = []
        self._key_at: float | None = None
        self._container: Any = None
        self._streams: dict[str, Any] = {}
        self._base = 0.0
        self._last = {"video": -1, "audio": -1}
        self._sound_rate = 0
        self.hevc: bool | None = None

    @property
    def has_sound(self) -> bool:
        return "audio" in self._streams

    # PyAV writes the container through these two methods.
    def write(self, data) -> int:
        data = bytes(data)
        self._sink(data)
        return len(data)

    def flush(self) -> None:
        """Nothing is buffered here."""

    def _seconds(self, kind: str, ticks: int, rate: int) -> float:
        seconds = ticks / rate
        self._first.setdefault(kind, (seconds, monotonic()))
        return seconds

    def _sound_shift(self) -> float:
        """Line sound up by arrival time only if the clocks do not share a zero."""
        if len(self._first) < 2:
            return 0.0
        (video, video_at), (audio, audio_at) = self._first["video"], self._first["audio"]
        drift = (video - video_at) - (audio - audio_at)
        return drift if abs(drift) > 2 else 0.0

    def video(self, stamp: int, key: bool, unit: bytes, hevc: bool) -> None:
        self.hevc = hevc
        self._put("video", self._seconds("video", self._clocks["video"].ticks(stamp), _VIDEO_CLOCK), key, unit)

    def audio(self, stamp: int, frames: list[bytes]) -> None:
        if not frames:
            return
        ticks = self._clocks["audio"].ticks(stamp)
        for index, frame in enumerate(frames):
            rate = _ADTS_RATES[frame[2] >> 2 & 0x0F]
            if self._sound_rate not in (0, rate):
                continue
            self._sound_rate = rate
            self._put("audio", self._seconds("audio", ticks + 1024 * index, rate), True, frame)

    def _put(self, kind: str, seconds: float, key: bool, data: bytes) -> None:
        if self._container is not None:
            self._write(kind, seconds, key, data)
            return
        # Hold frames until a picture can be decoded and sound has had a chance
        # to appear, because the track list is fixed once writing starts.
        if kind == "video" and key and self._key_at is None:
            self._key_at = monotonic()
            self._base = seconds
        if kind == "audio" or self._key_at is not None:
            self._held.append((kind, seconds, key, data))
            del self._held[:-600]
        if self._key_at is None or not (self._sound_rate or monotonic() - self._key_at >= _SOUND_GRACE):
            return
        self._start()
        held, self._held = self._held, []
        for item in held:
            self._write(*item)

    def _start(self) -> None:
        self._container = av.open(self, "w", format="mpegts", options={
            # Let viewers join at any frame and never wait on a silent track.
            "mpegts_flags": "+pat_pmt_at_frames", "flush_packets": "1", "max_interleave_delta": "500000",
        })
        self._streams["video"] = self._container.add_mux_stream("hevc" if self.hevc else "h264", rate=15)
        if self._sound_rate:
            self._streams["audio"] = self._container.add_mux_stream("aac", rate=self._sound_rate)

    def _write(self, kind: str, seconds: float, key: bool, data: bytes) -> None:
        if (stream := self._streams.get(kind)) is None:
            return
        shift = self._sound_shift() if kind == "audio" else 0.0
        # One second of headroom keeps timestamps positive.
        pts = round((seconds + shift - self._base + 1) * _VIDEO_CLOCK)
        if kind == "audio":
            if pts < _VIDEO_CLOCK:
                return  # Sound from before the first picture.
            # Packet times are uneven but the sound is continuous: space frames
            # by their real length unless that drifts from the camera's clock.
            smooth = self._last["audio"] + 1024 * _VIDEO_CLOCK // self._sound_rate
            if self._last["audio"] >= 0 and abs(pts - smooth) < _VIDEO_CLOCK // 4:
                pts = smooth
        if pts <= self._last[kind]:
            if kind == "video":
                return
            pts = self._last[kind] + 1
        self._last[kind] = pts
        packet = av.Packet(data)
        packet.stream = stream
        packet.time_base = Fraction(1, _VIDEO_CLOCK)
        packet.pts = packet.dts = pts
        packet.is_keyframe = key
        self._container.mux(packet)

    def close(self) -> None:
        container, self._container = self._container, None
        self._streams = {}
        self._held.clear()
        if container is not None:
            with suppress(av.error.FFmpegError):
                container.close()


# Connection to the camera


class CameraLink(asyncio.DatagramProtocol):
    """Find a working path to the camera and collect its packets as MPEG-TS."""

    def __init__(self, key: bytes, iv: bytes) -> None:
        self._key = key
        self._decryptor, self._frames = Decryptor(key, iv), Depacketizer()
        self._muxer = TsMuxer(self._collect)
        self._buffer = bytearray()
        self._transport: Any = None
        self._remotes: list[Address] = []
        self._pending: OrderedDict[bytes, tuple[Address, bool]] = OrderedDict()
        self._nominated = False
        self._changed = asyncio.Event()
        self._overflow = False
        self._closed = False
        self._last_video = monotonic()
        self.relay: Address | None = None
        self.path: Address | None = None
        self.has_sound = False
        self.counts: Counter[str] = Counter()

    @property
    def hevc(self) -> bool | None:
        return self._muxer.hevc

    @property
    def has_media(self) -> bool:
        return bool(self._buffer)

    @property
    def port(self) -> int:
        return self._transport.get_extra_info("sockname")[1]

    def diagnostic_data(self) -> dict[str, Any]:
        """Counts and fixed labels only; never an address or ID."""
        return {
            "path": None if self.path is None else "relay" if self.path == self.relay else "direct",
            "codec": None if self.hevc is None else "hevc" if self.hevc else "h264",
            "has_sound": self.has_sound,
            "video_packets": self.counts["video"],
            "sound_packets": self.counts["audio"],
            "undecrypted_packets": self.counts["undecrypted"],
            "lost_video_packets": self._frames.lost,
        }

    def _collect(self, data: bytes) -> None:
        if self._closed:
            return
        self.has_sound = self.has_sound or self._muxer.has_sound
        if len(self._buffer) > _MAX_BUFFER:
            self._overflow = True
        elif not self._overflow:
            self._buffer += data
        self._changed.set()

    def connection_made(self, transport) -> None:
        self._transport = transport

    def error_received(self, exc: Exception) -> None:
        """An unreachable candidate is normal while paths are being tried."""

    def add_remotes(self, addresses: list[Address]) -> None:
        for address in addresses:
            if address not in self._remotes and len(self._remotes) < 32:
                self._remotes.append(address)

    def _check(self, address: Address, nominate: bool) -> None:
        txid = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12)).encode()
        self._pending[txid] = (address, nominate)
        while len(self._pending) > 200:
            self._pending.popitem(last=False)
        attrs = (_ATTR_NOMINATE, _ATTR_QUBO) if nominate else (_ATTR_QUBO,)
        self._transport.sendto(build_message(_CHECK, txid, self._key, attrs), address)

    async def async_keep_connected(self) -> None:
        """Probe every candidate until one answers, then keep that one open."""
        while True:
            if self.path is None:
                for address in tuple(self._remotes):
                    self._check(address, False)
                await asyncio.sleep(0.3)
            else:
                self._check(self.path, not self._nominated)
                await asyncio.sleep(2 if self._nominated else 0.2)

    def datagram_received(self, data: bytes, addr: Address) -> None:
        if self._closed or len(data) < 12:
            return
        if data[0] >> 6 == 2:
            self._on_media(data)
        elif (message := parse_message(data, self._key)) is not None:
            self._on_message(*message, addr)

    def _on_message(self, kind: int, txid: bytes, attrs: set[int], addr: Address) -> None:
        if kind == _CHECK and txid not in self._pending:  # Relays may echo ours.
            nominate = _ATTR_NOMINATE in attrs
            self._transport.sendto(
                build_message(_CHECK_OK, txid, self._key, (_ATTR_NOMINATE,) if nominate else ()), addr
            )
            self.add_remotes([addr])  # Signed with this session's key.
            if nominate:
                self.path, self._nominated = addr, True
        elif kind == _CHECK_OK and txid in self._pending:
            target, nominate = self._pending.pop(txid)
            if self.path is None:
                self.path = target
            if nominate and target == self.path:
                self._nominated = True

    def _on_media(self, data: bytes) -> None:
        kind = data[1] & 0x7F
        if 200 <= data[1] <= 207 or kind not in (_VIDEO_TYPE, _AUDIO_TYPE):
            return
        if (opened := self._decryptor.open(data)) is None:
            self.counts["undecrypted"] += 1
            return
        if kind == _AUDIO_TYPE:
            self.counts["audio"] += 1
            self._muxer.audio(opened[2], audio_frames(opened[3]))
            return
        self.counts["video"] += 1
        self._last_video = monotonic()
        for stamp, key, unit in self._frames.push(*opened):
            self._muxer.video(stamp, key, unit, bool(self._frames.hevc))

    async def read(self) -> bytes:
        """Return the next MPEG-TS bytes, or nothing once video has stopped."""
        while not self._overflow and not self._closed:
            if self._buffer:
                # Fewer, larger chunks give slow local viewers more slack.
                await asyncio.sleep(_COALESCE)
                data = bytes(self._buffer)
                self._buffer.clear()
                return data
            remaining = self._last_video + _STALL_TIMEOUT - monotonic()
            if remaining <= 0:
                break
            self._changed.clear()
            with suppress(TimeoutError):
                async with asyncio.timeout(remaining):
                    await self._changed.wait()
        return b""

    def close(self) -> None:
        self._closed = True
        if self._transport is not None:
            self._transport.close()
        self._muxer.close()
        self._buffer.clear()
        self._changed.set()


class _CallListener(QuboMqttListener):
    """Pass on whole messages; qubopy's event parser can drop call replies."""

    on_message: Callable[[Any], None] | None = None

    def _handle_raw_message(self, topic: str, raw_payload: bytes) -> None:
        # paho calls this from its own thread.
        with suppress(ValueError, RuntimeError):
            data = json.loads(raw_payload)
            if self.on_message is not None and self._loop is not None:
                self._loop.call_soon_threadsafe(self.on_message, data)


def _local_address_towards(address: Address) -> str:
    """Ask the OS which interface it would use; this sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(address)
        return probe.getsockname()[0]


async def _outcome(work: Awaitable[Any]) -> Any:
    """Return an error instead of raising, so paired work is not cancelled."""
    try:
        return await work
    except Exception as err:
        return err


async def _attempt(step: Callable[[], Awaitable[Any]]) -> None:
    """Try a closing request a few times within one deadline."""
    with suppress(TimeoutError):
        async with asyncio.timeout(_CLOSE_TIMEOUT):
            while True:
                try:
                    await step()
                    return
                except Exception:
                    await asyncio.sleep(0.5)


class AppVideoFeed:
    """One viewing session. ``read`` returns MPEG-TS until video stops."""

    def __init__(self, client: Any, device: Any, *, quality: str, app_id: str | None) -> None:
        self._client, self._device, self._quality = client, device, quality
        self._app_id = app_id or client.auth.device_id
        # Our own viewer ID. Using the phone's could replace its live view.
        self._viewer_id = f"{client.auth.device_id}_{device.device_id}"
        self._listener: _CallListener | None = None
        self._link: CameraLink | None = None
        self._keeper: asyncio.Task | None = None
        self._session_id: str | None = None
        self._called = False
        self._own: Address | None = None
        self._refusal: str | None = None
        self._closing: asyncio.Task | None = None

    def _path(self, version: str, name: str) -> str:
        sp, unit, camera = (
            quote(str(item), safe="")
            for item in (self._client.sp_id, self._device.unit_id, self._device.device_id)
        )
        return f"/stream-manager/api/{version}/sp/{sp}/unit/{unit}/device/{camera}/{name}"

    @property
    def hevc(self) -> bool | None:
        return self._link.hevc if self._link else None

    def diagnostic_data(self) -> dict[str, Any]:
        return self._link.diagnostic_data() if self._link else {}

    async def read(self) -> bytes:
        return await self._link.read() if self._link and self._closing is None else b""

    async def async_open(self) -> None:
        """Connect and wait for a decodable picture, or raise and clean up."""
        try:
            async with asyncio.timeout(OPEN_TIMEOUT):
                await self._async_open()
        except TimeoutError:
            reason = (
                "no_video" if self._link and self._link.path
                else "no_connection" if self._called else "request_timeout"
            )
            await self.async_close()
            raise AppVideoError(reason) from None
        except BaseException:
            await self.async_close()
            raise

    async def _async_open(self) -> None:
        self._listener = _CallListener(self._client, unit_uuid=self._device.unit_id)
        self._listener.on_message = self._on_cloud_message
        async with asyncio.TaskGroup() as group:
            listening = group.create_task(_outcome(self._async_listen()))
            session = group.create_task(_outcome(self._async_request(
                "POST", self._path("v3", "p2p"), params={"isPTT": "false"},
                json_data={"userAppID": self._viewer_id},
            )))
        # Record the session first, so a listener failure still closes it.
        reply = session.result()
        if isinstance(reply, dict) and reply.get("appSessionId"):
            self._session_id = str(reply["appSessionId"])
        for result in (reply, listening.result()):
            if isinstance(result, Exception):
                raise result
        try:
            key, iv = bytes.fromhex(reply["aesKey"]), bytes.fromhex(reply["iv"])
            host, port = str(reply["serverIP"]), int(reply["serverPort"])
        except (KeyError, TypeError, ValueError):
            raise AppVideoError("invalid_session") from None
        if not self._session_id or len(key) != 16 or len(iv) != 16:
            raise AppVideoError("invalid_session")

        loop = asyncio.get_running_loop()
        link = CameraLink(key, iv)
        try:
            found = await loop.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
            relay = found[0][4]
            transport, _ = await loop.create_datagram_endpoint(lambda: link, local_addr=("0.0.0.0", 0))
            self._link = link
            with suppress(OSError):
                transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            self._own = (_local_address_towards(relay), link.port)
        except OSError:
            raise AppVideoError("network_unavailable") from None
        link.relay = relay
        own = f"{self._own[0]}:{self._own[1]}"
        self._called = True
        response = await self._async_request("POST", self._path("v2", "p2pCall"), json_data={
            "aesIV": iv.hex().upper(),
            "aesKey": key.hex().upper(),
            "mediaStreams": "both",
            "mobileUUID": self._app_id,
            # The relay is how a camera on another network can reach us.
            "offerData": json.dumps([{
                "host": own, "protocol": "UDP", "srflx_0": own, "srflx_1": f"{relay[0]}:{relay[1]}",
            }]),
            "protocols": "udp",
            "pttEnabled": "false",
            "sessionId": self._session_id,
            "sourceType": "live",
            "srcDeviceId": self._client.auth.device_id,
            "streamSourceQuality": self._quality,
        })
        self._accept(response)
        link.add_remotes([relay])
        self._keeper = asyncio.create_task(link.async_keep_connected(), name="Qubo camera link")
        while not link.has_media:
            if self._refusal:
                raise AppVideoError(self._refusal)
            await asyncio.sleep(0.05)

    async def _async_listen(self) -> None:
        try:
            await self._listener.start(connect_timeout=_REQUEST_TIMEOUT)
            subscribed = await self._listener.wait_subscribed()
        except QuboAuthError:
            raise
        except (ImportError, OSError, TimeoutError, QuboError):
            subscribed = False
        if not subscribed:
            raise AppVideoError("messages_unavailable")

    async def _async_request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Retry within the opening deadline; Qubo's servers fail now and then."""
        limited = 0
        while True:
            try:
                async with asyncio.timeout(_REQUEST_TIMEOUT):
                    return await self._client.request(method, path, **kwargs)
            except QuboAuthError:
                raise
            except TimeoutError:
                pass
            except QuboError as err:
                # ERR_STM_019 also counts recently closed sessions for a while.
                # Wait briefly, then let the caller fall back or back off.
                if "limit" in str(err).split(" on POST ", 1)[0].lower():
                    limited += 1
                    if limited == _LIMIT_TRIES:
                        raise AppVideoError("viewer_limit") from None
            await asyncio.sleep(_RETRY_DELAY * (1 + limited))

    def _on_cloud_message(self, data: Any) -> None:
        # Calls from phones appear here too; accept replies to this one only.
        if self._session_id is None or self._session_id not in map(str, find_values(data, "sessionId")):
            return
        text = json.dumps(data)
        for label, reason in (("p2pMaxLimitError", "viewer_limit"), ("p2pCallCancelled", "call_cancelled")):
            if label in text:
                self._refusal = reason
        self._accept(data)

    def _accept(self, data: Any) -> None:
        if self._link is None:
            return
        for name in ("offerResponse", "offerData"):
            for value in find_values(data, name):
                self._link.add_remotes([item for item in parse_candidates(value) if item != self._own])

    async def async_close(self) -> None:
        """Hang up and give the session back; safe to call more than once."""
        if self._closing is None:
            self._closing = asyncio.create_task(self._async_close())
        await asyncio.shield(self._closing)

    async def _async_close(self) -> None:
        if self._keeper is not None:
            self._keeper.cancel()
        steps: list[Callable[[], Awaitable[Any]]] = []
        if self._session_id is not None:
            if self._called:
                steps.append(lambda: self._listener.publish_service_command(
                    self._device.device_id, "p2pStreaming", "endP2pCall",
                    {"sessionId": self._session_id}, timeout=_CLOSE_TIMEOUT,
                ))
            steps.append(lambda: self._client.request("PUT", self._path("v3", "p2p"), json_data={
                "userAppID": self._viewer_id, "appSessionId": self._session_id, "isPTT": False,
            }))
        await asyncio.gather(*(_attempt(step) for step in steps))
        if self._link is not None:
            self._link.close()
        if self._listener is not None:
            with suppress(OSError, TimeoutError, QuboError):
                async with asyncio.timeout(_CLOSE_TIMEOUT):
                    await self._listener.stop()
