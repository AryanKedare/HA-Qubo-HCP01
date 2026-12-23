"""Standard go2rtc WebRTC signalling for an explicitly configured stream.

This module transports offers and candidates. It does not create a Qubo
camera backchannel or implement any camera-specific media protocol.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, field
import logging
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from aiohttp import ClientSession
from go2rtc_client import Go2RtcRestClient
from go2rtc_client.ws import Go2RtcWsClient
from go2rtc_client.ws.messages import (
    WebRTCAnswer as RelayAnswer,
    WebRTCCandidate as RelayCandidate,
    WebRTCOffer,
    WsError,
)
from webrtc_models import RTCIceCandidateInit, RTCIceServer

from homeassistant.components.camera import (
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

_STREAM_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_SIGNAL_TIMEOUT = 15
_ANSWER_TIMEOUT = 20
_CLOSE_TIMEOUT = 5
_MAX_SESSIONS = 8
_WIRE_LOGGER = logging.getLogger("go2rtc_client.ws.client")
_LOG_FILTER_USERS = 0


class _WireLogFilter(logging.Filter):
    """The pinned client logs malformed wire data; retain only a fixed event.

    These formats are specific to go2rtc-client 0.4.0. Filtering only its
    error paths also protects another HA consumer of that same logger.
    Connection messages retain their credential-free validated base URL.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and record.msg.startswith(
            (
                "Invalid message received:",
                "Received unexpected message:",
                "Error on subscriber callback",
                "Error received:",
                "Received unknown message:",
            )
        ):
            record.msg = "go2rtc WebRTC communication error"
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


_WIRE_LOG_FILTER = _WireLogFilter()


def validate_relay_url(value: Any) -> str:
    """Accept only a root HTTP(S) base URL without embedded credentials."""
    if not isinstance(value, str):
        raise ValueError("Enter an HTTP or HTTPS relay base URL")
    value = value.strip()
    if (
        not value
        or len(value) > 2048
        or "?" in value
        or "#" in value
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("Enter a relay base URL without credentials, path, query or fragment")
    try:
        parts = urlsplit(value)
        port = parts.port
        valid = (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and bool(parts.netloc)
            and "@" not in parts.netloc
            and parts.username is None
            and parts.password is None
            and parts.path in ("", "/")
            and (port is None or 1 <= port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Enter a relay base URL without credentials, path, query or fragment")
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def validate_relay_stream_name(value: Any) -> str:
    """A named stream cannot be an arbitrary URL or executable source."""
    if not isinstance(value, str) or _STREAM_NAME.fullmatch(value) is None:
        raise ValueError("Use a stream name of 1–128 letters, digits, dots, underscores or hyphens")
    return value


async def async_validate_relay(
    session: ClientSession, relay_url: str, stream_name: str
) -> None:
    """Check the standard API and registered stream, without changing config.

    A registered name does not prove that its camera supports return audio.
    Caller keeps ownership of the supplied TLS-verifying HTTP session.
    """
    url = validate_relay_url(relay_url)
    name = validate_relay_stream_name(stream_name)
    client = Go2RtcRestClient(session, url)
    try:
        async with asyncio.timeout(_SIGNAL_TIMEOUT):
            await client.validate_server_version()
            streams = await client.streams.list()
    except Exception:
        raise HomeAssistantError("The go2rtc relay could not be reached or is unsupported") from None
    if name not in streams:
        raise HomeAssistantError("The named camera stream does not exist on the relay")


@dataclass
class _RelaySession:
    client: Go2RtcWsClient
    send_message: WebRTCSendMessage
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    unsubscribe: Callable[[], None] | None = None
    answer_timer: asyncio.TimerHandle | None = None
    answered: bool = False
    operations: set[asyncio.Task[Any]] = field(default_factory=set)


class QuboRelayController:
    """Own one standard go2rtc WebSocket for each HA WebRTC session."""

    def __init__(
        self,
        hass: HomeAssistant,
        session: ClientSession,
        relay_url: str,
        stream_name: str,
    ) -> None:
        self._hass = hass
        self._http_session = session
        self._url = validate_relay_url(relay_url)
        self._stream = validate_relay_stream_name(stream_name)
        self._sessions: dict[str, _RelaySession] = {}
        self._closing: set[asyncio.Task[None]] = set()
        self._closed = False
        self._close_complete = asyncio.Event()
        global _LOG_FILTER_USERS
        if _LOG_FILTER_USERS == 0:
            _WIRE_LOGGER.addFilter(_WIRE_LOG_FILTER)
        _LOG_FILTER_USERS += 1

    @callback
    def _emit(self, session_id: str, state: _RelaySession, message: Any) -> None:
        if self._sessions.get(session_id) is not state:
            return
        try:
            state.send_message(message)
        except Exception:
            # Do not let the dependency log a callback traceback containing SDP.
            self.close_session(session_id)

    @callback
    def _on_message(self, session_id: str, state: _RelaySession, message: Any) -> None:
        if self._sessions.get(session_id) is not state:
            return
        if isinstance(message, RelayAnswer):
            state.answered = True
            if state.answer_timer:
                state.answer_timer.cancel()
                state.answer_timer = None
            self._emit(session_id, state, WebRTCAnswer(message.sdp))
        elif isinstance(message, RelayCandidate):
            self._emit(session_id, state, WebRTCCandidate(RTCIceCandidateInit(message.candidate)))
        elif isinstance(message, WsError):
            self._emit(
                session_id, state,
                WebRTCError("qubo_relay_stream_failed", "The relay could not start this camera stream"),
            )
            self.close_session(session_id)

    async def async_handle_offer(
        self,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
        ice_servers: list[RTCIceServer] | None = None,
    ) -> None:
        """Forward an offer through the established client, without logging it."""
        if self._closed or session_id in self._sessions or len(self._sessions) >= _MAX_SESSIONS:
            with suppress(Exception):
                send_message(WebRTCError("qubo_relay_unavailable", "The camera relay is unavailable or busy"))
            return
        client = Go2RtcWsClient(self._http_session, self._url, source=self._stream)
        state = _RelaySession(client, send_message)
        self._sessions[session_id] = state
        state.unsubscribe = client.subscribe(
            lambda message: self._on_message(session_id, state, message)
        )
        operation = asyncio.current_task()
        if operation is not None:
            state.operations.add(operation)
        try:
            # Serialize candidates and cleanup with opening the offer. A close
            # during connect must never let a late candidate reopen the socket.
            async with state.lock, asyncio.timeout(_SIGNAL_TIMEOUT):
                await client.connect()
                if self._sessions.get(session_id) is not state:
                    return
                await client.send(WebRTCOffer(offer_sdp, deepcopy(ice_servers or [])))
                if self._sessions.get(session_id) is state and not state.answered:
                    state.answer_timer = asyncio.get_running_loop().call_later(
                        _ANSWER_TIMEOUT, self._answer_timeout, session_id, state
                    )
        except asyncio.CancelledError:
            self.close_session(session_id)
            raise
        except Exception:
            self._emit(
                session_id, state,
                WebRTCError("qubo_relay_connection_failed", "The camera relay could not be opened"),
            )
            self.close_session(session_id)
        finally:
            if operation is not None:
                state.operations.discard(operation)

    @callback
    def _answer_timeout(self, session_id: str, state: _RelaySession) -> None:
        self._emit(
            session_id, state,
            WebRTCError("qubo_relay_timeout", "The camera relay did not answer in time"),
        )
        if self._sessions.get(session_id) is state:
            self.close_session(session_id)

    async def async_on_candidate(self, session_id: str, candidate: RTCIceCandidateInit) -> None:
        """Forward ICE only to an active session; never create one from ICE."""
        if self._closed or (state := self._sessions.get(session_id)) is None:
            return
        operation = asyncio.current_task()
        if operation is not None:
            state.operations.add(operation)
        try:
            async with state.lock, asyncio.timeout(_SIGNAL_TIMEOUT):
                if self._sessions.get(session_id) is state:
                    await state.client.send(RelayCandidate(candidate.candidate))
        except asyncio.CancelledError:
            self.close_session(session_id)
            raise
        except Exception:
            self._emit(
                session_id, state,
                WebRTCError("qubo_relay_candidate_failed", "The camera relay connection failed"),
            )
            self.close_session(session_id)
        finally:
            if operation is not None:
                state.operations.discard(operation)

    @callback
    def close_session(self, session_id: str) -> None:
        """Detach callbacks immediately and close transport in an HA task."""
        if (state := self._sessions.pop(session_id, None)) is None:
            return
        if state.answer_timer:
            state.answer_timer.cancel()
            state.answer_timer = None
        if state.unsubscribe:
            with suppress(Exception):
                state.unsubscribe()
            state.unsubscribe = None
        current = asyncio.current_task()
        for operation in tuple(state.operations):
            if operation is not current and not operation.done():
                operation.cancel()
        task = self._hass.async_create_task(self._async_close_transport(state))
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _async_close_transport(self, state: _RelaySession) -> None:
        with suppress(Exception):
            async with asyncio.timeout(_CLOSE_TIMEOUT):
                async with state.lock:
                    # The pinned client's close awaits its cancelled receiver.
                    # Gather retrieves that child cancellation without confusing
                    # it with cancellation of this HA cleanup task.
                    await asyncio.gather(state.client.close(), return_exceptions=True)

    async def async_close(self) -> None:
        """Close every signalling session; leave the caller's HTTP session open."""
        if self._closed:
            await self._close_complete.wait()
            return
        self._closed = True
        try:
            for session_id in tuple(self._sessions):
                self.close_session(session_id)
            if self._closing:
                await asyncio.gather(*tuple(self._closing), return_exceptions=True)
        finally:
            global _LOG_FILTER_USERS
            _LOG_FILTER_USERS -= 1
            if _LOG_FILTER_USERS == 0:
                _WIRE_LOGGER.removeFilter(_WIRE_LOG_FILTER)
            self._close_complete.set()
