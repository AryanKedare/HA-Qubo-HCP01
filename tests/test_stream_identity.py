"""Registered same-unit apps retain a stable choice across discovery changes."""

from types import SimpleNamespace

from custom_components.qubo_hcp01.stream_identity import stream_user_app_ids


def device(name, unit="home"):
    return SimpleNamespace(info=SimpleNamespace(name=name, unit_uuid=unit))


def camera(unit="home"):
    return SimpleNamespace(unit_id=unit, device_id="camera")


def test_one_app_in_same_unit():
    assert stream_user_app_ids([device("MobileApp_paired")], camera()) == ("paired_camera",)


def test_multiple_registered_apps_do_not_fall_back_to_an_unregistered_id():
    apps = [device("MobileApp_two"), device("MobileApp_one")]
    assert stream_user_app_ids(apps, camera()) == ("one_camera", "two_camera")
    assert stream_user_app_ids(apps[::-1], camera()) == ("one_camera", "two_camera")


def test_remembered_registered_identity_survives_additional_phone():
    apps = [device("MobileApp_one"), device("MobileApp_two")]
    assert stream_user_app_ids(apps, camera(), preferred="two_camera") == ("two_camera", "one_camera")


def test_registered_login_identity_is_preferred_and_missing_ids_are_ignored():
    apps = [device("MobileApp_one"), device("MobileApp_two")]
    assert stream_user_app_ids(apps, camera(), login_device_id="two")[0] == "two_camera"
    assert stream_user_app_ids(apps, camera(), preferred="revoked_camera", login_device_id="unregistered") == ("one_camera", "two_camera")


def test_duplicate_records_do_not_create_false_ambiguity():
    assert stream_user_app_ids([device("MobileApp_paired"), device("Mobile App - paired")], camera()) == ("paired_camera",)


def test_other_unit_is_not_a_fallback():
    assert stream_user_app_ids([device("MobileApp_other", "another-home")], camera()) == ()


def test_missing_identity_does_not_invent_one():
    assert stream_user_app_ids([device("Ordinary appliance")], camera()) == ()
    assert stream_user_app_ids([device("MobileApp_")], camera()) == ()
    assert stream_user_app_ids([device("MobileApp_paired")], camera("")) == ()
