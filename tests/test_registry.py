"""Migrate old hidden control defaults without changing a user's choice."""

from types import SimpleNamespace
from unittest.mock import Mock

from homeassistant.helpers import entity_registry as er

from custom_components.qubo_hcp01 import async_enable_supported_controls


def test_only_integration_disabled_tracking_and_restart_are_enabled(monkeypatch):
    rows = [
        SimpleNamespace(entity_id="switch.tracking", unique_id="cam_tracking", disabled_by=er.RegistryEntryDisabler.INTEGRATION),
        SimpleNamespace(entity_id="button.restart", unique_id="cam_reboot", disabled_by=er.RegistryEntryDisabler.INTEGRATION),
        SimpleNamespace(entity_id="button.user_restart", unique_id="other_reboot", disabled_by=er.RegistryEntryDisabler.USER),
        SimpleNamespace(entity_id="switch.unrelated", unique_id="cam_recording_led", disabled_by=er.RegistryEntryDisabler.INTEGRATION),
    ]
    registry = SimpleNamespace(async_update_entity=Mock())
    monkeypatch.setattr(er, "async_get", lambda _: registry)
    monkeypatch.setattr(er, "async_entries_for_config_entry", lambda *args: rows)
    async_enable_supported_controls(None, SimpleNamespace(entry_id="entry"), ["cam", "other"])
    assert registry.async_update_entity.call_args_list == [
        (("switch.tracking",), {"disabled_by": None}),
        (("button.restart",), {"disabled_by": None}),
    ]
