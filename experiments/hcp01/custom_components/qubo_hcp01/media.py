"""Loopback MPEG-TS bridge for relays that mislabel HEVC as H.264.

Adapted behavior from qubopy PR #6; no unreleased qubopy API is required.
Concurrent local readers share one FFmpeg process and a cloud session. The
bridge serializes producer restarts so HomeKit does not join a dying stream.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import secrets
from typing import Awaitable, Callable
from urllib.parse import urlsplit

import certifi

_LOGGER = logging.getLogger(__name__)


def ffmpeg_arguments(binary: str, source: str, *, force_hevc: bool = True) -> list[str]:
    """The decoder override must precede -i; -copyinkf is an output option."""
    parsed = urlsplit(source)
    if parsed.scheme not in ("rtsp", "rtsps") or not parsed.hostname:
        raise ValueError("An authenticated RTSP/RTSPS cloud source is required")
    return [
        binary, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", "15000000",
        "-tls_verify", "1", "-ca_file", certifi.where(),
        *(["-c:v", "hevc"] if force_hevc else []),
        "-i", source, "-c", "copy",
        *(["-copyinkf"] if force_hevc else []),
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
    ) -> None:
        self.binary = binary
        self.get_source = get_source
        self.release_source = release_source
        self.stall_timeout = stall_timeout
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
            argv = ffmpeg_arguments(self.binary, str(source))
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
