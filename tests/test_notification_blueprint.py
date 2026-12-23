"""Validate and execute blueprint fan-out without contacting any phones."""

from pathlib import Path

import pytest
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.components.event.trigger import EVENT_RECEIVED_TRIGGER_SCHEMA
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, script, template
from homeassistant.util import yaml as yaml_util


def substitute_blueprint(**extra_inputs):
    path = Path(__file__).resolve().parents[1] / "blueprints/automation/qubo_hcp01/person_notification.yaml"
    blueprint = Blueprint(yaml_util.load_yaml(str(path)), schema=BLUEPRINT_SCHEMA, expected_domain="automation")
    inputs = BlueprintInputs(blueprint, {"use_blueprint": {
        "path": "qubo_hcp01/person_notification.yaml",
        "input": {"detection_entity": "event.test_detection", "phone": "test-phone", **extra_inputs},
    }})
    inputs.validate()
    return inputs.async_substitute()


@pytest.mark.parametrize("entity_exists", [False, True])
async def test_blueprint_manual_action_renders_without_trigger(tmp_path, entity_exists):
    config = substitute_blueprint()
    trigger = config["triggers"][0]
    EVENT_RECEIVED_TRIGGER_SCHEMA({key: value for key, value in trigger.items() if key != "trigger"})
    assert config["variables"]["additional_phone_ids"] == []
    assert config["actions"][-1]["delay"]["seconds"] == 30
    assert config["mode"] == "single"
    hass = HomeAssistant(str(tmp_path))
    try:
        if entity_exists:
            hass.states.async_set("event.test_detection", "unknown", {"friendly_name": "Hallway Detection"})
        variables = cv.SCRIPT_VARIABLES_SCHEMA(config["variables"])
        values = variables.async_render(hass, {})
        assert values["notification_message"] == ("Hallway Detection" if entity_exists else "Qubo camera") + ": person detection alert."
        assert values["extra_phone_ids"] == []
    finally:
        await hass.async_stop()


@pytest.mark.parametrize("additional,failures,expected", [
    (None, (), ["test-phone"]),  # Old saved input has no new field.
    (["second-phone", "third-phone", "test-phone", "second-phone"], (), ["test-phone", "second-phone", "third-phone"]),
    (["second-phone", "third-phone"], ("test-phone",), ["test-phone", "second-phone", "third-phone"]),
    (["second-phone", "third-phone"], ("second-phone",), ["test-phone", "second-phone", "third-phone"]),
])
async def test_real_ha_script_attempts_each_selected_phone_once_and_continues_after_failure(
    tmp_path, monkeypatch, additional, failures, expected
):
    inputs = {"cooldown": 0}
    if additional is not None:
        inputs["additional_phones"] = additional
    config = substitute_blueprint(**inputs)
    hass = HomeAssistant(str(tmp_path))
    attempts = []
    runner = None
    try:
        async def record(phone_id, data):
            attempts.append(phone_id)
            assert data["title"] == "Qubo person alert"
            assert data["message"] == "Qubo camera: person detection alert."
            if phone_id in failures:
                raise HomeAssistantError("Synthetic phone unavailable")

        async def primary(hass_arg, action, variables, context):
            assert action["domain"] == "mobile_app" and action["device_id"] == "test-phone"
            await record("test-phone", {
                key: template.Template(action[key], hass).async_render(variables)
                for key in ("title", "message")
            })

        async def extra(call):
            # Every action has one explicit device; no empty/all-device target.
            phone_ids = cv.ensure_list(call.data["device_id"])
            assert len(phone_ids) == 1 and phone_ids[0] in expected
            await record(phone_ids[0], call.data)

        hass.services.async_register("notify", "send_message", extra)
        # Run HA's actual parallel/repeat/template/error-handling machinery.
        # Only the existing device-action and outbound push boundaries are fake.
        monkeypatch.setattr(script.device_action, "async_call_action_from_config", primary)
        actions = cv.SCRIPT_SCHEMA(config["actions"])
        variables = cv.SCRIPT_VARIABLES_SCHEMA(config["variables"])
        runner = script.Script(hass, actions, "Qubo test", "automation", variables=variables, script_mode=config["mode"])
        result = await runner.async_run(context=Context())
        assert result is not None
        assert sorted(attempts) == sorted(expected)
        assert not runner.is_running
    finally:
        if runner is not None:
            await runner.async_unload()
        await hass.async_stop()
