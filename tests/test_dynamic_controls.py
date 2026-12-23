"""Capabilities reported after startup become usable without a reload."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.qubo_hcp01 import select, sensor, switch
from custom_components.qubo_hcp01.state import Attribute, CameraState


@pytest.mark.parametrize("platform,attribute,expected", [
    (switch, ("recordingConfig", "LEDState"), "cam_recording_led"),
    (sensor, ("wifiSettings", "signalStrength"), "cam_wifi_signal"),
    (select, ("recordingConfig", "triggerEventType"), "cam_recording_trigger"),
])
async def test_late_capability_is_added_once_and_listener_unloads(platform, attribute, expected):
    remove_listener = Mock()
    coordinator = SimpleNamespace(
        devices={"cam": SimpleNamespace(model="HCP01", name="Test")},
        data={"cam": CameraState(available=False)},
        async_add_listener=Mock(return_value=remove_listener),
    )
    entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=Mock())
    added = []
    await platform.async_setup_entry(None, entry, lambda entities: added.extend(entities))
    assert added == []
    update = coordinator.async_add_listener.call_args.args[0]
    entry.async_on_unload.assert_called_once_with(remove_listener)

    coordinator.data["cam"] = CameraState({attribute: Attribute("personDetected", ("personDetected", "motionDetected"))})
    update()
    assert [entity.unique_id for entity in added] == [expected]
    update()
    assert len(added) == 1

    coordinator.data["cam"] = CameraState(available=False)
    update()
    assert len(added) == 1
