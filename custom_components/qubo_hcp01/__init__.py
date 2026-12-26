"""Qubo HCP01 cloud integration."""

from __future__ import annotations

from qubopy.exceptions import QuboAuthError, QuboError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.helpers import entity_registry as er

from .auth import async_make_client
from .const import PLATFORMS
from .coordinator import QuboCoordinator

type QuboConfigEntry = ConfigEntry[QuboCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: QuboConfigEntry) -> bool:
    try:
        client = await async_make_client(hass, entry.data)
    except QuboAuthError as err:
        entry.async_start_reauth(hass)
        raise ConfigEntryAuthFailed("Sign in to Qubo again") from err
    coordinator = QuboCoordinator(hass, entry, client)
    try:
        await coordinator.async_discover()
        await coordinator.async_config_entry_first_refresh()
    except (QuboAuthError, ConfigEntryAuthFailed) as err:
        await coordinator.async_shutdown()
        entry.async_start_reauth(hass)
        if isinstance(err, ConfigEntryAuthFailed):
            raise
        raise ConfigEntryAuthFailed("Sign in to Qubo again") from err
    except (QuboError, UpdateFailed, TimeoutError, ValueError) as err:
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady("The HCP01 cloud service is not available") from err
    except BaseException:
        await coordinator.async_shutdown()
        raise
    entry.runtime_data = coordinator

    async def _async_stop(_event: Event) -> None:
        # HA does not unload entries when it stops. Without this, each restart
        # leaves an open cloud stream counting toward the camera's limit.
        await coordinator.async_shutdown()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop))
    async_enable_supported_controls(hass, entry, coordinator.devices)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.media.start_setup()
    await coordinator.async_start_detections()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: QuboConfigEntry) -> bool:
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_shutdown()
        return True
    return False


def async_enable_supported_controls(hass: HomeAssistant, entry: QuboConfigEntry, device_ids) -> None:
    """Retire the integration's old hidden defaults while preserving user choice."""
    registry = er.async_get(hass)
    enabled_ids = {f"{key}_{suffix}" for key in device_ids for suffix in ("tracking", "reboot")}
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.unique_id in enabled_ids and entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
            registry.async_update_entity(entity.entity_id, disabled_by=None)
