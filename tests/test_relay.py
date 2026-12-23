"""Standard WebRTC signalling, validation and cleanup without a camera."""

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from go2rtc_client.ws.messages import (
    WebRTCAnswer as RelayAnswer,
    WebRTCCandidate as RelayCandidate,
    WebRTCOffer,
    WsError,
)
from webrtc_models import RTCIceCandidateInit, RTCIceServer

from homeassistant.components.camera import WebRTCAnswer, WebRTCCandidate, WebRTCError
from homeassistant.exceptions import HomeAssistantError

from custom_components.qubo_hcp01 import relay


@pytest.mark.parametrize("value,expected", [
    ("http://127.0.0.1:1984/", "http://127.0.0.1:1984"),
    (" https://relay.example:443 ", "https://relay.example:443"),
    ("http://[::1]:1984", "http://[::1]:1984"),
])
def test_root_http_urls_are_normalized(value, expected):
    assert relay.validate_relay_url(value) == expected


@pytest.mark.parametrize("value", [
    "", None, "ws://relay", "file:///private/file", "http://",
    "http://user:password@relay", "http://user%40name@relay",
    "https://relay/path", "https://relay?token=secret", "https://relay#secret",
    "https://relay?", "https://relay#", "http://relay:0", "http://relay:65536",
    "http://re\nlay", "http://relay:invalid", "http://[invalid]",
])
def test_urls_cannot_hide_credentials_paths_queries_or_fragments(value):
    with pytest.raises(ValueError) as err:
        relay.validate_relay_url(value)
    assert "password" not in str(err.value)
    assert "secret" not in str(err.value)


@pytest.mark.parametrize("value", ["camera_1", "Qubo.front-door", "a" * 128])
def test_bounded_named_streams(value):
    assert relay.validate_relay_stream_name(value) == value


@pytest.mark.parametrize("value", [None, "", "a" * 129, "exec:command", "rtsp://camera", "../camera", " camera", "camera#backchannel=1"])
def test_stream_names_are_not_executable_sources_or_urls(value):
    with pytest.raises(ValueError):
        relay.validate_relay_stream_name(value)


async def test_validation_checks_version_and_registered_name_without_mutating_config(monkeypatch):
    client = SimpleNamespace(
        validate_server_version=AsyncMock(), streams=SimpleNamespace(list=AsyncMock(return_value={"cam": object()}))
    )
    constructed = []
    monkeypatch.setattr(relay, "Go2RtcRestClient", lambda session, url: constructed.append((session, url)) or client)
    session = object()
    await relay.async_validate_relay(session, "http://relay:1984/", "cam")
    assert constructed == [(session, "http://relay:1984")]
    client.validate_server_version.assert_awaited_once()
    client.streams.list.assert_awaited_once()
    with pytest.raises(HomeAssistantError, match="does not exist"):
        await relay.async_validate_relay(session, "http://relay:1984", "missing")


async def test_validation_errors_do_not_expose_transport_details(monkeypatch):
    client = SimpleNamespace(validate_server_version=AsyncMock(side_effect=RuntimeError("private token and SDP")))
    monkeypatch.setattr(relay, "Go2RtcRestClient", lambda *args: client)
    with pytest.raises(HomeAssistantError) as err:
        await relay.async_validate_relay(object(), "https://relay", "cam")
    assert str(err.value) == "The go2rtc relay could not be reached or is unsupported"
    assert err.value.__suppress_context__ is True


class FakeWsClient:
    def __init__(self, http_session, url, *, source):
        self.http_session = http_session
        self.url = url
        self.source = source
        self.sent = []
        self.callbacks = []
        self.connect_started = asyncio.Event()
        self.connect_gate = None
        self.connect_error = None
        self.close_error = None
        self.close_count = 0

    async def connect(self):
        self.connect_started.set()
        if self.connect_gate is not None:
            await self.connect_gate.wait()
        if self.connect_error:
            raise self.connect_error

    async def send(self, message):
        self.sent.append(message)

    def subscribe(self, callback):
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)

    def emit(self, message):
        for callback in list(self.callbacks):
            callback(message)

    async def close(self):
        self.close_count += 1
        if self.close_error:
            raise self.close_error


@pytest.fixture
async def controller(monkeypatch):
    clients = []

    def factory(*args, **kwargs):
        client = FakeWsClient(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(relay, "Go2RtcWsClient", factory)
    http = SimpleNamespace(close=AsyncMock())
    hass = SimpleNamespace(async_create_task=asyncio.create_task)
    value = relay.QuboRelayController(hass, http, "https://relay:1984", "cam")
    yield value, clients, http
    await value.async_close()
    http.close.assert_not_awaited()


async def test_offer_answer_and_candidates_use_standard_library_messages(controller):
    value, clients, http = controller
    received = []
    servers = [RTCIceServer(urls="stun:example.invalid")]
    await value.async_handle_offer("synthetic-offer", "one", received.append, servers)
    client = clients[0]
    assert (client.http_session, client.url, client.source) == (http, "https://relay:1984", "cam")
    offer = client.sent[0]
    assert isinstance(offer, WebRTCOffer)
    assert json.loads(offer.to_json())["value"]["sdp"] == "synthetic-offer"
    assert servers[0].urls == "stun:example.invalid"  # Serializer mutates only a copy.
    client.emit(RelayAnswer("synthetic-answer"))
    client.emit(RelayCandidate("synthetic-peer-candidate"))
    assert isinstance(received[0], WebRTCAnswer) and received[0].answer == "synthetic-answer"
    assert isinstance(received[1], WebRTCCandidate)
    assert received[1].candidate.candidate == "synthetic-peer-candidate"
    await value.async_on_candidate("one", RTCIceCandidateInit("synthetic-browser-candidate"))
    assert client.sent[1] == RelayCandidate("synthetic-browser-candidate")


async def test_candidates_wait_for_offer_and_never_create_unknown_sessions(controller):
    value, clients, _ = controller
    original = relay.Go2RtcWsClient
    gate = asyncio.Event()

    def gated(*args, **kwargs):
        client = original(*args, **kwargs)
        client.connect_gate = gate
        return client

    relay.Go2RtcWsClient = gated
    opening = asyncio.create_task(value.async_handle_offer("offer", "one", lambda message: None))
    await asyncio.sleep(0)
    candidate = asyncio.create_task(value.async_on_candidate("one", RTCIceCandidateInit("candidate")))
    await asyncio.sleep(0)
    assert clients[0].sent == []
    gate.set()
    await asyncio.gather(opening, candidate)
    assert [type(message) for message in clients[0].sent] == [WebRTCOffer, RelayCandidate]
    await value.async_on_candidate("unknown", RTCIceCandidateInit("late candidate"))
    assert len(clients) == 1


async def test_close_during_connect_cancels_pending_offer_and_cannot_reopen(controller):
    value, clients, _ = controller
    original = relay.Go2RtcWsClient
    gate = asyncio.Event()

    def gated(*args, **kwargs):
        client = original(*args, **kwargs)
        client.connect_gate = gate
        return client

    relay.Go2RtcWsClient = gated
    received = []
    opening = asyncio.create_task(value.async_handle_offer("offer", "one", received.append))
    await asyncio.sleep(0)
    stale_callback = clients[0].callbacks[0]
    value.close_session("one")
    with pytest.raises(asyncio.CancelledError):
        await opening
    await value.async_close()
    stale_callback(RelayAnswer("late answer"))
    await value.async_on_candidate("one", RTCIceCandidateInit("late candidate"))
    assert received == []
    assert clients[0].sent == []
    assert clients[0].close_count == 1
    assert len(clients) == 1


async def test_each_session_is_isolated_and_unload_is_idempotent(controller):
    value, clients, _ = controller
    one, two = [], []
    await value.async_handle_offer("offer 1", "one", one.append)
    await value.async_handle_offer("offer 2", "two", two.append)
    clients[1].emit(RelayAnswer("answer 2"))
    assert one == []
    assert two[0].answer == "answer 2"
    value.close_session("one")
    value.close_session("one")
    clients[0].close_error = asyncio.CancelledError()  # Pinned client cancels its receiver.
    await asyncio.gather(value.async_close(), value.async_close())
    assert [client.close_count for client in clients] == [1, 1]
    assert all(not client.callbacks for client in clients)
    await value.async_handle_offer("late offer", "late", one.append)
    assert isinstance(one[-1], WebRTCError)
    assert len(clients) == 2


async def test_remote_errors_are_fixed_and_close_the_session(controller):
    value, clients, _ = controller
    received = []
    await value.async_handle_offer("private-offer", "one", received.append)
    clients[0].emit(WsError("private token and SDP and ICE"))
    await value.async_close()
    assert len(received) == 1
    assert received[0] == WebRTCError("qubo_relay_stream_failed", "The relay could not start this camera stream")
    assert clients[0].close_count == 1


async def test_connection_errors_do_not_forward_exception_text(controller):
    value, clients, _ = controller
    original = relay.Go2RtcWsClient

    def broken(*args, **kwargs):
        client = original(*args, **kwargs)
        client.connect_error = RuntimeError("private SDP and credentials")
        return client

    relay.Go2RtcWsClient = broken
    received = []
    await value.async_handle_offer("private offer", "one", received.append)
    await value.async_close()
    assert received == [WebRTCError("qubo_relay_connection_failed", "The camera relay could not be opened")]
    assert clients[0].close_count == 1


async def test_unanswered_offer_times_out_and_closes(controller, monkeypatch):
    value, clients, _ = controller
    monkeypatch.setattr(relay, "_ANSWER_TIMEOUT", 0)
    received = []
    ended = asyncio.Event()

    def callback(message):
        received.append(message)
        ended.set()

    await value.async_handle_offer("offer", "one", callback)
    async with asyncio.timeout(1):
        await ended.wait()
    await value.async_close()
    assert received == [WebRTCError("qubo_relay_timeout", "The camera relay did not answer in time")]
    assert clients[0].close_count == 1


async def test_answer_cancels_timeout(controller, monkeypatch):
    value, clients, _ = controller
    monkeypatch.setattr(relay, "_ANSWER_TIMEOUT", 0)
    received = []
    await value.async_handle_offer("offer", "one", received.append)
    clients[0].emit(RelayAnswer("answer"))
    await asyncio.sleep(0)
    assert received == [WebRTCAnswer("answer")]


async def test_duplicate_and_excess_sessions_cannot_replace_existing_viewer(controller, monkeypatch):
    value, clients, _ = controller
    monkeypatch.setattr(relay, "_MAX_SESSIONS", 1)
    first, duplicate, excess = [], [], []
    await value.async_handle_offer("offer", "one", first.append)
    await value.async_handle_offer("replacement", "one", duplicate.append)
    await value.async_handle_offer("excess", "two", excess.append)
    assert len(clients) == 1
    assert first == []
    assert isinstance(duplicate[0], WebRTCError) and isinstance(excess[0], WebRTCError)


async def test_dependency_wire_errors_cannot_log_sdp_ice_or_credentials(controller, caplog):
    logger = logging.getLogger("go2rtc_client.ws.client")
    try:
        raise RuntimeError("credential-secret")
    except RuntimeError:
        with caplog.at_level(logging.ERROR, logger=logger.name):
            logger.error("Invalid message received: %s", "sdp-secret ice-secret", exc_info=True)
    assert "go2rtc WebRTC communication error" in caplog.text
    assert all(secret not in caplog.text for secret in ("sdp-secret", "ice-secret", "credential-secret"))


async def test_callback_failure_is_contained_and_unsubscribed(controller):
    value, clients, _ = controller

    def broken(message):
        raise RuntimeError("private callback data")

    await value.async_handle_offer("offer", "one", broken)
    clients[0].emit(RelayAnswer("answer"))
    await value.async_close()
    assert clients[0].close_count == 1
    assert clients[0].callbacks == []
