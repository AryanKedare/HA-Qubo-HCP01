"""Qubo HCP01 cloud integration."""

from __future__ import annotations

from qubopy.exceptions import QuboAuthError, QuboError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

from .auth import async_make_client
from .const import PLATFORMS
from .coordinator import QuboCoordinator

type QuboConfigEntry = ConfigEntry[QuboCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry) -> bool:
    try:
        client = await async_make_client(hass, entry.data)
    except QuboAuthError as err:
        raise ConfigEntryAuthFailed("Sign in to Qubo again") from err
    coordinator = QuboCoordinator(hass, entry, client)
    try:
        await coordinator.async_discover()
        await coordinator.async_config_entry_first_refresh()
    except QuboAuthError as err:
        await coordinator.async_shutdown()
        raise ConfigEntryAuthFailed("Sign in to Qubo again") from err
    except (QuboError, UpdateFailed, TimeoutError, ValueError) as err:
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady("The HCP01 cloud service is not available") from err
    except BaseException:
        await coordinator.async_shutdown()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_start_detections()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: QuboConfigEntry) -> bool:
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_shutdown()
        return True
    return False
