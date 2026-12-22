"""Paired-app stream identity selection is unit scoped and deterministic."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / "qubo_doorbell" / "stream_identity.py"
spec = importlib.util.spec_from_file_location("qubo_test_stream_identity", SOURCE)
identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(identity)


def dev(name, unit, uid):
    return SimpleNamespace(info=SimpleNamespace(name=name, unit_uuid=unit, uuid=uid))


class StreamIdentityTests(unittest.TestCase):
    def test_prefers_mobile_app_from_same_unit(self):
        camera = dev("Cam360", "home-b", "camera-2")
        devices = [
            dev("MobileApp_first", "home-a", "mobile-a"),
            camera,
            dev("MobileApp_paired", "home-b", "mobile-b"),
        ]
        self.assertEqual(identity.stream_user_app_id(devices, camera), "paired_camera-2")

    def test_legacy_mobile_app_name(self):
        camera = dev("Doorbell", "home-a", "camera-1")
        self.assertEqual(
            identity.stream_user_app_id([camera, dev("Mobile App - legacy", "home-a", "m")], camera),
            "legacy_camera-1",
        )

    def test_single_mobile_app_fallback(self):
        camera = dev("Camera", None, "camera")
        self.assertEqual(
            identity.stream_user_app_id([camera, dev("MobileApp_only", "home", "mobile")], camera),
            "only_camera",
        )

    def test_ambiguous_units_do_not_guess(self):
        camera = dev("Camera", "unknown", "camera")
        devices = [camera, dev("MobileApp_one", "home1", "m1"), dev("MobileApp_two", "home2", "m2")]
        self.assertIsNone(identity.stream_user_app_id(devices, camera))

    def test_no_mobile_app_falls_back_to_upstream(self):
        camera = dev("Camera", "home", "camera")
        self.assertIsNone(identity.stream_user_app_id([camera], camera))


if __name__ == "__main__":
    unittest.main()
