"""Shared MPEG-TS output for relays that mislabel HEVC as H.264.

Adapted behavior from qubopy PR #6; no unreleased qubopy API is required.
Concurrent local readers share one FFmpeg process and a cloud session. The
bridge serializes producer restarts so HomeKit does not join a dying stream.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import io
import logging
import secrets
from typing import Awaitable, Callable
from urllib.parse import urlsplit

import certifi

_LOGGER = logging.getLogger(__name__)


def _hardware_h264_arguments() -> list[str]:
    """Keep the Pi 4 encoder within 1080p and a two-second GOP.

    A fixed-size output also handles the 3MP HCP01 source. Merely advertising
    HomeKit's max_width/max_height does not resize its live FFmpeg input.
    """
    return [
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", "fps=15,scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p",
        "-c:v", "h264_v4l2m2m", "-b:v", "3000k", "-maxrate", "3000k",
        "-bufsize", "6000k", "-g", "30", "-bf", "0",
        # Supply sequence headers at keyframes for late-joining local readers.
        "-bsf:v", "dump_extra=freq=keyframe", "-c:a", "copy",
    ]


def _valid_h264_sample(data: bytes) -> bool:
    """Decode only our generated black test frames, never a camera image."""
    import av

    try:
        with av.open(io.BytesIO(data), format="mpegts") as container:
            video = container.streams.video[0]
            if video.codec_context.name != "h264":
                return False
            count = 0
            keys: list[int] = []
            last_keyframe = None
            for packet in container.demux(video):
                if packet.is_keyframe:
                    last_keyframe = bytes(packet)
                for frame in packet.decode():
                    if (frame.width, frame.height) != (1920, 1080):
                        return False
                    if frame.key_frame:
                        keys.append(count)
                    count += 1
            if (
                count != 35 or len(keys) < 2 or keys[0] != 0
                or count - keys[-1] > 30 or last_keyframe is None
                or any(b - a > 30 for a, b in zip(keys, keys[1:]))
            ):
                return False
            # A new subscriber must decode the second GOP without the first.
            decoder = av.CodecContext.create("h264", "r")
            return bool(decoder.decode(av.Packet(last_keyframe)) + decoder.decode(None))
    except (av.error.FFmpegError, IndexError, StopIteration, ValueError):
        return False


async def async_check_hardware_h264(binary: str, *, timeout: float = 10) -> bool:
    """Verify encoding AND decoding inside HA Core before saving the option."""
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            binary, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=1920x1080:r=15",
            *_hardware_h264_arguments(), "-frames:v", "35", "-an",
            "-f", "mpegts", "pipe:1",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        data, _ = await asyncio.wait_for(process.communicate(), timeout)
        return process.returncode == 0 and await asyncio.to_thread(_valid_h264_sample, data)
    except (OSError, TimeoutError):
        return False
    finally:
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 3)


def ffmpeg_arguments(
    binary: str, source: str, *, force_hevc: bool = True, hardware_h264: bool = False
) -> list[str]:
    """The decoder override must precede -i; -copyinkf is an output option."""
    parsed = urlsplit(source)
    if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
        raise ValueError("An authenticated RTSP/RTSPS cloud source is required")
    return [
        binary, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", "15000000",
        "-tls_verify", "1", "-ca_file", certifi.where(),
        *(["-c:v", "hevc"] if force_hevc else []),
        "-i", source,
        *(_hardware_h264_arguments() if hardware_h264 else ["-c", "copy"]),
        *(["-copyinkf"] if force_hevc and not hardware_h264 else []),
        # Repeat PAT/PMT at video frames so newly joined consumers can
        # identify the TS programs without waiting for the next table cycle.
        "-mpegts_flags", "+pat_pmt_at_frames",
        "-f", "mpegts", "pipe:1",
    ]


class HevcBridge:
    """Fan out one authenticated cloud MPEG-TS stream to concurrent local viewers.

    Home Assistant Stream, go2rtc and snapshots can all access the same loopback
    URL. One producer owns the Qubo stream lease and FFmpeg process; bounded
    subscriber queues prevent slow viewers from blocking the shared producer.
    """

    # A HomeKit FFmpeg transcoder may briefly pause input during startup.
    # At 64 KiB per chunk this permits up to 4 MiB per local reader.
    _QUEUE_SIZE = 64

    def __init__(
        self,
        binary: str,
        get_source: Callable[[], Awaitable[str | None]],
        release_source: Callable[[str], Awaitable[None]],
        *,
        stall_timeout: float = 15,
        hardware_h264: bool = False,
    ) -> None:
        self.binary = binary
        self.get_source = get_source
        self.release_source = release_source
        self.stall_timeout = stall_timeout
        self.hardware_h264 = hardware_h264
        self._path = f"/{secrets.token_urlsafe(32)}/stream.ts"
        self._server: asyncio.Server | None = None
        self._clients: set[asyncio.Task] = set()
        self._subscribers: set[asyncio.Queue[bytes | str | None]] = set()
        self._producer: asyncio.Task | None = None
        self._start_lock = asyncio.Lock()
        self._producer_lock = asyncio.Lock()
        self.url: str | None = None

    async def async_start(self) -> str:
        async with self._start_lock:
            if self._server is None:
                self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=8192)
                port = self._server.sockets[0].getsockname()[1]
                self.url = f"http://127.0.0.1:{port}{self._path}"
            assert self.url is not None
            return self.url

    async def async_close(self) -> None:
        async with self._start_lock:
            if self._server is not None:
                self._server.close()
                await self._server.wait_closed()
                self._server = None
            tasks = list(self._clients)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if self._producer is not None:
                if not self._producer.done():
                    self._producer.cancel()
                await asyncio.gather(self._producer, return_exceptions=True)
                self._producer = None
            self._subscribers.clear()
            self.url = None

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, status: str) -> None:
        writer.write(f"HTTP/1.0 {status}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode())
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
                if not self._subscribers and self._producer is not None and not self._producer.done():
                    self._producer.cancel()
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
        try:
            source = await self.get_source()
            if not source:
                self._broadcast("503 Service Unavailable")
                return
            argv = ffmpeg_arguments(self.binary, str(source), hardware_h264=self.hardware_h264)
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            received_data = False
            while self._subscribers:
                chunk = await asyncio.wait_for(process.stdout.read(65536), self.stall_timeout)
                if not chunk:
                    _LOGGER.warning(
                        "HCP01 HEVC media producer closed (%s)",
                        "after video data" if received_data else "before video data",
                    )
                    break
                received_data = True
                self._broadcast(chunk)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            _LOGGER.warning("HCP01 HEVC media producer timed out")
        except Exception as err:
            # FFmpeg/vendor errors can contain signed URLs. Never log argv or
            # exception text, and send no cloud details to the HTTP consumer.
            _LOGGER.warning("HCP01 HEVC media producer failed (%s)", type(err).__name__)
        finally:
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
            self._broadcast(None)
