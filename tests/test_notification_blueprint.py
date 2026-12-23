"""The phone action can be tested without fabricating a sensor event."""

from pathlib import Path

import pytest
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.components.event.trigger import EVENT_RECEIVED_TRIGGER_SCHEMA
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template
from homeassistant.util import yaml as yaml_util


@pytest.mark.parametrize("entity_exists", [False, True])
async def test_blueprint_manual_action_renders_without_trigger(tmp_path, entity_exists):
    path = Path(__file__).resolve().parents[1] / "blueprints/automation/qubo_hcp01/person_notification.yaml"
    blueprint = Blueprint(yaml_util.load_yaml(str(path)), schema=BLUEPRINT_SCHEMA, expected_domain="automation")
    inputs = BlueprintInputs(blueprint, {"use_blueprint": {
        "path": "qubo_hcp01/person_notification.yaml",
        "input": {"detection_entity": "event.test_detection", "phone": "test-phone"},
    }})
    inputs.validate()
    config = inputs.async_substitute()
    trigger = config["triggers"][0]
    EVENT_RECEIVED_TRIGGER_SCHEMA({key: value for key, value in trigger.items() if key != "trigger"})
    hass = HomeAssistant(str(tmp_path))
    try:
        if entity_exists:
            hass.states.async_set("event.test_detection", "unknown", {"friendly_name": "Hallway Detection"})
        message = Template(config["actions"][0]["message"], hass).async_render(config["variables"])
        assert message == ("Hallway Detection" if entity_exists else "Qubo camera") + ": person detection alert."
    finally:
        await hass.async_stop()
