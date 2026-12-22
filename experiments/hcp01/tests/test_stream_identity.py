"""Account discovery must not select an arbitrary mobile app identity."""

from types import SimpleNamespace

from custom_components.qubo_hcp01.stream_identity import stream_user_app_id


def device(name, unit="home"):
    return SimpleNamespace(info=SimpleNamespace(name=name, unit_uuid=unit))


def camera(unit="home"):
    return SimpleNamespace(unit_id=unit, device_id="camera")


def test_one_app_in_same_unit():
    assert stream_user_app_id([device("MobileApp_paired")], camera()) == "paired_camera"


def test_multiple_same_unit_app_identities_are_ambiguous():
    assert stream_user_app_id([device("MobileApp_one"), device("MobileApp_two")], camera()) is None


def test_duplicate_records_do_not_create_false_ambiguity():
    assert stream_user_app_id([device("MobileApp_paired"), device("Mobile App - paired")], camera()) == "paired_camera"


def test_other_unit_is_not_a_fallback():
    assert stream_user_app_id([device("MobileApp_other", "another-home")], camera()) is None


def test_missing_identity_does_not_invent_one():
    assert stream_user_app_id([device("Ordinary appliance")], camera()) is None
    assert stream_user_app_id([device("MobileApp_")], camera()) is None
    assert stream_user_app_id([device("MobileApp_paired")], camera("")) is None
