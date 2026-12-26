"""Set up Qubo HCP01 cameras with normal Qubo account authentication."""

import asyncio
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import aiohttp
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import selector
from qubopy import QuboAuth
from qubopy.exceptions import QuboAuthError, QuboConnectionError, QuboError
import voluptuous as vol

from .auth import QuboReadRetryClient, token_data
from .media import async_probe_h264, video_output_mode
from .relay import async_validate_relay, validate_relay_stream_name, validate_relay_url
from .state import supported_model
from .const import (
    AUTH_TIMEOUT,
    CONF_DEVICE_IDS,
    CONF_LOGIN_DEVICE_ID,
    CONF_POLL_INTERVAL,
    CONF_QUALITY,
    CONF_FORCE_HEVC,
    CONF_VIDEO_ROUTE,
    DEFAULT_VIDEO_ROUTE,
    VIDEO_ROUTES,
    CONF_RECORD_DETECTIONS,
    CONF_RECORD_DISABLED,
    CONF_CLIP_DURATION,
    DEFAULT_CLIP_DURATION,
    CONF_RELAY_URL,
    CONF_RELAY_STREAM,
    CONF_RELAY_CAMERA,
    CONF_RELAY_MICROPHONE,
    CONF_H264_OUTPUT,
    VIDEO_OUTPUTS,
    CONF_REFRESH_TOKEN,
    CONF_USER_UUID,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_QUALITY,
    DOMAIN,
    LOGIN_DEVICE_NAME,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    NAME,
    STREAM_QUALITIES,
)

CONF_PHONE = "phone"
CONF_ISD_CODE = "isd_code"
CONF_OTP = "otp"
CONF_PROFILE_INDEX = "profile_index"


class _NoRefreshToken(Exception):
    """The vendor returned a session that cannot be renewed."""


def _login_schema(email: str = "") -> vol.Schema:
    """Ask for credentials without saving or pre-filling a password."""
    return vol.Schema(
        {
            vol.Required(CONF_EMAIL, default=email): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
            ),
            vol.Required(CONF_PASSWORD): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
        }
    )


class QuboHcp01ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Validate the account, then let its owner select HCP01 cameras."""

    VERSION = 1

    def __init__(self) -> None:
        self._login_device_id = str(uuid4())
        self._pending_data: dict[str, Any] = {}
        self._device_choices: dict[str, str] = {}
        self._phone_auth: QuboAuth | None = None
        self._phone = ""
        self._isd_code = "+91"
        self._otp_session_uuid = ""
        self._phone_profiles: list[dict[str, Any]] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> "QuboHcp01OptionsFlow":
        """Return the settings flow."""
        return QuboHcp01OptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose an account sign-in method; displaying this sends no SMS."""
        return self.async_show_menu(step_id="user", menu_options=["email", "phone"])

    async def async_step_email(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in with an email address and password."""
        return await self._async_login_step("email", user_input)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Renew this same account without changing the registered cameras."""
        self._login_device_id = str(entry_data.get(CONF_LOGIN_DEVICE_ID) or uuid4())
        return self.async_show_menu(
            step_id="reauth_method", menu_options=["reauth_confirm", "phone"]
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect fresh credentials for an expired session."""
        return await self._async_login_step("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer sign-in directly from the existing entry's Reconfigure action."""
        entry = self._get_reconfigure_entry()
        self._login_device_id = str(entry.data.get(CONF_LOGIN_DEVICE_ID) or uuid4())
        return self.async_show_menu(step_id="reconfigure", menu_options=["email", "phone"])

    def _existing_entry(self) -> ConfigEntry | None:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    async def _async_login_step(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        existing_entry = self._existing_entry()
        email = str(existing_entry.data.get(CONF_EMAIL, "")) if existing_entry else ""

        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            session = async_get_clientsession(self.hass)
            auth = QuboAuth(device_id=self._login_device_id, session=session)
            try:
                async with asyncio.timeout(AUTH_TIMEOUT):
                    await auth.login_with_email(
                        email,
                        user_input[CONF_PASSWORD],
                        device_attribute=LOGIN_DEVICE_NAME,
                    )
                    return await self._async_finish_auth(auth, email=email)
            except _NoRefreshToken:
                errors["base"] = "no_refresh_token"
            except QuboAuthError:
                errors["base"] = "invalid_auth"
            except (QuboConnectionError, aiohttp.ClientError, TimeoutError):
                errors["base"] = "cannot_connect"
            except (QuboError, ValueError, TypeError):
                errors["base"] = "invalid_response"
            finally:
                await auth.close()

        return self.async_show_form(
            step_id=step_id, data_schema=_login_schema(email), errors=errors
        )

    async def _async_finish_auth(
        self, auth: QuboAuth, *, email: str | None = None
    ) -> ConfigFlowResult:
        """Apply the same renewal, identity and discovery checks to both methods."""
        data = {**token_data(auth), CONF_LOGIN_DEVICE_ID: self._login_device_id}
        if not data[CONF_REFRESH_TOKEN]:
            raise _NoRefreshToken
        if email:
            data[CONF_EMAIL] = email
        await self.async_set_unique_id(data[CONF_USER_UUID])
        if (existing_entry := self._existing_entry()) is not None:
            self._abort_if_unique_id_mismatch()
            return self.async_update_reload_and_abort(
                existing_entry, data_updates=data
            )

        self._abort_if_unique_id_configured()
        client = QuboReadRetryClient(auth=auth, session=async_get_clientsession(self.hass))
        try:
            devices = await client.get_all_devices()
        finally:
            await client.close()
        self._device_choices = {
            device.device_id: f"{device.name} ({device.model})"
            for device in devices
            if device.device_id and supported_model(device.model)
        }
        if not self._device_choices:
            return self.async_abort(reason="no_supported_devices")
        self._pending_data = data
        return await self.async_step_devices()

    async def async_step_phone(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Request an SMS only after the user submits a phone number."""
        errors: dict[str, str] = {}
        if user_input is not None:
            phone = str(user_input[CONF_PHONE]).strip()
            isd_code = str(user_input[CONF_ISD_CODE]).strip()
            if not phone.isascii() or not phone.isdigit() or not (
                isd_code.startswith("+") and isd_code[1:].isascii() and isd_code[1:].isdigit()
            ):
                errors["base"] = "invalid_phone"
            else:
                if self._phone_auth is not None:
                    await self._phone_auth.close()
                self._phone_auth = QuboAuth(
                    device_id=self._login_device_id,
                    session=async_get_clientsession(self.hass),
                )
                try:
                    async with asyncio.timeout(AUTH_TIMEOUT):
                        response = await self._phone_auth.request_phone_otp(
                            phone, isd_code=isd_code, device_attribute=LOGIN_DEVICE_NAME
                        )
                    challenge = response.get("uuid")
                    if not isinstance(challenge, str) or not challenge:
                        raise ValueError("Missing phone login challenge")
                    self._phone = phone
                    self._isd_code = isd_code
                    self._otp_session_uuid = challenge
                    self._phone_profiles = []
                    return await self.async_step_otp()
                except QuboAuthError:
                    errors["base"] = "otp_request_failed"
                except (QuboConnectionError, aiohttp.ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"
                except (QuboError, ValueError, TypeError):
                    errors["base"] = "invalid_response"

        return self.async_show_form(
            step_id="phone",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ISD_CODE, default=self._isd_code): str,
                    vol.Required(CONF_PHONE, default=self._phone): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.TEL)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify the submitted code without keeping it on the flow or entry."""
        if self._phone_auth is None or not self._otp_session_uuid:
            return await self.async_step_phone()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                async with asyncio.timeout(AUTH_TIMEOUT):
                    profiles = await self._phone_auth.get_phone_otp_profiles(
                        self._phone,
                        str(user_input[CONF_OTP]).strip(),
                        isd_code=self._isd_code,
                        session_uuid=self._otp_session_uuid,
                        device_attribute=LOGIN_DEVICE_NAME,
                    )
                if not profiles or not all(isinstance(profile, dict) for profile in profiles):
                    raise ValueError("Missing Qubo account profiles")
                self._phone_profiles = profiles
            except QuboAuthError:
                errors["base"] = "invalid_otp"
            except (QuboConnectionError, aiohttp.ClientError, TimeoutError):
                errors["base"] = "cannot_connect"
            except (QuboError, ValueError, TypeError):
                errors["base"] = "invalid_response"
            else:
                if len(profiles) == 1:
                    return await self.async_step_profile({CONF_PROFILE_INDEX: "0"})
                return await self.async_step_profile()

        return self.async_show_form(
            step_id="otp",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_OTP): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose an account and exchange the verified session for renewal tokens."""
        if self._phone_auth is None or not self._phone_profiles:
            return await self.async_step_phone()
        errors: dict[str, str] = {}
        profile_options = {}
        for index, profile in enumerate(self._phone_profiles):
            name = profile.get("name") or profile.get("email") or profile.get("username")
            profile_options[str(index)] = f"{index + 1}: {str(name or 'Qubo account')[:100]}"

        if user_input is not None:
            choice = str(user_input.get(CONF_PROFILE_INDEX, ""))
            if choice not in profile_options:
                errors["base"] = "invalid_profile"
            else:
                auth = self._phone_auth
                profile = self._phone_profiles[int(choice)]
                try:
                    async with asyncio.timeout(AUTH_TIMEOUT):
                        auth.select_profile(self._phone_profiles, profile_index=int(choice))
                        if auth.tokens is None or not auth.tokens.refresh_token:
                            await auth.finalize_phone_login(
                                profile, device_attribute=LOGIN_DEVICE_NAME
                            )
                        result = await self._async_finish_auth(
                            auth, email=str(profile.get("email") or "")
                        )
                except _NoRefreshToken:
                    errors["base"] = "no_refresh_token"
                except QuboAuthError:
                    errors["base"] = "invalid_auth"
                except (QuboConnectionError, aiohttp.ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"
                except (QuboError, ValueError, TypeError):
                    errors["base"] = "invalid_response"
                else:
                    await auth.close()
                    self._phone_auth = None
                    self._phone_profiles = []
                    self._phone = ""
                    self._otp_session_uuid = ""
                    return result

        return self.async_show_form(
            step_id="profile",
            data_schema=vol.Schema({vol.Required(CONF_PROFILE_INDEX): vol.In(profile_options)}),
            errors=errors,
        )

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which discovered HCP01 cameras to add."""
        errors: dict[str, str] = {}
        if user_input is not None:
            selected = user_input.get(CONF_DEVICE_IDS, [])
            if not selected:
                errors["base"] = "no_devices_selected"
            elif any(device_id not in self._device_choices for device_id in selected):
                errors["base"] = "invalid_device"
            else:
                return self.async_create_entry(
                    title=NAME,
                    data={**self._pending_data, CONF_DEVICE_IDS: list(dict.fromkeys(selected))},
                )

        return self.async_show_form(
            step_id="devices",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DEVICE_IDS, default=list(self._device_choices)
                    ): cv.multi_select(self._device_choices)
                }
            ),
            errors=errors,
        )


class QuboHcp01OptionsFlow(OptionsFlowWithReload):
    """Adjust polling and stream quality, then reload the entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the supported settings."""
        errors: dict[str, str] = {}
        selected = self.config_entry.data.get(CONF_DEVICE_IDS, [])
        coordinator = getattr(self.config_entry, "runtime_data", None)
        devices = getattr(coordinator, "devices", {})
        camera_choices = [{"value": "", "label": "No relay camera"}] + [
            {"value": key, "label": str(getattr(devices.get(key), "name", None) or f"Camera {index + 1}")[:100]}
            for index, key in enumerate(selected)
        ]
        if user_input is not None:
            if CONF_RELAY_URL in user_input and not user_input[CONF_RELAY_URL].strip():
                user_input = {**user_input, CONF_RELAY_URL: ""}
            output = user_input.get(CONF_H264_OUTPUT, "original")
            if output != "original":
                if not user_input.get(CONF_FORCE_HEVC, False):
                    errors[CONF_H264_OUTPUT] = "h264_requires_hevc"
                elif output != video_output_mode(self.config_entry.options):
                    from homeassistant.components.ffmpeg import get_ffmpeg_manager

                    probe = await async_probe_h264(get_ffmpeg_manager(self.hass).binary, output)
                    if coordinator := getattr(self.config_entry, "runtime_data", None):
                        coordinator.video_preflight = probe.as_dict()
                    if probe.status != "passed":
                        errors[CONF_H264_OUTPUT] = f"h264_{probe.status}"
            if user_input.get(CONF_RELAY_URL, "").strip():
                try:
                    relay_url = validate_relay_url(user_input[CONF_RELAY_URL])
                except ValueError:
                    errors[CONF_RELAY_URL] = "invalid_relay_url"
                try:
                    relay_stream = validate_relay_stream_name(user_input.get(CONF_RELAY_STREAM, ""))
                except ValueError:
                    errors[CONF_RELAY_STREAM] = "invalid_relay_stream"
                target = user_input.get(CONF_RELAY_CAMERA, "")
                if target not in selected:
                    errors[CONF_RELAY_CAMERA] = "relay_camera_required"
                if not errors:
                    changed = any(user_input.get(key) != self.config_entry.options.get(key) for key in (CONF_RELAY_URL, CONF_RELAY_STREAM, CONF_RELAY_CAMERA))
                    if changed:
                        from homeassistant.exceptions import HomeAssistantError

                        try:
                            await async_validate_relay(async_get_clientsession(self.hass), relay_url, relay_stream)
                        except HomeAssistantError:
                            errors[CONF_RELAY_URL] = "relay_unavailable"
                    user_input = {**user_input, CONF_RELAY_URL: relay_url, CONF_RELAY_STREAM: relay_stream}
            if not errors:
                if disabled := self.config_entry.options.get(CONF_RECORD_DISABLED):
                    user_input = {**user_input, CONF_RECORD_DISABLED: [key for key in disabled if key in selected]}
                return self.async_create_entry(title="", data=user_input)
        defaults = user_input if user_input is not None else self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POLL_INTERVAL,
                        default=defaults.get(
                            CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL
                        ),
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=MIN_POLL_INTERVAL, max=MAX_POLL_INTERVAL),
                    ),
                    vol.Required(
                        CONF_QUALITY,
                        default=defaults.get(CONF_QUALITY, DEFAULT_QUALITY),
                    ): vol.In(STREAM_QUALITIES),
                    vol.Optional(
                        CONF_VIDEO_ROUTE,
                        default=defaults.get(CONF_VIDEO_ROUTE, DEFAULT_VIDEO_ROUTE),
                    ): selector.SelectSelector(selector.SelectSelectorConfig(
                        options=list(VIDEO_ROUTES), translation_key="video_route",
                    )),
                    vol.Optional(
                        CONF_FORCE_HEVC,
                        default=defaults.get(CONF_FORCE_HEVC, False),
                    ): bool,
                    vol.Optional(
                        CONF_H264_OUTPUT,
                        default=video_output_mode(defaults),
                    ): selector.SelectSelector(selector.SelectSelectorConfig(
                        options=list(VIDEO_OUTPUTS), translation_key="h264_output",
                    )),
                    vol.Optional(CONF_RECORD_DETECTIONS, default=defaults.get(CONF_RECORD_DETECTIONS, True)): bool,
                    vol.Optional(CONF_CLIP_DURATION, default=defaults.get(CONF_CLIP_DURATION, DEFAULT_CLIP_DURATION)): vol.All(vol.Coerce(int), vol.Range(min=10, max=120)),
                    vol.Optional(CONF_RELAY_URL, default=defaults.get(CONF_RELAY_URL, "")): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL)),
                    vol.Optional(CONF_RELAY_STREAM, default=defaults.get(CONF_RELAY_STREAM, "qubo_hcp01")): str,
                    vol.Optional(CONF_RELAY_CAMERA, default=defaults.get(CONF_RELAY_CAMERA, selected[0] if len(selected) == 1 else "")): selector.SelectSelector(selector.SelectSelectorConfig(options=camera_choices)),
                    vol.Optional(CONF_RELAY_MICROPHONE, default=defaults.get(CONF_RELAY_MICROPHONE, False)): bool,
                }
            ),
            errors=errors,
        )
