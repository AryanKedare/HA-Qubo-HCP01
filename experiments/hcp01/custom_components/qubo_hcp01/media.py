"""Loopback MPEG-TS bridge for relays that mislabel HEVC as H.264.

Adapted behavior from qubopy PR #6; no unreleased qubopy API is required.
One FFmpeg process owns each connection. HA reconnects after EOF or a stall,
and the next connection obtains a fresh authenticated cloud session.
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
        "-f", "mpegts", "pipe:1",
    ]


class HevcBridge:
    """Serve a single cloud consumer to HA on a private loopback URL."""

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
        self._consumer = asyncio.Lock()
        self._start_lock = asyncio.Lock()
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
            self.url = None

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, status: str) -> None:
        writer.write(f"HTTP/1.0 {status}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode())
        await asyncio.wait_for(writer.drain(), 5)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._clients.add(task)
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            request_line = header.split(b"\r\n", 1)[0].decode("ascii")
            parts = request_line.split(" ")
            if len(parts) != 3 or parts[0] != "GET" or parts[1] != self._path:
                await self._reply(writer, "404 Not Found")
                return
            if self._consumer.locked():
                await self._reply(writer, "409 Conflict")
                return
            async with self._consumer:
                await self._pump(writer)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, UnicodeError, ConnectionError, OSError):
            pass
        finally:
            writer.close()
            with suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 5)
            self._clients.discard(task)

    async def _pump(self, writer: asyncio.StreamWriter) -> None:
        source = None
        process = None
        headers_sent = False
        try:
            source = await self.get_source()
            if not source:
                await self._reply(writer, "503 Service Unavailable")
                return
            argv = ffmpeg_arguments(self.binary, str(source))
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            while True:
                chunk = await asyncio.wait_for(process.stdout.read(65536), self.stall_timeout)
                if not chunk:
                    break
                if not headers_sent:
                    writer.write(b"HTTP/1.0 200 OK\r\nContent-Type: video/mp2t\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n")
                    headers_sent = True
                writer.write(chunk)
                await asyncio.wait_for(writer.drain(), 10)
            if not headers_sent:
                await self._reply(writer, "502 Bad Gateway")
        except asyncio.CancelledError:
            raise
        except Exception as err:
            # FFmpeg/vendor errors can contain signed URLs. Never log argv or
            # exception text, and send no cloud details to the HTTP consumer.
            _LOGGER.debug("HEVC bridge ended: %s", type(err).__name__)
            if not headers_sent:
                with suppress(Exception):
                    await self._reply(writer, "502 Bad Gateway")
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
