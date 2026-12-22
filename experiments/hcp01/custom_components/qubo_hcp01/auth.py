"""Restore and persist this integration's own Qubo cloud session."""

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from qubopy import QuboAuth, QuboClient
from qubopy.exceptions import QuboAuthError

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_EXPIRES_AT,
    CONF_LOGIN_DEVICE_ID,
    CONF_REFRESH_TOKEN,
    CONF_USER_UUID,
)


def token_data(auth: QuboAuth) -> dict[str, Any]:
    """Return only session fields intended for config-entry storage."""
    tokens = auth.tokens
    if tokens is None or not tokens.access_token or not tokens.user_uuid:
        raise QuboAuthError("Qubo did not return a usable account session")
    return {
        CONF_ACCESS_TOKEN: tokens.access_token,
        CONF_REFRESH_TOKEN: tokens.refresh_token,
        CONF_USER_UUID: tokens.user_uuid,
        CONF_EXPIRES_AT: tokens.expires_at,
    }


async def async_make_client(
    hass: HomeAssistant, entry_data: Mapping[str, Any]
) -> QuboClient:
    """Build a client using saved tokens and HA's TLS-verifying session.

    Supplying the persisted login UUID prevents the library from writing a
    device identifier in the operating-system user's home directory.
    """
    device_id = entry_data.get(CONF_LOGIN_DEVICE_ID)
    access_token = entry_data.get(CONF_ACCESS_TOKEN)
    user_uuid = entry_data.get(CONF_USER_UUID)
    if not all(
        isinstance(value, str) and value
        for value in (device_id, access_token, user_uuid)
    ):
        raise QuboAuthError("The saved Qubo session is incomplete; sign in again")

    session = async_get_clientsession(hass)
    auth = QuboAuth(device_id=device_id, session=session)
    auth.set_tokens(
        access_token=access_token,
        refresh_token=entry_data.get(CONF_REFRESH_TOKEN),
        user_uuid=user_uuid,
        expires_at=entry_data.get(CONF_EXPIRES_AT),
    )
    return QuboClient(auth=auth, session=session)


@callback
def async_persist_tokens(
    hass: HomeAssistant, entry: ConfigEntry, auth: QuboAuth
) -> bool:
    """Save refreshed tokens only when they changed, preserving other data."""
    updated = token_data(auth)
    if updated[CONF_USER_UUID] != entry.data.get(CONF_USER_UUID):
        raise QuboAuthError("The Qubo session belongs to a different account")
    if all(entry.data.get(key) == value for key, value in updated.items()):
        return False
    hass.config_entries.async_update_entry(entry, data={**entry.data, **updated})
    return True
