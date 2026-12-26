"""Offline account, config-flow and token-lifecycle checks.

These tests use Home Assistant's real ConfigFlow/ConfigEntry classes and
qubopy's real token/auth objects. Only the network and registry boundary are
replaced. All credentials below are deliberately fictitious.
"""

from collections.abc import Iterable
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import aiohttp
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
from homeassistant.helpers.typing import UNDEFINED
import pytest
from qubopy import QuboAuth, QuboClient
from qubopy.exceptions import QuboAuthError, QuboConnectionError
import voluptuous as vol

from custom_components.qubo_hcp01 import auth as auth_module
from custom_components.qubo_hcp01 import config_flow as flow_module
from custom_components.qubo_hcp01.auth import (
    async_make_client,
    async_persist_tokens,
    token_data,
)
from custom_components.qubo_hcp01.const import (
    CONF_ACCESS_TOKEN,
    CONF_DEVICE_IDS,
    CONF_EXPIRES_AT,
    CONF_LOGIN_DEVICE_ID,
    CONF_POLL_INTERVAL,
    CONF_QUALITY,
    CONF_REFRESH_TOKEN,
    CONF_USER_UUID,
    DOMAIN,
    LOGIN_DEVICE_NAME,
)

ACCOUNT_UUID = "test-account-one"
LOGIN_UUID = "5b6d38f4-65cc-4fb9-8a57-795103f66829"
EMAIL = "owner@example.invalid"
CREDENTIALS = {CONF_EMAIL: EMAIL, CONF_PASSWORD: "a-fictitious-test-password"}


class FakeConfigEntries:
    """An in-memory registry implementing the API used by real flow helpers."""

    def __init__(self, entries: Iterable[ConfigEntry] = ()) -> None:
        self.entries = {entry.entry_id: entry for entry in entries}
        self.updates: list[dict[str, Any]] = []
        self.reloads: list[str] = []
        self.flow = SimpleNamespace(async_progress_by_handler=lambda *a, **k: [])

    def async_entry_for_domain_unique_id(
        self, domain: str, unique_id: str
    ) -> ConfigEntry | None:
        return next(
            (
                entry
                for entry in self.entries.values()
                if entry.domain == domain and entry.unique_id == unique_id
            ),
            None,
        )

    def async_get_known_entry(self, entry_id: str) -> ConfigEntry:
        return self.entries[entry_id]

    def async_update_entry(self, entry: ConfigEntry, **changes: Any) -> bool:
        changed = {key: value for key, value in changes.items() if value is not UNDEFINED}
        self.updates.append({"entry_id": entry.entry_id, **changed})
        for key, value in changed.items():
            if key in {"data", "options"}:
                value = MappingProxyType(dict(value))
            object.__setattr__(entry, key, value)
        return True

    def async_schedule_reload(self, entry_id: str) -> None:
        self.reloads.append(entry_id)


def entry_data() -> dict[str, Any]:
    return {
        CONF_ACCESS_TOKEN: "test-access-token",
        CONF_REFRESH_TOKEN: "test-refresh-token",
        CONF_USER_UUID: ACCOUNT_UUID,
        CONF_EXPIRES_AT: 1900000000.0,
        CONF_LOGIN_DEVICE_ID: LOGIN_UUID,
        CONF_DEVICE_IDS: ["camera-hcp01"],
        CONF_EMAIL: EMAIL,
    }


def make_entry(
    *, data: dict[str, Any] | None = None, options: dict[str, Any] | None = None
) -> ConfigEntry:
    return ConfigEntry(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title="Test Qubo account",
        data=data if data is not None else entry_data(),
        source=SOURCE_USER,
        unique_id=ACCOUNT_UUID,
        options=options or {},
        discovery_keys=MappingProxyType({}),
        subentries_data=(),
    )


def make_hass(*entries: ConfigEntry) -> SimpleNamespace:
    return SimpleNamespace(config_entries=FakeConfigEntries(entries))


def make_flow(
    hass: SimpleNamespace, *, reauth_entry: ConfigEntry | None = None,
    reconfigure_entry: ConfigEntry | None = None,
) -> flow_module.QuboHcp01ConfigFlow:
    flow = flow_module.QuboHcp01ConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "test-config-flow"
    flow.context = {"source": SOURCE_USER}
    if reauth_entry is not None:
        flow.context = {"source": SOURCE_REAUTH, "entry_id": reauth_entry.entry_id}
    if reconfigure_entry is not None:
        flow.context = {"source": SOURCE_RECONFIGURE, "entry_id": reconfigure_entry.entry_id}
    return flow


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace cloud traffic while retaining the installed library's objects."""
    state = SimpleNamespace(
        account_uuid=ACCOUNT_UUID,
        access_token="test-access-token",
        refresh_token="test-refresh-token",
        failure=None,
        login_calls=[],
        discovery_calls=0,
        phone_request_calls=[],
        phone_verify_calls=[],
        phone_finalize_calls=[],
        phone_request_failure=None,
        phone_verify_failure=None,
        phone_finalize_failure=None,
        phone_challenge="test-phone-challenge",
        phone_refresh_token="test-phone-refresh-token",
        phone_profiles=[
            {"uuid": ACCOUNT_UUID, "token": "test-verified-phone-token", "phone": "9999999999"}
        ],
        session=SimpleNamespace(closed=False, close=AsyncMock()),
        devices=[
            SimpleNamespace(device_id="camera-hcp01", name="Living room", model="HCP01"),
            SimpleNamespace(device_id="camera-hcp01a", name="Study", model="HCP01A"),
            SimpleNamespace(device_id="camera-hcp10", name="Other model", model="HCP10"),
            SimpleNamespace(device_id="camera-future", name="Unverified", model="HCP010"),
            SimpleNamespace(device_id="plug-hsp02", name="Plug", model="HSP02"),
            SimpleNamespace(device_id="", name="Missing ID", model="HCP01"),
        ],
    )

    async def login(
        self: QuboAuth,
        email: str,
        password: str,
        device_attribute: str = "Qubopy",
    ) -> Any:
        state.login_calls.append(
            {
                "device_id": self.device_id,
                "email": email,
                "password": password,
                "device_attribute": device_attribute,
            }
        )
        if state.failure is not None:
            raise state.failure
        return self.set_tokens(
            access_token=state.access_token,
            refresh_token=state.refresh_token,
            user_uuid=state.account_uuid,
            expires_at=1900000000.0,
        )

    async def get_devices(self: QuboClient) -> list[Any]:
        state.discovery_calls += 1
        return state.devices

    async def request_otp(
        self: QuboAuth, phone: str, isd_code: str = "+91", device_attribute: str = "Qubopy"
    ) -> dict[str, Any]:
        state.phone_request_calls.append(
            {"device_id": self.device_id, "phone": phone, "isd_code": isd_code,
             "device_attribute": device_attribute}
        )
        if state.phone_request_failure is not None:
            raise state.phone_request_failure
        return {"uuid": state.phone_challenge}

    async def verify_otp(
        self: QuboAuth, phone: str, otp: str, isd_code: str = "+91",
        session_uuid: str | None = None, device_attribute: str = "Qubopy",
    ) -> list[dict[str, Any]]:
        state.phone_verify_calls.append(
            {"device_id": self.device_id, "phone": phone, "otp": otp,
             "isd_code": isd_code, "session_uuid": session_uuid,
             "device_attribute": device_attribute}
        )
        if state.phone_verify_failure is not None:
            raise state.phone_verify_failure
        return [dict(profile) for profile in state.phone_profiles]

    async def finalize_phone(
        self: QuboAuth, profile: dict[str, Any], device_attribute: str | None = None
    ) -> Any:
        state.phone_finalize_calls.append(
            {"device_id": self.device_id, "profile": dict(profile),
             "device_attribute": device_attribute}
        )
        if state.phone_finalize_failure is not None:
            raise state.phone_finalize_failure
        return self.set_tokens(
            access_token="test-finalized-phone-token",
            refresh_token=state.phone_refresh_token,
            user_uuid=profile["uuid"],
            expires_at=1900000000.0,
        )

    monkeypatch.setattr(QuboAuth, "login_with_email", login)
    monkeypatch.setattr(QuboAuth, "request_phone_otp", request_otp)
    monkeypatch.setattr(QuboAuth, "get_phone_otp_profiles", verify_otp)
    monkeypatch.setattr(QuboAuth, "finalize_phone_login", finalize_phone)
    monkeypatch.setattr(QuboClient, "get_all_devices", get_devices)
    monkeypatch.setattr(flow_module, "async_get_clientsession", lambda hass: state.session)
    monkeypatch.setattr(auth_module, "async_get_clientsession", lambda hass: state.session)
    return state


@pytest.mark.asyncio
async def test_login_selects_supported_cameras_without_storing_password(cloud) -> None:
    flow = make_flow(make_hass())
    result = await flow.async_step_email(CREDENTIALS)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "devices"
    defaults = result["data_schema"]({})
    assert set(defaults[CONF_DEVICE_IDS]) == {"camera-hcp01", "camera-hcp01a"}
    with pytest.raises(vol.Invalid):
        result["data_schema"]({CONF_DEVICE_IDS: ["camera-hcp10"]})

    result = await flow.async_step_devices({CONF_DEVICE_IDS: ["camera-hcp01"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert CONF_PASSWORD not in data
    assert CREDENTIALS[CONF_PASSWORD] not in repr(data)
    assert data[CONF_DEVICE_IDS] == ["camera-hcp01"]
    assert data[CONF_USER_UUID] == ACCOUNT_UUID
    assert data[CONF_LOGIN_DEVICE_ID] == cloud.login_calls[0]["device_id"]
    UUID(data[CONF_LOGIN_DEVICE_ID])
    assert cloud.login_calls[0]["device_attribute"] == LOGIN_DEVICE_NAME
    cloud.session.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_login_retry_keeps_one_generated_device_identity(cloud) -> None:
    flow = make_flow(make_hass())
    cloud.failure = QuboAuthError("Rejected test credentials")
    result = await flow.async_step_email(CREDENTIALS)
    assert result["errors"] == {"base": "invalid_auth"}

    cloud.failure = None
    result = await flow.async_step_email(CREDENTIALS)
    assert result["step_id"] == "devices"
    assert len(cloud.login_calls) == 2
    assert cloud.login_calls[0]["device_id"] == cloud.login_calls[1]["device_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (QuboAuthError("Test login rejected"), "invalid_auth"),
        (QuboConnectionError("Test service unreachable"), "cannot_connect"),
        (aiohttp.ClientConnectionError("Test connection failed"), "cannot_connect"),
        (TimeoutError(), "cannot_connect"),
        (ValueError("Malformed test response"), "invalid_response"),
    ],
)
async def test_login_failure_is_recoverable(cloud, failure, expected) -> None:
    cloud.failure = failure
    result = await make_flow(make_hass()).async_step_email(CREDENTIALS)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "email"
    assert result["errors"] == {"base": expected}
    assert cloud.discovery_calls == 0
    cloud.session.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_nonrenewable_session_is_not_saved(cloud) -> None:
    cloud.refresh_token = None
    result = await make_flow(make_hass()).async_step_email(CREDENTIALS)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_refresh_token"}
    assert cloud.discovery_calls == 0


@pytest.mark.asyncio
async def test_no_hcp01_cameras_does_not_create_entry(cloud) -> None:
    cloud.devices = [SimpleNamespace(device_id="unrelated", name="Other", model="HCP10")]
    result = await make_flow(make_hass()).async_step_email(CREDENTIALS)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_supported_devices"


@pytest.mark.asyncio
async def test_selection_rejects_empty_or_unknown_ids_and_deduplicates(cloud) -> None:
    flow = make_flow(make_hass())
    await flow.async_step_email(CREDENTIALS)
    result = await flow.async_step_devices({CONF_DEVICE_IDS: []})
    assert result["errors"] == {"base": "no_devices_selected"}
    result = await flow.async_step_devices({CONF_DEVICE_IDS: ["camera-hcp10"]})
    assert result["errors"] == {"base": "invalid_device"}
    result = await flow.async_step_devices(
        {CONF_DEVICE_IDS: ["camera-hcp01", "camera-hcp01"]}
    )
    assert result["data"][CONF_DEVICE_IDS] == ["camera-hcp01"]


@pytest.mark.asyncio
async def test_duplicate_account_uses_framework_abort_guard(cloud) -> None:
    hass = make_hass(make_entry())
    with pytest.raises(AbortFlow) as raised:
        await make_flow(hass).async_step_email(CREDENTIALS)
    assert raised.value.reason == "already_configured"
    assert cloud.discovery_calls == 0
    assert hass.config_entries.updates == []


@pytest.mark.asyncio
async def test_reauth_updates_same_account_and_keeps_cameras_and_login_id(cloud) -> None:
    entry = make_entry()
    hass = make_hass(entry)
    flow = make_flow(hass, reauth_entry=entry)
    form = await flow.async_step_reauth(entry.data)
    assert form["type"] is FlowResultType.MENU
    assert "reauth_confirm" in form["menu_options"]
    cloud.access_token = "renewed-test-token"
    result = await flow.async_step_reauth_confirm(CREDENTIALS)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_ACCESS_TOKEN] == "renewed-test-token"
    assert entry.data[CONF_DEVICE_IDS] == ["camera-hcp01"]
    assert entry.data[CONF_LOGIN_DEVICE_ID] == LOGIN_UUID
    assert cloud.login_calls[0]["device_id"] == LOGIN_UUID
    assert CONF_PASSWORD not in entry.data
    assert hass.config_entries.reloads == [entry.entry_id]
    assert cloud.discovery_calls == 0


@pytest.mark.asyncio
async def test_reauth_cannot_replace_the_account(cloud) -> None:
    entry = make_entry()
    hass = make_hass(entry)
    flow = make_flow(hass, reauth_entry=entry)
    await flow.async_step_reauth(entry.data)
    cloud.account_uuid = "different-test-account"
    with pytest.raises(AbortFlow) as raised:
        await flow.async_step_reauth_confirm(CREDENTIALS)
    assert raised.value.reason == "unique_id_mismatch"
    assert entry.data == entry_data()
    assert hass.config_entries.updates == []
    assert hass.config_entries.reloads == []


@pytest.mark.parametrize("method", ["email", "phone"])
async def test_manual_reconfigure_renews_existing_entry_and_keeps_settings(cloud, method):
    saved = {**entry_data(), "stream_user_app_ids": {"camera-hcp01": "paired-app_camera-hcp01"}}
    entry = make_entry(data=saved, options={CONF_QUALITY: "low", "h264_output": "software"})
    hass = make_hass(entry)
    flow = make_flow(hass, reconfigure_entry=entry)
    menu = await flow.async_step_reconfigure()
    assert menu["type"] is FlowResultType.MENU
    assert menu["menu_options"] == ["email", "phone"]
    assert cloud.login_calls == [] and cloud.phone_request_calls == []
    assert flow._login_device_id == LOGIN_UUID
    if method == "email":
        result = await flow.async_step_email(CREDENTIALS)
    else:
        await begin_phone(flow)
        result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_DEVICE_IDS] == ["camera-hcp01"]
    assert entry.data[CONF_LOGIN_DEVICE_ID] == LOGIN_UUID
    assert entry.data["stream_user_app_ids"] == saved["stream_user_app_ids"]
    assert entry.options == {CONF_QUALITY: "low", "h264_output": "software"}
    assert CONF_PASSWORD not in entry.data and flow_module.CONF_OTP not in entry.data
    assert hass.config_entries.reloads == [entry.entry_id]
    assert cloud.discovery_calls == 0


@pytest.mark.parametrize("method", ["email", "phone"])
async def test_manual_reconfigure_rejects_replacing_the_account(cloud, method):
    entry = make_entry()
    hass = make_hass(entry)
    flow = make_flow(hass, reconfigure_entry=entry)
    await flow.async_step_reconfigure()
    with pytest.raises(AbortFlow) as raised:
        if method == "email":
            cloud.account_uuid = "different-test-account"
            await flow.async_step_email(CREDENTIALS)
        else:
            cloud.phone_profiles[0]["uuid"] = "different-test-account"
            await begin_phone(flow)
            await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert raised.value.reason == "unique_id_mismatch"
    assert entry.data == entry_data()
    assert hass.config_entries.updates == []
    assert hass.config_entries.reloads == []


@pytest.mark.parametrize("failure_stage", ["restore", "discovery", "first_refresh"])
async def test_setup_auth_failure_starts_real_reauth_even_without_loaded_handler(monkeypatch, failure_stage):
    import asyncio
    import homeassistant.config_entries as ha_entries
    import custom_components.qubo_hcp01 as integration
    from homeassistant.exceptions import ConfigEntryAuthFailed
    entry = make_entry()
    hass = make_hass(entry)
    tasks = []

    def create_task(coro, name=None, **kwargs):
        task = asyncio.create_task(coro, name=name)
        tasks.append(task)
        return task

    hass.async_create_task = create_task
    hass.config_entries.flow.async_init = AsyncMock(return_value={"type": FlowResultType.MENU, "flow_id": "new-reauth"})
    issue = Mock()
    monkeypatch.setattr(ha_entries.ir, "async_create_issue", issue)
    monkeypatch.delitem(ha_entries.HANDLERS, DOMAIN, raising=False)
    client = SimpleNamespace()
    restore = AsyncMock(side_effect=QuboAuthError("expired")) if failure_stage == "restore" else AsyncMock(return_value=client)
    coordinator = SimpleNamespace(
        async_discover=AsyncMock(side_effect=QuboAuthError("expired") if failure_stage == "discovery" else None),
        async_config_entry_first_refresh=AsyncMock(side_effect=ConfigEntryAuthFailed("Sign in to Qubo again")),
        async_shutdown=AsyncMock(),
    )
    monkeypatch.setattr(integration, "async_make_client", restore)
    monkeypatch.setattr(integration, "QuboCoordinator", lambda *a: coordinator)
    with pytest.raises(ConfigEntryAuthFailed, match="Sign in"):
        await integration.async_setup_entry(hass, entry)
    await asyncio.gather(*tasks)
    assert len(tasks) == 1
    hass.config_entries.flow.async_init.assert_awaited_once()
    context = hass.config_entries.flow.async_init.await_args.kwargs["context"]
    assert context["source"] == SOURCE_REAUTH and context["entry_id"] == entry.entry_id
    issue.assert_called_once()
    assert issue.call_args.kwargs["config_entry_id"] == entry.entry_id
    assert (coordinator.async_shutdown.await_count == 1) == (failure_stage != "restore")


@pytest.mark.asyncio
async def test_restore_uses_saved_identity_and_shared_session(cloud, monkeypatch) -> None:
    def unexpected_default_identity() -> str:
        raise AssertionError("Must not read or write a home-directory device ID")

    monkeypatch.setattr("qubopy.auth._get_or_create_device_id", unexpected_default_identity)
    client = await async_make_client(make_hass(), entry_data())
    assert isinstance(client, QuboClient)
    assert client.auth.device_id == LOGIN_UUID
    assert client.auth.tokens.access_token == "test-access-token"
    assert client.auth.tokens.refresh_token == "test-refresh-token"
    assert client.auth.tokens.user_uuid == ACCOUNT_UUID
    assert client.auth._session is cloud.session
    assert client._session is cloud.session
    assert cloud.login_calls == []
    await client.close()
    cloud.session.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [CONF_ACCESS_TOKEN, CONF_LOGIN_DEVICE_ID, CONF_USER_UUID])
async def test_restore_rejects_incomplete_session(cloud, missing) -> None:
    data = entry_data()
    data.pop(missing)
    with pytest.raises(QuboAuthError, match="incomplete"):
        await async_make_client(make_hass(), data)


def test_token_snapshot_contains_only_expected_session_fields() -> None:
    auth = QuboAuth(device_id=LOGIN_UUID, session=SimpleNamespace(closed=False))
    with pytest.raises(QuboAuthError):
        token_data(auth)
    auth.set_tokens(
        access_token="test-access-token",
        refresh_token="test-refresh-token",
        user_uuid=ACCOUNT_UUID,
        expires_at=1900000000.0,
        mqtt_password="unused-test-field",
    )
    assert set(token_data(auth)) == {
        CONF_ACCESS_TOKEN, CONF_REFRESH_TOKEN, CONF_USER_UUID, CONF_EXPIRES_AT
    }


def test_token_persistence_only_updates_changes_and_keeps_other_data() -> None:
    entry = make_entry()
    hass = make_hass(entry)
    auth = QuboAuth(device_id=LOGIN_UUID, session=SimpleNamespace(closed=False))
    auth.set_tokens(
        access_token="test-access-token",
        refresh_token="test-refresh-token",
        user_uuid=ACCOUNT_UUID,
        expires_at=1900000000.0,
    )
    assert not async_persist_tokens(hass, entry, auth)
    assert hass.config_entries.updates == []

    auth.set_tokens(
        access_token="rotated-test-access",
        refresh_token="rotated-test-refresh",
        user_uuid=ACCOUNT_UUID,
        expires_at=1900003600.0,
    )
    assert async_persist_tokens(hass, entry, auth)
    assert entry.data[CONF_ACCESS_TOKEN] == "rotated-test-access"
    assert entry.data[CONF_REFRESH_TOKEN] == "rotated-test-refresh"
    assert entry.data[CONF_DEVICE_IDS] == ["camera-hcp01"]
    assert entry.data[CONF_LOGIN_DEVICE_ID] == LOGIN_UUID
    assert entry.data[CONF_EMAIL] == EMAIL
    assert not async_persist_tokens(hass, entry, auth)
    assert len(hass.config_entries.updates) == 1
    assert hass.config_entries.reloads == []


def test_token_persistence_refuses_a_different_identity() -> None:
    entry = make_entry()
    hass = make_hass(entry)
    auth = QuboAuth(device_id=LOGIN_UUID, session=SimpleNamespace(closed=False))
    auth.set_tokens(
        access_token="test-access-token",
        user_uuid="different-test-account",
        expires_at=1900000000.0,
    )
    with pytest.raises(QuboAuthError, match="different account"):
        async_persist_tokens(hass, entry, auth)
    assert hass.config_entries.updates == []


@pytest.mark.asyncio
async def test_options_defaults_and_input_bounds() -> None:
    entry = make_entry()
    options = flow_module.QuboHcp01ConfigFlow.async_get_options_flow(entry)
    options.hass = make_hass(entry)
    options.handler = entry.entry_id
    options.flow_id = "test-options-flow"
    options.context = {"source": "init"}
    result = await options.async_step_init()
    schema = result["data_schema"]
    local_defaults = {"record_detections": True, "clip_duration": 30, "relay_url": "", "relay_stream": "qubo_hcp01", "relay_camera": "camera-hcp01", "relay_microphone": False}
    assert schema({}) == {CONF_POLL_INTERVAL: 60, CONF_QUALITY: "high", "video_route": "auto", "force_hevc": False, "h264_output": "original", **local_defaults}
    assert schema({CONF_POLL_INTERVAL: 300, CONF_QUALITY: "low"}) == {
        CONF_POLL_INTERVAL: 300, CONF_QUALITY: "low", "video_route": "auto", "force_hevc": False, "h264_output": "original", **local_defaults
    }
    assert schema({"force_hevc": True})["force_hevc"] is True
    for data in (
        {CONF_POLL_INTERVAL: 29, CONF_QUALITY: "high"},
        {CONF_POLL_INTERVAL: 301, CONF_QUALITY: "high"},
        {CONF_POLL_INTERVAL: 60, CONF_QUALITY: "unknown"},
        {"force_hevc": "true"},
        {"h264_output": "unsupported"},
        {"clip_duration": 9}, {"clip_duration": 121},
    ):
        with pytest.raises(vol.Invalid):
            schema(data)
    assert options.automatic_reload


@pytest.mark.parametrize("output,old,force,status,error,checks", [
    ("pi4", {}, True, "passed", None, 1),
    ("pi4", {}, True, "device_unavailable", "h264_device_unavailable", 1),
    ("software", {}, True, "passed", None, 1),
    ("software", {}, True, "encoder_missing", "h264_encoder_missing", 1),
    ("software", {}, False, "passed", "h264_requires_hevc", 0),
    ("pi4", {"hardware_h264": True}, True, "passed", None, 0),
    ("software", {"hardware_h264": True}, True, "passed", None, 1),
    ("software", {"h264_output": "software"}, True, "passed", None, 0),
    ("original", {"hardware_h264": True}, False, "passed", None, 0),
])
async def test_output_option_probes_changed_encoder_and_keeps_settings_on_failure(
    monkeypatch, output, old, force, status, error, checks
):
    from custom_components.qubo_hcp01.media import H264ProbeResult
    entry = make_entry(options={"force_hevc": True, **old})
    entry.runtime_data = SimpleNamespace(video_preflight=None)
    flow = flow_module.QuboHcp01ConfigFlow.async_get_options_flow(entry)
    flow.hass = make_hass(entry)
    flow.handler = entry.entry_id
    flow.flow_id = "test-output-options"
    flow.context = {"source": "init"}
    report = H264ProbeResult(output, status)
    probe = AsyncMock(return_value=report)
    monkeypatch.setattr(flow_module, "async_probe_h264", probe)
    monkeypatch.setattr("homeassistant.components.ffmpeg.get_ffmpeg_manager", lambda _: SimpleNamespace(binary="test-ffmpeg"))
    submitted = {"force_hevc": force, "h264_output": output, CONF_POLL_INTERVAL: 60, CONF_QUALITY: "high"}
    result = await flow.async_step_init(submitted)
    if error:
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"h264_output": error}
        rendered = result["data_schema"]({})
        assert all(rendered[key] == value for key, value in submitted.items())
    else:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == submitted
        assert "hardware_h264" not in result["data"]
    assert probe.await_count == checks
    if checks:
        probe.assert_awaited_once_with("test-ffmpeg", output)
        assert entry.runtime_data.video_preflight == report.as_dict()
    assert flow.hass.config_entries.updates == []
    assert flow.hass.config_entries.reloads == []


@pytest.mark.parametrize("target,expected", [("", "relay_camera_required"), ("unselected-camera", "relay_camera_required"), ("camera-hcp01", None)])
async def test_relay_options_bind_one_selected_camera_and_preserve_local_settings(monkeypatch, target, expected):
    entry = make_entry(options={"recording_disabled_devices": ["camera-hcp01", "removed-camera"]})
    flow = flow_module.QuboHcp01ConfigFlow.async_get_options_flow(entry)
    flow.hass = make_hass(entry)
    flow.handler, flow.flow_id, flow.context = entry.entry_id, "relay-options", {"source": "init"}
    probe = AsyncMock()
    monkeypatch.setattr(flow_module, "async_validate_relay", probe)
    monkeypatch.setattr(flow_module, "async_get_clientsession", lambda _: "shared-session")
    data = {"relay_url": "http://relay.invalid:1984/", "relay_stream": "known_camera", "relay_camera": target, "relay_microphone": False, "record_detections": True, "clip_duration": 30}
    result = await flow.async_step_init(data)
    if expected:
        assert result["type"] is FlowResultType.FORM
        assert result["errors"]["relay_camera"] == expected
        probe.assert_not_awaited()
    else:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"]["relay_url"] == "http://relay.invalid:1984"
        assert result["data"]["recording_disabled_devices"] == ["camera-hcp01"]
        probe.assert_awaited_once_with("shared-session", "http://relay.invalid:1984", "known_camera")


async def test_blank_relay_url_keeps_cloud_mode_without_a_network_probe(monkeypatch):
    entry = make_entry()
    flow = flow_module.QuboHcp01ConfigFlow.async_get_options_flow(entry)
    flow.hass = make_hass(entry)
    flow.handler, flow.flow_id, flow.context = entry.entry_id, "relay-options", {"source": "init"}
    probe = AsyncMock()
    monkeypatch.setattr(flow_module, "async_validate_relay", probe)
    result = await flow.async_step_init({"relay_url": "   ", "record_detections": False})
    assert result["data"]["relay_url"] == ""
    probe.assert_not_awaited()


@pytest.mark.asyncio
async def test_method_menu_does_not_send_an_sms(cloud) -> None:
    result = await make_flow(make_hass()).async_step_user()
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["email", "phone"]
    assert cloud.phone_request_calls == []
    assert cloud.login_calls == []


async def begin_phone(flow) -> dict[str, Any]:
    return await flow.async_step_phone(
        {flow_module.CONF_PHONE: "9999999999", flow_module.CONF_ISD_CODE: "+91"}
    )


@pytest.mark.asyncio
async def test_phone_login_finalizes_and_saves_neither_phone_nor_otp(cloud) -> None:
    flow = make_flow(make_hass())
    form = await flow.async_step_phone()
    assert form["step_id"] == "phone"
    assert cloud.phone_request_calls == []
    form = await begin_phone(flow)
    assert form["step_id"] == "otp"
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["step_id"] == "devices"
    result = await flow.async_step_devices({CONF_DEVICE_IDS: ["camera-hcp01"]})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data[CONF_REFRESH_TOKEN] == "test-phone-refresh-token"
    assert data[CONF_USER_UUID] == ACCOUNT_UUID
    assert data[CONF_LOGIN_DEVICE_ID] == cloud.phone_request_calls[0]["device_id"]
    assert data[CONF_LOGIN_DEVICE_ID] == cloud.phone_verify_calls[0]["device_id"]
    assert data[CONF_LOGIN_DEVICE_ID] == cloud.phone_finalize_calls[0]["device_id"]
    assert cloud.phone_verify_calls[0]["session_uuid"] == "test-phone-challenge"
    assert cloud.phone_finalize_calls[0]["device_attribute"] == LOGIN_DEVICE_NAME
    for transient in (flow_module.CONF_PHONE, flow_module.CONF_OTP, CONF_PASSWORD):
        assert transient not in data
    assert "120987" not in repr(data)
    assert "9999999999" not in repr(data)
    assert "120987" not in repr(flow.__dict__)
    assert flow._phone == ""
    assert flow._otp_session_uuid == ""
    assert flow._phone_profiles == []
    assert flow._phone_auth is None
    cloud.session.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_phone_account_selection_uses_the_chosen_profile(cloud) -> None:
    cloud.phone_profiles = [
        {"uuid": "other-test-account", "token": "other-test-token", "name": "Other", "phone": "9999999999"},
        {"uuid": ACCOUNT_UUID, "token": "chosen-test-token", "name": "Home", "phone": "9999999999"},
    ]
    flow = make_flow(make_hass())
    await begin_phone(flow)
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["step_id"] == "profile"
    assert cloud.phone_finalize_calls == []
    invalid = await flow.async_step_profile({flow_module.CONF_PROFILE_INDEX: "99"})
    assert invalid["errors"] == {"base": "invalid_profile"}
    result = await flow.async_step_profile({flow_module.CONF_PROFILE_INDEX: "1"})
    assert result["step_id"] == "devices"
    assert cloud.phone_finalize_calls[0]["profile"]["uuid"] == ACCOUNT_UUID
    result = await flow.async_step_devices({CONF_DEVICE_IDS: ["camera-hcp01"]})
    assert result["data"][CONF_USER_UUID] == ACCOUNT_UUID


@pytest.mark.asyncio
async def test_phone_profile_with_refresh_token_needs_no_extra_exchange(cloud) -> None:
    cloud.phone_profiles[0]["refreshToken"] = "already-renewable-test-token"
    flow = make_flow(make_hass())
    await begin_phone(flow)
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["step_id"] == "devices"
    assert cloud.phone_finalize_calls == []
    result = await flow.async_step_devices({CONF_DEVICE_IDS: ["camera-hcp01"]})
    assert result["data"][CONF_REFRESH_TOKEN] == "already-renewable-test-token"


@pytest.mark.asyncio
async def test_phone_session_without_refresh_token_is_not_saved(cloud) -> None:
    cloud.phone_refresh_token = None
    flow = make_flow(make_hass())
    await begin_phone(flow)
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "profile"
    assert result["errors"] == {"base": "no_refresh_token"}
    assert cloud.discovery_calls == 0


@pytest.mark.asyncio
async def test_phone_reauth_keeps_saved_identity_and_camera_selection(cloud) -> None:
    entry = make_entry()
    hass = make_hass(entry)
    flow = make_flow(hass, reauth_entry=entry)
    result = await flow.async_step_reauth(entry.data)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["reauth_confirm", "phone"]
    await begin_phone(flow)
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_DEVICE_IDS] == ["camera-hcp01"]
    assert entry.data[CONF_LOGIN_DEVICE_ID] == LOGIN_UUID
    assert entry.data[CONF_REFRESH_TOKEN] == "test-phone-refresh-token"
    assert cloud.phone_request_calls[0]["device_id"] == LOGIN_UUID
    assert hass.config_entries.reloads == [entry.entry_id]
    assert flow_module.CONF_PHONE not in entry.data
    assert flow_module.CONF_OTP not in entry.data
    assert cloud.discovery_calls == 0


@pytest.mark.asyncio
async def test_phone_reauth_rejects_a_different_account(cloud) -> None:
    cloud.phone_profiles[0]["uuid"] = "another-test-account"
    entry = make_entry()
    hass = make_hass(entry)
    flow = make_flow(hass, reauth_entry=entry)
    await flow.async_step_reauth(entry.data)
    await begin_phone(flow)
    with pytest.raises(AbortFlow) as raised:
        await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert raised.value.reason == "unique_id_mismatch"
    assert entry.data == entry_data()
    assert hass.config_entries.updates == []


@pytest.mark.asyncio
async def test_phone_request_failure_does_not_reach_verification(cloud) -> None:
    cloud.phone_request_failure = QuboConnectionError("Test service unreachable")
    result = await begin_phone(make_flow(make_hass()))
    assert result["step_id"] == "phone"
    assert result["errors"] == {"base": "cannot_connect"}
    assert cloud.phone_verify_calls == []


@pytest.mark.asyncio
async def test_invalid_phone_input_does_not_send_an_sms(cloud) -> None:
    result = await make_flow(make_hass()).async_step_phone(
        {flow_module.CONF_PHONE: "", flow_module.CONF_ISD_CODE: "+"}
    )
    assert result["errors"] == {"base": "invalid_phone"}
    assert cloud.phone_request_calls == []


@pytest.mark.asyncio
async def test_wrong_otp_is_retryable_and_not_retained(cloud) -> None:
    flow = make_flow(make_hass())
    await begin_phone(flow)
    cloud.phone_verify_failure = QuboAuthError("Test code rejected")
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["step_id"] == "otp"
    assert result["errors"] == {"base": "invalid_otp"}
    assert "120987" not in repr(flow.__dict__)
    cloud.phone_verify_failure = None
    result = await flow.async_step_otp({flow_module.CONF_OTP: "987012"})
    assert result["step_id"] == "devices"
    assert len(cloud.phone_request_calls) == 1


@pytest.mark.asyncio
async def test_phone_finalization_failure_can_retry_without_another_sms(cloud) -> None:
    flow = make_flow(make_hass())
    await begin_phone(flow)
    cloud.phone_finalize_failure = QuboConnectionError("Test exchange unreachable")
    result = await flow.async_step_otp({flow_module.CONF_OTP: "120987"})
    assert result["step_id"] == "profile"
    assert result["errors"] == {"base": "cannot_connect"}
    cloud.phone_finalize_failure = None
    result = await flow.async_step_profile({flow_module.CONF_PROFILE_INDEX: "0"})
    assert result["step_id"] == "devices"
    assert len(cloud.phone_request_calls) == 1
    assert len(cloud.phone_verify_calls) == 1
