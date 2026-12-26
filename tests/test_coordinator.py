"""Availability isolation, authentication errors, and stream cleanup."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from qubopy.exceptions import QuboAuthError, QuboConnectionError
from qubopy.models import DeviceShadow, LiveStreamUrl
from qubopy.devices.base import QuboDevice
from qubopy.models import DeviceModelInfo
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.qubo_hcp01.coordinator import QuboCoordinator, stream_error_summary
from custom_components.qubo_hcp01.state import Attribute, CameraState, DetectionTracker


def stops(co):
    """Return (session, quality, app ID) per stream, each closed through v1 and v2."""
    rows = [
        (call.args[1].split("/")[3], tuple(call.kwargs["params"][key] for key in ("appSessionId", "type", "userAppID")))
        for call in co.client.request.await_args_list if call.args[0] == "DELETE"
    ]
    v1, v2 = ([row for version, row in rows if version == wanted] for wanted in ("v1", "v2"))
    assert v1 == v2
    return v1


async def test_real_ha_coordinator_constructor_and_shutdown(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    entry = ConfigEntry(
        version=1, minor_version=1, domain="qubo_hcp01", title="Test", source="user",
        data={"device_ids": ["cam"]}, options={}, unique_id="account", discovery_keys={},
        subentries_data=(),
    )
    client = SimpleNamespace(close=AsyncMock())
    coordinator = QuboCoordinator(hass, entry, client)
    assert coordinator.update_interval.total_seconds() == 60
    await coordinator.async_shutdown()
    assert coordinator._shutdown_requested is True
    client.close.assert_awaited_once()
    await hass.async_stop()


@pytest.fixture
def co(monkeypatch):
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_persist_tokens", Mock())
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_write_attribute", AsyncMock())
    result = object.__new__(QuboCoordinator)
    result.hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=Mock(
        side_effect=lambda entry, **kwargs: setattr(entry, "data", kwargs["data"])
    )))
    result.entry = SimpleNamespace(data={}, options={}, async_start_reauth=Mock())
    result.client = SimpleNamespace(
        auth=SimpleNamespace(device_id="login"), close=AsyncMock(), get_all_devices=AsyncMock(return_value=[]),
        sp_id="SP", request=AsyncMock(return_value={}),
    )
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator._STREAM_RETRY_DELAY", 0)
    result.devices = {"cam": SimpleNamespace(refresh=AsyncMock(
        return_value=DeviceShadow(reported={"cameraFunction": {"state": "enable"}})
    ), start_stream=AsyncMock(return_value=LiveStreamUrl("rtsps://example.invalid/stream", app_session_id="session")),
        stop_stream=AsyncMock(), unit_id="unit", entity_id="entity", device_id="cam", info=SimpleNamespace(extra_data={"handleName": "handle"}),
        send_service_command=AsyncMock(), write_attribute=AsyncMock())}
    result.data = {"cam": CameraState({("cameraFunction", "state"): Attribute("enable")})}
    result._listeners = {}
    result._locks = {"cam": asyncio.Lock()}
    result._stream_sessions = {}
    result._stream_session_bindings = {}
    result.stream_diagnostics = {}
    result.stream_user_app_ids = {}
    result.stream_identity_diagnostics = {}
    result._stream_candidates = {}
    result._stream_unreleased = {}
    result._stream_cleanup_after = {}
    result._stream_tasks = set()
    result._app_feeds, result._app_locks = {}, {}
    result._detection_trackers = {"cam": DetectionTracker()}
    result.events_available = {}
    result.event_history_status = {}
    result.event_history_http_status = {}
    result.event_history_records = {}
    result.event_history_events_emitted = {}
    result._closed = False
    result.async_request_refresh = AsyncMock()
    return result


async def test_poll_failure_isolated_to_one_device(co):
    co.devices["other"] = SimpleNamespace(refresh=AsyncMock(side_effect=QuboConnectionError("offline")))
    co.data["other"] = CameraState({("wifiSettings", "signalStrength"): Attribute(-70)})
    result = await co._async_update_data()
    assert result["cam"].available is True
    assert result["other"].available is False
    assert result["other"].get("wifiSettings", "signalStrength") == -70


async def test_live_person_does_not_turn_a_failed_shadow_read_into_success(co):
    from custom_components.qubo_hcp01.state import Detection
    from datetime import datetime, timezone

    co.data["cam"] = CameraState(available=False)
    co.last_update_success = False
    co.async_update_listeners = Mock()
    event = Detection("person", datetime.now(timezone.utc), ("cam", "now", "person_detected"))
    co._async_detection_update("cam", (event,))
    assert co.data["cam"].detections == (event,)
    assert not co.data["cam"].available and not co.last_update_success
    co.async_update_listeners.assert_called_once()
    co._closed = True
    co._async_detection_update("cam", ())
    assert co.data["cam"].detections == (event,)


async def test_history_detection_is_not_lost_when_shadow_failure_rejects_poll(co, monkeypatch):
    from datetime import datetime, timedelta, timezone

    co.devices["cam"].refresh.side_effect = TimeoutError()
    co.async_contexts = lambda: [("cam", "detection")]
    co.async_update_listeners = Mock()
    tracker = co._detection_trackers["cam"]
    tracker._watermark = datetime.now(timezone.utc) - timedelta(minutes=1)
    history = AsyncMock(return_value=[{
        "deviceUUID": "cam", "serviceName": "recordingControl",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "eventJSON": {"stateChanged": {"record": "start", "cause": "PERSON_DETECTED"}},
    }])
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_fetch_event_history", history)
    with pytest.raises(UpdateFailed):
        await co._async_update_data()
    assert co.data["cam"].detections[0].kind == "person"
    co.async_update_listeners.assert_called_once()
    history.assert_awaited_once_with(co.client, co.devices["cam"])
    assert co.event_history_events_emitted["cam"] == 1


async def test_history_failure_diagnostics_export_only_error_class(co, monkeypatch):
    co.async_contexts = lambda: [("cam", "detection")]
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_fetch_event_history", AsyncMock(side_effect=QuboConnectionError("HTTP 403 private-response-token")))
    result = await co._async_update_data()
    assert result["cam"].available
    assert co.events_available["cam"] is False
    assert co.event_history_status["cam"] == "QuboConnectionError"
    assert co.event_history_http_status["cam"] == 403
    assert co.event_history_records["cam"] is None


async def test_native_history_recovers_a_person_when_mqtt_has_only_stream_events(co, monkeypatch):
    from datetime import datetime, timedelta, timezone

    co.async_contexts = lambda: [("cam", "detection")]
    co.async_update_listeners = Mock()
    co._detection_trackers["cam"]._watermark = datetime.now(timezone.utc) - timedelta(seconds=1)
    row = {"deviceUUID": "cam", "timestamp": datetime.now(timezone.utc).isoformat(), "services": {
        "recordingControl": {"instanceId": "0", "events": {"stateChanged": {"cause": "PERSON_DETECTED", "record": "start"}}},
    }}
    history = AsyncMock(return_value=[row])
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_fetch_event_history", history)
    media = co.media = SimpleNamespace(on_detections=Mock())
    result = await co._async_update_data()
    assert result["cam"].detections[0].kind == "person"
    assert co.event_history_status["cam"] == "ok"
    assert co.event_history_records["cam"] == 1
    assert co.event_history_events_emitted["cam"] == 1
    co.async_update_listeners.assert_called_once()
    media.on_detections.assert_called_once()
    # A subsequent overlapping history response cannot repeat notifications or clips.
    await co._async_update_data()
    media.on_detections.assert_called_once()
    assert co.event_history_events_emitted["cam"] == 1


async def test_ptz_coordinator_uses_cloud_wrapper_without_a_camera_handle(co):
    from qubopy.devices.camera import QuboCamera

    co.client.send_command = AsyncMock()
    co.devices["cam"] = QuboCamera(DeviceModelInfo(
        uuid="cam", model="HCP01", unit_uuid="unit", entity_uuid="entity", extra_data={},
    ), co.client)
    await co.async_command("cam", "moveRight")
    command = co.client.send_command.await_args.kwargs
    assert command["device_uuid"] == "cam"
    assert command["command"]["topic"] == "/control/unit/cam/panTiltControl"
    assert "moveRight" in command["command"]["payload"]["devices"]["services"]["panTiltControl"]["commands"]
    assert co.client.send_command.await_count == 1
    co.async_request_refresh.assert_awaited_once()


async def test_discovery_uses_same_model_normalization_as_the_flow(co):
    dev = QuboDevice(DeviceModelInfo(uuid="cam", model=" HCP01 "), co.client)
    co.client.get_all_devices = AsyncMock(return_value=[dev])
    co.entry.data = {"device_ids": ["cam"]}
    await co.async_discover()
    assert "cam" in co.devices
    assert co.devices["cam"].model == " HCP01 "


async def test_all_failed_polls_raise_update_failed(co):
    co.devices["cam"].refresh.side_effect = TimeoutError()
    with pytest.raises(UpdateFailed):
        await co._async_update_data()


async def test_expired_auth_requests_reauthentication(co):
    co.devices["cam"].refresh.side_effect = QuboAuthError("expired")
    with pytest.raises(ConfigEntryAuthFailed):
        await co._async_update_data()


async def test_stream_source_preserves_url_and_tracks_session(co):
    source = await co.async_stream_source("cam")
    assert source == "rtsps://example.invalid/stream"
    assert source.app_session_id == "session"
    assert co._stream_sessions == {"cam": {"session"}}
    co.devices["cam"].start_stream.assert_awaited_once_with(quality="high")


async def test_bridge_releases_only_its_exact_owned_cloud_session(co):
    source = await co.async_stream_source("cam")
    await co.async_release_stream("cam", source)
    assert [call.args for call in co.client.request.await_args_list] == [
        ("DELETE", f"/stream-manager/api/{version}/sp/SP/stream/unit/unit/device/cam") for version in ("v1", "v2")
    ]
    assert stops(co) == [("session", "high", "login_cam")]
    assert co._stream_sessions["cam"] == set()


async def test_unknown_lease_does_not_stop_another_stream(co):
    await co.async_release_stream("cam", "rtsps://example.invalid/no-metadata")
    co.client.request.assert_not_awaited()


async def test_stream_uses_discovered_paired_app_identity(co):
    co.stream_user_app_ids = {"cam": "paired-app_cam"}
    await co.async_stream_source("cam")
    co.devices["cam"].start_stream.assert_awaited_once_with(quality="high", user_app_id="paired-app_cam")


async def test_bad_stream_response_is_rejected(co):
    co.devices["cam"].start_stream.return_value = "file:///private/file"
    with pytest.raises(HomeAssistantError, match="usable stream"):
        await co.async_stream_source("cam")


@pytest.mark.parametrize("value", ["", "file:///private/secret", "rtsps://[invalid"])
async def test_invalid_stream_response_releases_its_new_owned_session(co, value):
    co.devices["cam"].start_stream.return_value = LiveStreamUrl(value, app_session_id="new-invalid-session")
    co._stream_sessions = {"cam": {"other-session"}}
    with pytest.raises(HomeAssistantError, match="usable stream"):
        await co.async_stream_source("cam")
    assert stops(co) == [("new-invalid-session", "high", "login_cam")]
    assert co._stream_sessions["cam"] == {"other-session"}
    assert co.stream_diagnostics["cam"]["last_error"]["error"] == "invalid_source"
    assert "secret" not in repr(co.stream_diagnostics)


async def test_stream_error_keeps_only_safe_status_and_vendor_code(co):
    from qubopy.exceptions import QuboCommandError
    co.entry.options["video_route"] = "cloud"
    co.devices["cam"].start_stream.side_effect = QuboCommandError("HTTP 429 ERR_STM_123 signed-token https://secret.invalid/path")
    with pytest.raises(HomeAssistantError) as error:
        await co.async_stream_source("cam")
    assert error.value.__suppress_context__
    assert co.stream_diagnostics["cam"] == {
        "status": "failed", "start_attempts": 1, "route": "cloud",
        "last_error": {"error": "QuboCommandError", "http_status": 429, "vendor_code": "ERR_STM_123", "summary": None},
    }
    assert "secret" not in repr(co.stream_diagnostics)


async def test_downloaded_stream_diagnostics_match_version_and_exclude_source(co):
    co.entry.options["video_route"] = "cloud"
    import json
    from pathlib import Path
    from custom_components.qubo_hcp01.diagnostics import async_get_config_entry_diagnostics
    co.devices["cam"].model = "HCP01"
    co.devices["cam"].device_id = "cam"
    co.devices["cam"].entity_id = "entity"
    co.last_update_success = True
    await co.async_stream_source("cam")
    data = await async_get_config_entry_diagnostics(None, SimpleNamespace(runtime_data=co, options={}))
    manifest = json.loads((Path(__file__).parents[1] / "custom_components/qubo_hcp01/manifest.json").read_text())
    assert data["integration_version"] == manifest["version"]
    assert data["cameras"][0]["stream"] == {
        "status": "ready", "start_attempts": 1, "last_error": None, "route": "cloud", "app_connection": {},
        "owned_session_count": 1, "unreleased_session_count": 0, "identity": {"candidate_count": 0, "source": "not_discovered"}, "bridge": {"status": "not_started"},
    }
    assert all(value not in repr(data) for value in ("example.invalid", "rtsps://", "camera-handle"))


def app(name, unit="unit"):
    return SimpleNamespace(info=SimpleNamespace(name=name, unit_uuid=unit))


async def test_multiple_registered_apps_are_selected_and_success_is_remembered(co):
    co.entry.data = {"keep_setting": True}
    co._select_stream_identity("cam", [app("MobileApp_two"), app("MobileApp_one")])
    assert co.stream_user_app_ids == {"cam": "one_cam"}
    assert co.stream_identity_diagnostics["cam"] == {"candidate_count": 2, "source": "discovered"}
    await co.async_stream_source("cam")
    assert co.entry.data == {"keep_setting": True, "stream_user_app_ids": {"cam": "one_cam"}}
    co._select_stream_identity("cam", [app("MobileApp_zero"), app("MobileApp_one")])
    assert co.stream_user_app_ids["cam"] == "one_cam"
    assert co.stream_identity_diagnostics["cam"]["source"] == "remembered"


LIMIT = "Qubo API error (HTTP 400: ERR_STM_003 - Device stream limit reached) on POST https://secret.invalid/path"


def limited(*results):
    from qubopy.exceptions import QuboCommandError
    return [QuboCommandError(LIMIT) if item is LIMIT else item for item in results]


async def test_stream_limit_clears_only_our_sessions_then_retries_once(co):
    co._select_stream_identity("cam", [app("MobileApp_one"), app("MobileApp_two"), app("MobileApp_other", "other-unit")])
    source = LiveStreamUrl("rtsps://example.invalid/stream", app_session_id="session")
    co.devices["cam"].start_stream.side_effect = limited(LIMIT, source)
    assert await co.async_stream_source("cam") is source
    # Every ID ends in the camera ID; the phone app's bare ID is never sent.
    assert stops(co) == [
        ("", quality, identity) for identity in ("one_cam", "two_cam", "login_cam") for quality in ("low", "high")
    ]
    assert [call.kwargs["user_app_id"] for call in co.devices["cam"].start_stream.await_args_list] == ["one_cam", "one_cam"]
    info = co.stream_diagnostics["cam"]
    assert info["status"] == "ready" and info["last_error"] is None
    assert info["stale_cleanup"] == {"accepted": 12, "nothing_open": 0, "failed": 0, "recovered": True}


async def test_cleanup_names_the_last_working_app_after_it_was_removed_from_qubo(co):
    co.entry.data = {"stream_user_app_ids": {"cam": "removed_cam"}}
    co._select_stream_identity("cam", [app("MobileApp_new")])
    co.devices["cam"].start_stream.side_effect = limited(LIMIT, LIMIT)
    with pytest.raises(HomeAssistantError):
        await co.async_stream_source("cam")
    assert {row[2] for row in stops(co)} == {"new_cam", "removed_cam", "login_cam"}


async def test_limit_reports_who_qubo_counts_without_exporting_values(co):
    from qubopy.exceptions import QuboAuthError as Refused
    replies = [{"count": 2, "phone": "919876543210", "users": [
        {"userAppID": "removed_cam", "appSessionId": "secret-one", "ts": 1798250000000},
        {"userAppID": "secret-phone", "appSessionId": "secret-two", "ts": 1798250000000},
    ], "11111111-2222-3333-4444-555555555555": "x"}, Refused("HTTP 403")]

    async def request(method, _path, **_kwargs):
        if method != "GET":
            return {}
        if isinstance(reply := replies.pop(0), Exception):
            raise reply
        return reply

    co.client.request = AsyncMock(side_effect=request)
    co.devices["cam"].start_stream.side_effect = limited(LIMIT, LIMIT)
    with pytest.raises(HomeAssistantError, match="limit"):
        await co.async_stream_source("cam")
    viewers = co.stream_diagnostics["cam"]["viewers"]
    assert viewers["before_cleanup"] == {"type": "dict", "integration_ids": 1, "fields": {
        "count": 2, "phone": "number", "users": "list of 2", "users[].userAppID": "text",
        "users[].appSessionId": "text", "users[].ts": "number", "[redacted]": "text",
    }}
    # A refused diagnostic read must not send the user to sign in again.
    assert viewers["after_cleanup"] == {"error": "QuboAuthError", "http_status": 403, "vendor_code": None}
    co.entry.async_start_reauth.assert_not_called()


@pytest.mark.parametrize("working", ["v1", "v2"])
async def test_either_accepted_stop_request_counts_as_released(co, working):
    from qubopy.exceptions import QuboCommandError
    source = await co.async_stream_source("cam")

    async def request(_method, path, **_kwargs):
        if f"/{working}/" not in path:
            raise QuboCommandError("HTTP 500")

    co.client.request = AsyncMock(side_effect=request)
    await co.async_release_stream("cam", source)
    assert co._stream_sessions == {"cam": set()} and not co._stream_unreleased.get("cam")


async def test_persistent_limit_is_named_and_does_not_block_or_rotate_later_attempts(co, monkeypatch, caplog):
    from qubopy.exceptions import QuboCommandError
    clock = [100.0]
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.monotonic", lambda: clock[0])
    co._select_stream_identity("cam", [app("MobileApp_one"), app("MobileApp_two")])
    start = co.devices["cam"].start_stream
    start.side_effect = QuboCommandError(LIMIT)
    for _ in range(3):
        with pytest.raises(HomeAssistantError, match="limit"):
            await co.async_stream_source("cam")
    # One cleanup and retry, then plain attempts until the cooldown ends.
    assert start.await_count == 4 and len(stops(co)) == 6
    assert {call.kwargs["user_app_id"] for call in start.await_args_list} == {"one_cam"}
    info = co.stream_diagnostics["cam"]
    assert info["status"] == "stream_limit_reached"
    assert info["last_error"]["summary"] == "device stream limit reached"
    assert info["stale_cleanup"]["recovered"] is False
    assert caplog.text.count("stream limit is reached") == 1
    assert "secret" not in caplog.text and co.entry.data == {}
    clock[0] += 121
    with pytest.raises(HomeAssistantError):
        await co.async_stream_source("cam")
    assert len(stops(co)) == 12


@pytest.mark.parametrize("message", ["HTTP 404: ERR_STM_005 - Session closed", "HTTP 500"])
async def test_no_retry_when_cleanup_closed_nothing(co, message):
    from qubopy.exceptions import QuboCommandError
    co.devices["cam"].start_stream.side_effect = limited(LIMIT)
    co.client.request.side_effect = QuboCommandError(message)
    with pytest.raises(HomeAssistantError, match="limit"):
        await co.async_stream_source("cam")
    assert co.devices["cam"].start_stream.await_count == 1
    key = "nothing_open" if "005" in message else "failed"
    assert co.stream_diagnostics["cam"]["stale_cleanup"][key] == 4


@pytest.mark.parametrize("cancel_first", [False, True])
async def test_viewer_leaving_during_start_does_not_orphan_the_session(co, cancel_first):
    begin, finish = asyncio.Event(), asyncio.Event()

    async def start(**_kwargs):
        begin.set()
        await finish.wait()
        return LiveStreamUrl("rtsps://example.invalid/stream", app_session_id="late")

    co.devices["cam"].start_stream = start
    viewer = asyncio.create_task(co.async_stream_source("cam"))
    await begin.wait()
    if not cancel_first:
        finish.set()
    viewer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await viewer
    finish.set()
    while co._stream_tasks:
        await asyncio.wait(set(co._stream_tasks))
    assert stops(co) == [("late", "high", "login_cam")]
    assert co._stream_sessions["cam"] == set()


async def test_failed_release_is_retried_before_the_next_start(co):
    source = await co.async_stream_source("cam")
    co.client.request.side_effect = QuboConnectionError("offline")
    await co.async_release_stream("cam", source)
    assert co._stream_unreleased == {"cam": {"session"}} and co._stream_sessions == {"cam": {"session"}}
    co.client.request.side_effect = None
    co.devices["cam"].start_stream.return_value = LiveStreamUrl("rtsps://example.invalid/new", app_session_id="new")
    await co.async_stream_source("cam")
    assert [row[0] for row in stops(co)] == ["session", "session"]
    assert co._stream_unreleased == {"cam": set()} and co._stream_sessions == {"cam": {"new"}}


async def test_session_already_closed_by_qubo_counts_as_released(co):
    from qubopy.exceptions import QuboCommandError
    source = await co.async_stream_source("cam")
    co.client.request.side_effect = QuboCommandError("HTTP 400: ERR_STM_005 - Session closed")
    await co.async_release_stream("cam", source)
    assert co._stream_sessions == {"cam": set()} and not co._stream_unreleased.get("cam")


async def test_release_continues_after_the_bridge_stops_waiting(co):
    source = await co.async_stream_source("cam")
    async with co._locks["cam"]:  # For example, a slow pan command.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(co.async_release_stream("cam", source), 0.01)
        assert stops(co) == []
    await asyncio.wait(set(co._stream_tasks))
    assert stops(co) == [("session", "high", "login_cam")]


async def test_shutdown_stops_viewers_and_releases_an_in_flight_start(co, monkeypatch):
    co.entry.options["video_route"] = "cloud"
    monkeypatch.setattr("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.async_shutdown", AsyncMock())
    finish = asyncio.Event()

    async def start(**_kwargs):
        await finish.wait()
        return LiveStreamUrl("rtsps://example.invalid/stream", app_session_id="late")

    co.devices["cam"].start_stream = start
    viewer = asyncio.create_task(co.async_stream_source("cam"))
    await asyncio.sleep(0)

    async def stop_media():
        viewer.cancel()
        finish.set()

    co.media = SimpleNamespace(async_close=AsyncMock(), cameras={"cam": SimpleNamespace(async_stop_media=stop_media)})
    await co.async_shutdown()
    assert stops(co) == [("late", "high", "login_cam")]
    co.client.close.assert_awaited_once()
    assert await co.async_stream_source("cam") is None


async def test_home_assistant_stop_shuts_the_coordinator_down(monkeypatch):
    """HA stops without unloading entries, so setup must listen for it."""
    import custom_components.qubo_hcp01 as integration
    co = SimpleNamespace(
        async_discover=AsyncMock(), async_config_entry_first_refresh=AsyncMock(), async_shutdown=AsyncMock(),
        async_start_detections=AsyncMock(), devices={}, media=SimpleNamespace(start_setup=Mock()),
    )
    monkeypatch.setattr(integration, "async_make_client", AsyncMock())
    monkeypatch.setattr(integration, "QuboCoordinator", Mock(return_value=co))
    monkeypatch.setattr(integration, "async_enable_supported_controls", Mock())
    listen = Mock(return_value="unsubscribe")
    hass = SimpleNamespace(bus=SimpleNamespace(async_listen_once=listen), config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()))
    entry = SimpleNamespace(data={}, async_on_unload=Mock(), async_start_reauth=Mock())
    assert await integration.async_setup_entry(hass, entry)
    event, stop = listen.call_args.args
    assert event == "homeassistant_stop"
    entry.async_on_unload.assert_called_once_with("unsubscribe")
    await stop(None)
    co.async_shutdown.assert_awaited_once()


@pytest.mark.parametrize("kind,message", [
    ("command", "HTTP 429"),
    ("command", "HTTP 400: ERR_STM_004 - Invalid request"),
    ("auth", "HTTP 403"),
])
async def test_other_errors_do_not_clear_sessions_or_retry(co, kind, message):
    from qubopy.exceptions import QuboCommandError
    co._select_stream_identity("cam", [app("MobileApp_one"), app("MobileApp_two")])
    co.devices["cam"].start_stream.side_effect = QuboAuthError(message) if kind == "auth" else QuboCommandError(message)
    with pytest.raises(HomeAssistantError):
        await co.async_stream_source("cam")
    assert co.devices["cam"].start_stream.await_count == 1 and stops(co) == []
    assert co.entry.async_start_reauth.call_count == (1 if kind == "auth" else 0)


@pytest.mark.parametrize("message", [
    "User app 'secret-app-id' does not exist owner@example.invalid https://secret.invalid/path 919876543210",
    "Invalid device 11111111-2222-3333-4444-555555555555 ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef",
])
def test_stream_error_summary_keeps_only_technical_words(message):
    from qubopy.exceptions import QuboCommandError
    error = QuboCommandError(f"Qubo API error (HTTP 400: ERR_STM_003 - {message}) on POST https://secret.invalid/path")
    summary = stream_error_summary(error)
    assert summary is not None
    assert all(value not in summary for value in ("secret", "example", "919876", "111111", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
    assert len(summary) <= 240
    assert "user app" in summary or "invalid device" in summary


async def test_lease_cleanup_keeps_its_original_identity_after_discovery_changes(co):
    co.stream_user_app_ids = {"cam": "first_cam"}
    source = await co.async_stream_source("cam")
    co.stream_user_app_ids = {"cam": "second_cam"}
    await co.async_release_stream("cam", source)
    assert stops(co) == [("session", "high", "first_cam")]


async def test_write_uses_reported_confirmation_not_optimistic_state(co, monkeypatch):
    write = AsyncMock()
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_write_attribute", write)
    await co.async_write("cam", "cameraFunction", "state", "disable")
    write.assert_awaited_once_with(co.client, co.devices["cam"], "cameraFunction", "state", "disable")
    assert co.data["cam"].get("cameraFunction", "state") == "enable"
    co.async_request_refresh.assert_awaited_once()


async def test_auth_failure_during_write_starts_reauth_without_retry(co, monkeypatch):
    write = AsyncMock(side_effect=QuboAuthError("expired"))
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_write_attribute", write)
    with pytest.raises(HomeAssistantError, match="sign-in"):
        await co.async_write("cam", "cameraFunction", "state", "disable")
    co.entry.async_start_reauth.assert_called_once_with(co.hass)
    assert write.await_count == 1


async def test_privacy_closes_media_after_releasing_command_lock(co):
    async def close():
        assert not co._locks["cam"].locked()
    stop = AsyncMock(side_effect=close)
    co.media = SimpleNamespace(cameras={"cam": SimpleNamespace(async_stop_media=stop)})
    await co.async_write("cam", "cameraFunction", "state", "disable")
    stop.assert_awaited_once()


async def test_control_error_exports_http_code_without_private_response(co, monkeypatch):
    from qubopy.exceptions import QuboCommandError
    write = AsyncMock(side_effect=QuboCommandError("HTTP 403 private-response-token"))
    monkeypatch.setattr("custom_components.qubo_hcp01.coordinator.async_write_attribute", write)
    with pytest.raises(HomeAssistantError, match="HTTP 403") as error:
        await co.async_write("cam", "motionTracking", "enabled", "false")
    assert "private-response-token" not in str(error.value)
    assert co.last_control_error == {"operation": "attribute", "service": "motionTracking", "attribute": "enabled", "error": "QuboCommandError", "http_status": 403}
    write.side_effect = None
    await co.async_write("cam", "motionTracking", "enabled", "false")
    assert co.last_control_error is None


async def test_shutdown_cancels_coordinator_and_releases_leases_once(co, monkeypatch):
    base_shutdown = AsyncMock()
    monkeypatch.setattr("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.async_shutdown", base_shutdown)
    co._stream_sessions = {"cam": {"one", "two"}}
    await co.async_shutdown()
    await co.async_shutdown()
    assert base_shutdown.await_count == 2
    assert sorted(row[0] for row in stops(co)) == ["one", "two"]
    co.client.close.assert_awaited_once()


@pytest.mark.parametrize("method, message, calls, works", [
    ("GET", "HTTP 404: ERR_UNKNOWN_001 - Unable to process your request", 3, True),
    ("GET", "HTTP 404: ERR_DB_001 - not found", 3, True),
    ("GET", "HTTP 500: other failure", 1, False),
    # A command may have reached the camera, so it must not be repeated.
    ("PUT", "HTTP 404: ERR_UNKNOWN_001 - Unable to process your request", 1, False),
    ("POST", "HTTP 404: ERR_UNKNOWN_001 - Unable to process your request", 1, False),
])
async def test_only_reads_are_repeated_after_random_server_errors(monkeypatch, method, message, calls, works):
    from qubopy import QuboClient
    from qubopy.exceptions import QuboCommandError
    from custom_components.qubo_hcp01 import auth
    monkeypatch.setattr(auth, "_READ_RETRY_DELAY", 0)
    request = AsyncMock(side_effect=[QuboCommandError(message), QuboCommandError(message), {"ok": True}])
    monkeypatch.setattr(QuboClient, "request", request)
    client = object.__new__(auth.QuboReadRetryClient)
    if works:
        assert await client.request(method, "/path") == {"ok": True}
    else:
        with pytest.raises(QuboCommandError):
            await client.request(method, "/path")
    assert request.await_count == calls
