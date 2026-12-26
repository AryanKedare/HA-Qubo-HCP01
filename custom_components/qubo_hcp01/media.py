"""Shared MPEG-TS output for relays that mislabel HEVC as H.264.

Adapted behavior from qubopy PR #6; no unreleased qubopy API is required.
Concurrent local readers share one FFmpeg process and a cloud session. The
bridge serializes producer restarts so HomeKit does not join a dying stream.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
import io
import logging
from math import ceil
import secrets
from time import monotonic
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import certifi

from .video_constants import CONF_H264_OUTPUT, CONF_HARDWARE_H264, VIDEO_OUTPUTS

_LOGGER = logging.getLogger(__name__)


def video_output_mode(options: Mapping) -> str:
    """Honor explicit output selection and retain the 0.3.4 Pi option."""
    value = options.get(CONF_H264_OUTPUT)
    if value in VIDEO_OUTPUTS:
        return value
    return "pi4" if options.get(CONF_HARDWARE_H264) is True else "original"


@dataclass(frozen=True)
class H264ProbeResult:
    output: str
    status: str
    return_code: int | None = None
    decoded_frames: int | None = None

    def as_dict(self) -> dict:
        """No stderr, argv, device paths or arbitrary exception messages."""
        return {
            "output": self.output, "status": self.status,
            "return_code": self.return_code, "decoded_frames": self.decoded_frames,
        }


def _h264_arguments(output: str) -> list[str]:
    """Keep the Pi 4 encoder within 1080p and a two-second GOP.

    A fixed-size output also handles the 3MP HCP01 source. Merely advertising
    HomeKit's max_width/max_height does not resize its live FFmpeg input.
    """
    if output == "software":
        encoder = [
            "-c:v", "libx264", "-preset", "superfast", "-tune", "zerolatency",
            "-profile:v", "high", "-threads:v", "2", "-sc_threshold", "0",
        ]
    elif output == "pi4":
        encoder = ["-c:v", "h264_v4l2m2m"]
    else:
        raise ValueError("An H.264 output must be selected")
    return [
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", "fps=15,scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p",
        *encoder, "-b:v", "3000k", "-maxrate", "3000k",
        "-bufsize", "6000k", "-g", "30", "-bf", "0",
        # Supply sequence headers at keyframes for late-joining local readers.
        "-bsf:v", "dump_extra=freq=keyframe", "-c:a", "copy",
    ]


def _inspect_h264_sample(data: bytes) -> tuple[str, int]:
    """Decode only our generated black test frames, never a camera image."""
    import av

    count = 0
    try:
        with av.open(io.BytesIO(data), format="mpegts") as container:
            video = container.streams.video[0]
            if video.codec_context.name != "h264":
                return "invalid_video", count
            keys: list[int] = []
            last_keyframe = None
            for packet in container.demux(video):
                if packet.is_keyframe:
                    last_keyframe = bytes(packet)
                for frame in packet.decode():
                    if (frame.width, frame.height) != (1920, 1080):
                        return "invalid_dimensions", count
                    if frame.key_frame:
                        keys.append(count)
                    count += 1
            if (
                not 31 <= count <= 35 or len(keys) < 2 or keys[0] != 0
                or count - keys[-1] > 30 or last_keyframe is None
                or any(b - a > 30 for a, b in zip(keys, keys[1:]))
            ):
                return "invalid_keyframes", count
            # A new subscriber must decode the second GOP without the first.
            try:
                decoder = av.CodecContext.create("h264", "r")
                if not decoder.decode(av.Packet(last_keyframe)) + decoder.decode(None):
                    return "missing_keyframe_headers", count
            except av.error.FFmpegError:
                return "missing_keyframe_headers", count
            return "passed", count
    except (av.error.FFmpegError, IndexError, StopIteration, ValueError):
        return "invalid_video", count


def _valid_h264_sample(data: bytes) -> bool:
    return _inspect_h264_sample(data)[0] == "passed"


def _probe_failure_status(stderr: bytes) -> str:
    text = stderr.decode("utf-8", errors="replace").lower()
    for fragments, status in [
        (("unknown encoder", "encoder not found"), "encoder_missing"),
        (("permission denied", "operation not permitted"), "permission_denied"),
        (("device or resource busy", "resource temporarily unavailable"), "device_busy"),
        (("cannot allocate memory", "out of memory"), "memory_unavailable"),
        (("could not find a valid device", "no such device"), "device_unavailable"),
        (("no such filter", "unknown input format"), "filters_unavailable"),
    ]:
        if any(fragment in text for fragment in fragments):
            return status
    return "encoder_failed"


async def async_probe_h264(binary: str, output: str, *, timeout: float = 15) -> H264ProbeResult:
    """Verify encoding AND decoding inside HA Core before saving the option."""
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            binary, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=15",
            *_h264_arguments(output), "-frames:v", "35", "-an",
            "-f", "mpegts", "pipe:1",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        data, stderr = await asyncio.wait_for(process.communicate(), timeout)
        if process.returncode != 0:
            return H264ProbeResult(output, _probe_failure_status(stderr or b""), process.returncode)
        status, count = await asyncio.to_thread(_inspect_h264_sample, data)
        return H264ProbeResult(output, status, process.returncode, count)
    except FileNotFoundError:
        return H264ProbeResult(output, "binary_missing")
    except PermissionError:
        return H264ProbeResult(output, "permission_denied")
    except OSError:
        return H264ProbeResult(output, "encoder_failed")
    except TimeoutError:
        return H264ProbeResult(output, "timed_out")
    finally:
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 3)


async def async_check_hardware_h264(binary: str, *, timeout: float = 15) -> bool:
    """Retain the original helper for consumers of the 0.3.4 probe."""
    return (await async_probe_h264(binary, "pi4", timeout=timeout)).status == "passed"


def ffmpeg_arguments(
    binary: str, source: str | None, *, force_hevc: bool = True, h264_output: str = "original"
) -> list[str]:
    """The decoder override must precede -i; -copyinkf is an output option.

    Without a source, correctly labeled MPEG-TS from the app route is piped in.
    """
    if source is None:
        force_hevc = False
        # Probe for one second rather than FFmpeg's default of five.
        source_arguments = ["-analyzeduration", "1000000", "-f", "mpegts", "-i", "pipe:0"]
    else:
        parsed = urlsplit(source)
        if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
            raise ValueError("An authenticated RTSP/RTSPS cloud source is required")
        source_arguments = [
            "-rtsp_transport", "tcp", "-timeout", "15000000",
            "-tls_verify", "1", "-ca_file", certifi.where(),
            *(["-c:v", "hevc"] if force_hevc else []),
            "-i", source,
        ]
    return [
        binary, "-nostdin", "-hide_banner", "-loglevel", "error",
        *source_arguments,
        *(["-c", "copy"] if h264_output == "original" else _h264_arguments(h264_output)),
        *(["-copyinkf"] if force_hevc and h264_output == "original" else []),
        # Repeat PAT/PMT at video frames so newly joined consumers can
        # identify the TS programs without waiting for the next table cycle.
        "-mpegts_flags", "+pat_pmt_at_frames",
        "-f", "mpegts", "pipe:1",
    ]


async def _async_pipe(read: Callable[[], Awaitable[bytes]], stdin: asyncio.StreamWriter) -> None:
    """Pass app-route media to FFmpeg; closing the pipe lets it finish."""
    try:
        while data := await read():
            stdin.write(data)
            await stdin.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        stdin.close()


class HevcBridge:
    """Fan out one authenticated cloud MPEG-TS stream to concurrent local viewers.

    Home Assistant Stream, go2rtc and snapshots can all access the same loopback
    URL. One producer owns the Qubo stream lease and FFmpeg process; bounded
    subscriber queues prevent slow viewers from blocking the shared producer.
    """

    # A HomeKit FFmpeg transcoder may briefly pause input during startup.
    # At 64 KiB per chunk this permits up to 4 MiB per local reader.
    _QUEUE_SIZE = 64

    # Qubo counts a closed app-route session against a small limit for about
    # half a minute. Keep one briefly so that reopening the camera reuses it.
    _LINGER = 20

    def __init__(
        self,
        binary: str,
        get_source: Callable[[], Awaitable[Any]],
        release_source: Callable[[Any], Awaitable[None]],
        *,
        stall_timeout: float = 15,
        h264_output: str = "original",
        force_hevc: bool = True,
    ) -> None:
        self.binary = binary
        self.get_source = get_source
        self.release_source = release_source
        self.stall_timeout = stall_timeout
        if h264_output not in VIDEO_OUTPUTS:
            raise ValueError("Unsupported video output")
        self.h264_output = h264_output
        self.force_hevc = force_hevc
        self._path = f"/{secrets.token_urlsafe(32)}/stream.ts"
        self._server: asyncio.Server | None = None
        self._clients: set[asyncio.Task] = set()
        self._subscribers: set[asyncio.Queue[bytes | str | None]] = set()
        self._producer: asyncio.Task | None = None
        self._lingers = False
        self._idle_timer: asyncio.TimerHandle | None = None
        self._start_lock = asyncio.Lock()
        self._producer_lock = asyncio.Lock()
        self._retry_at = 0.0
        self._failures = 0
        self._attempts = 0
        self._status = "idle"
        self._last_failure: dict | None = None
        self.url: str | None = None

    def diagnostic_data(self) -> dict:
        """Fixed labels and counts only; no source URL, argv or stderr."""
        return {
            "status": self._status,
            "producer_attempts": self._attempts,
            "consecutive_failures": self._failures,
            "retry_in_seconds": max(0, ceil(self._retry_at - monotonic())),
            "last_failure": self._last_failure,
        }

    async def async_start(self) -> str:
        async with self._start_lock:
            if self._server is None:
                self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=8192)
                port = self._server.sockets[0].getsockname()[1]
                self.url = f"http://127.0.0.1:{port}{self._path}"
                self._status = "idle"
            assert self.url is not None
            return self.url

    def _viewers_left(self) -> None:
        """Stop the producer now, or shortly if it uses the app route."""
        self._stop_idle_timer()
        if self._lingers:
            self._idle_timer = asyncio.get_running_loop().call_later(self._LINGER, self._stop_if_idle)
        else:
            self._cancel_producer()

    def _stop_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _stop_if_idle(self) -> None:
        self._idle_timer = None
        if not self._subscribers:
            self._cancel_producer()

    async def async_close(self) -> None:
        async with self._start_lock:
            server, self._server = self._server, None
            if server is not None:
                server.close()
            tasks = list(self._clients)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if self._producer is not None:
                self._cancel_producer()
                await asyncio.gather(self._producer, return_exceptions=True)
                self._producer = None
            self._stop_idle_timer()
            if server is not None:
                # This waits for open connections, so viewers are ended first.
                await server.wait_closed()
            self._subscribers.clear()
            self.url = None
            self._status = "closed"

    def _cancel_producer(self) -> None:
        """Cancel once; a second cancel would interrupt the lease cleanup."""
        producer = self._producer
        if producer is not None and not producer.done() and not producer.cancelling():
            producer.cancel()

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, status: str, retry_after: int | None = None) -> None:
        retry = f"Retry-After: {retry_after}\r\n" if retry_after is not None else ""
        writer.write(f"HTTP/1.0 {status}\r\nConnection: close\r\nContent-Length: 0\r\n{retry}\r\n".encode())
        await asyncio.wait_for(writer.drain(), 5)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._clients.add(task)
        subscriber: asyncio.Queue[bytes | str | None] | None = None
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            request_line = header.split(b"\r\n", 1)[0].decode("ascii")
            parts = request_line.split(" ")
            if len(parts) != 3 or parts[0] != "GET" or parts[1] != self._path:
                await self._reply(writer, "404 Not Found")
                return

            # A recently disconnected last viewer may have cancelled the
            # producer while it is still cleaning up its cloud lease. Wait
            # for that task to finish *before* subscribing the new viewer,
            # otherwise its final broadcast(None) closes the new stream.
            async with self._producer_lock:
                producer = self._producer
                if producer is not None and (producer.done() or producer.cancelling()):
                    await asyncio.gather(producer, return_exceptions=True)
                    self._producer = None
                if self._producer is None and (remaining := self._retry_at - monotonic()) > 0:
                    await self._reply(writer, "503 Service Unavailable", ceil(remaining))
                    return
                subscriber = asyncio.Queue(maxsize=self._QUEUE_SIZE)
                self._subscribers.add(subscriber)
                if self._producer is None:
                    self._producer = asyncio.create_task(self._pump_shared())
            await self._serve(writer, subscriber)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, UnicodeError, ConnectionError, OSError):
            pass
        finally:
            if subscriber is not None:
                self._subscribers.discard(subscriber)
                if not self._subscribers:
                    self._viewers_left()
            writer.close()
            with suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 5)
            self._clients.discard(task)

    async def _serve(
        self, writer: asyncio.StreamWriter, subscriber: asyncio.Queue[bytes | str | None]
    ) -> None:
        headers_sent = False
        failure_status = "502 Bad Gateway"
        while True:
            chunk = await subscriber.get()
            if chunk is None:
                if not headers_sent:
                    await self._reply(writer, failure_status)
                return
            if isinstance(chunk, str):
                failure_status = chunk
                continue
            if not headers_sent:
                writer.write(
                    b"HTTP/1.0 200 OK\r\nContent-Type: video/mp2t\r\n"
                    b"Cache-Control: no-store\r\nConnection: close\r\n\r\n"
                )
                headers_sent = True
            writer.write(chunk)
            await asyncio.wait_for(writer.drain(), 10)

    def _broadcast(self, item: bytes | str | None) -> None:
        for subscriber in tuple(self._subscribers):
            try:
                subscriber.put_nowait(item)
            except asyncio.QueueFull:
                # A stalled reader must not slow down the other camera viewers.
                # Terminate that subscriber rather than buffer unbounded video.
                _LOGGER.debug("HEVC bridge disconnected a slow local reader")
                self._subscribers.discard(subscriber)
                while not subscriber.empty():
                    subscriber.get_nowait()
                subscriber.put_nowait(None)

    async def _pump_shared(self) -> None:
        source = None
        process = None
        feeder = None
        stage = "source"
        reason = None
        error_class = None
        self._attempts += 1
        self._status = "starting"
        try:
            source = await self.get_source()
            if not source:
                reason = "source_unavailable"
                self._broadcast("503 Service Unavailable")
                return
            stage = "producer"
            # The app route supplies MPEG-TS itself instead of a cloud URL.
            feed = getattr(source, "read", None)
            self._lingers = feed is not None
            if feed is not None and self.h264_output == "original":
                read = feed
            else:
                argv = ffmpeg_arguments(
                    self.binary, None if feed else str(source),
                    force_hevc=self.force_hevc, h264_output=self.h264_output,
                )
                process = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE if feed else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                if feed is not None:
                    feeder = asyncio.create_task(_async_pipe(feed, process.stdin))
                read = partial(process.stdout.read, 65536)
            received_data = False
            while self._subscribers or self._lingers:
                chunk = await asyncio.wait_for(read(), self.stall_timeout)
                if not chunk:
                    reason = "producer_eof" if received_data else "producer_empty"
                    break
                received_data = True
                self._status = "streaming"
                self._failures = 0
                self._retry_at = 0
                self._last_failure = None
                self._broadcast(chunk)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            reason = f"{stage}_timeout"
            error_class = "TimeoutError"
        except Exception as err:
            # FFmpeg/vendor errors can contain signed URLs. Never log argv or
            # exception text, and send no cloud details to the HTTP consumer.
            reason = f"{stage}_error"
            error_class = type(err).__name__
        finally:
            self._lingers = False
            self._stop_idle_timer()
            if feeder is not None:
                feeder.cancel()
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    with suppress(Exception):
                        await asyncio.wait_for(process.wait(), 3)
            if source is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self.release_source(source), 5)
            if reason is not None:
                self._failures += 1
                delay = min(60, 5 * 2 ** min(self._failures - 1, 4))
                self._retry_at = monotonic() + delay
                self._status = "backoff"
                self._last_failure = {
                    "reason": reason, "error": error_class,
                    "return_code": process.returncode if process is not None else None,
                }
                _LOGGER.warning("Qubo video retry in %s seconds (%s, %s)", delay, reason, error_class or "no exception")
            else:
                self._status = "idle"
            self._broadcast(None)
