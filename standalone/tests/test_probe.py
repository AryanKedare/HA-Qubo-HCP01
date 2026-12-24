"""Standalone tests require only the local-tool requirements, never HA."""

from contextlib import redirect_stdout
from datetime import datetime, timezone
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

PROBE_PATH = Path(__file__).resolve().parents[1] / "probe.py"
spec = importlib.util.spec_from_file_location("hcp01_local_test_probe", PROBE_PATH)
probe = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = probe
spec.loader.exec_module(probe)


def camera(state="enable"):
    return SimpleNamespace(
        model="HCP01", unit_id="unit", entity_id="entity", device_id="camera-uuid",
        info=SimpleNamespace(extra_data={"handleName": "test-handle"}),
        refresh=AsyncMock(return_value=SimpleNamespace(raw={}, reported={"cameraFunction": {"state": state}})),
        start_stream=AsyncMock(), stop_stream=AsyncMock(), send_service_command=AsyncMock(),
    )


class StandaloneTests(unittest.TestCase):
    def test_doctor_runs_with_home_assistant_imports_blocked(self):
        code = '''import sys, importlib.abc, runpy
class BlockHA(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "homeassistant" or fullname.startswith("homeassistant."):
            raise AssertionError("Home Assistant must not be imported")
sys.meta_path.insert(0, BlockHA())
sys.argv = [sys.argv[1], "doctor"]
runpy.run_path(sys.argv[0], run_name="__main__")
'''
        result = subprocess.run([sys.executable, "-c", code, str(PROBE_PATH)], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["home_assistant_required"])
        self.assertFalse(report["network_contacted"])
        self.assertEqual(report["packages"]["qubopy"], "0.3.6")

    def test_saved_session_has_only_the_token_allowlist(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private" / "session.json"
            store = probe.SessionFile(path)
            auth = SimpleNamespace(device_id="stable-login-uuid", tokens=SimpleNamespace(
                access_token="fake-access", refresh_token="fake-refresh", user_uuid="fake-account", expires_at=1900000000,
                password="must-not-be-saved", otp="123456",
            ))
            store.save(auth)
            saved = store.load()
            self.assertEqual(saved["login_device_id"], auth.device_id)
            self.assertEqual(set(saved["tokens"]), {"access_token", "refresh_token", "user_uuid", "expires_at"})
            self.assertNotIn("must-not-be-saved", path.read_text())
            self.assertNotIn("123456", path.read_text())
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX private-file mode")
    def test_readable_by_others_session_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "session.json"
            path.write_text('{"login_device_id":"test"}')
            path.chmod(0o644)
            with self.assertRaises(probe.ProbeError):
                probe.SessionFile(path).load()

    def test_sanitized_report_drops_nested_payloads_and_credentials(self):
        state = probe.protocol().state.parse_shadow(SimpleNamespace(raw={}, reported={
            "cameraFunction": {"state": "disable"},
            "wifiSettings": {"SSIDName": "secret-network", "password": "fake-wifi-secret", "signalStrength": -66},
            "systemDiagnosis": {"sdCardStatus": {"token": "nested-secret"}},
        }))
        report = probe.state_report(camera(), state, "private-paired-identity")
        text = json.dumps(report)
        self.assertTrue(report["privacy_on"])
        self.assertEqual(report["wifi_signal_dbm"], -66)
        for secret in ("secret-network", "fake-wifi-secret", "nested-secret", "private-paired-identity", "camera-uuid"):
            self.assertNotIn(secret, text)
        self.assertIsNone(report["sd_card_status"])

    def test_global_camera_selector_and_duration(self):
        args = probe.parser().parse_args(["--camera", "1", "preview", "--seconds", "30", "--no-browser"])
        self.assertEqual((args.camera, args.seconds, args.no_browser), ("1", 30, True))
        for value in ("0", "3601"):
            with self.assertRaises(Exception):
                probe.duration(value)


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_event_watch_uses_native_history_and_delivers_a_fresh_first_poll(self):
        async def response(*args, **kwargs):
            return [{"deviceUUID": "camera-uuid", "timestamp": datetime.now(timezone.utc).isoformat(), "services": {
                "recordingControl": {"instanceId": "0", "events": {"stateChanged": {"cause": "PERSON_DETECTED", "record": "start"}}},
            }}]
        client = SimpleNamespace(sp_id="sp", request=AsyncMock(side_effect=response))
        output = io.StringIO()
        with redirect_stdout(output):
            await probe.watch_events(client, camera(), 0.01)
        client.request.assert_awaited_once()
        self.assertEqual(client.request.await_args.args, ("GET", "/control-monitor/api/v1/sp/sp/event-history"))
        self.assertIn('"event": "person"', output.getvalue())

    async def test_privacy_uses_shared_native_endpoint_and_reads_after_write(self):
        for enabled, value in [(True, "disable"), (False, "enable")]:
            with self.subTest(privacy_on=enabled):
                client = SimpleNamespace(sp_id="sp", request=AsyncMock())
                device = camera("enable" if enabled else "disable")
                with redirect_stdout(io.StringIO()):
                    await probe.change_privacy(client, device, enabled)
                client.request.assert_awaited_once_with(
                    "PUT", "/unit-entity-management/api/v1/sp/sp/units/unit/entities/entity/devices/camera-uuid/shadow/attribute",
                    json_data={"serviceName": "cameraFunction", "attributeName": "state", "attributeValue": value, "instanceId": 0},
                )
                device.refresh.assert_awaited_once()

    async def test_ptz_checks_privacy_and_uses_cloud_topic_without_handle(self):
        device = camera("disable")
        with self.assertRaises(probe.ProbeError):
            await probe.move_camera(device, "left")
        device.send_service_command.assert_not_awaited()
        device = camera("enable")
        device.info.extra_data = {}
        device.client = SimpleNamespace(send_command=AsyncMock())
        with redirect_stdout(io.StringIO()):
            await probe.move_camera(device, "right")
        device.client.send_command.assert_awaited_once_with(
            unit_uuid="unit", entity_uuid="entity", device_uuid="camera-uuid",
            command={"payload": {"devices": {
                "deviceUUID": "camera-uuid", "services": {"panTiltControl": {
                    "commands": {"moveRight": {"instanceId": 0, "parameters": {}}}
                }}
            }}, "topic": "/control/unit/camera-uuid/panTiltControl"},
        )

    async def test_preview_error_still_requests_cloud_teardown(self):
        from qubopy.models import LiveStreamUrl
        device = camera()
        device.start_stream.return_value = LiveStreamUrl("rtsps://example.invalid/fake", app_session_id="fake-session")
        viewer = SimpleNamespace(start=lambda: None, close=lambda: None, url="http://127.0.0.1/preview", error="FakeDecodeError", finished=SimpleNamespace(is_set=lambda: True))
        with patch.object(probe, "Preview", return_value=viewer), redirect_stdout(io.StringIO()):
            with self.assertRaises(probe.ProbeError):
                await probe.preview(device, "paired-camera", 1, "low", open_browser=False)
        device.stop_stream.assert_awaited_once_with(app_session_id="fake-session", quality="low", user_app_id="paired-camera")

    async def test_force_hevc_requires_ffmpeg_before_opening_a_cloud_stream(self):
        device = camera()
        with patch.object(probe.shutil, "which", return_value=None):
            with self.assertRaises(probe.ProbeError):
                await probe.preview(device, None, 1, "high", open_browser=False, force_hevc=True)
        device.start_stream.assert_not_awaited()

    async def test_force_hevc_preview_uses_shared_bridge_and_closes_it(self):
        device = camera()
        bridge = SimpleNamespace(async_start=AsyncMock(return_value="http://127.0.0.1:1234/private/stream.ts"), async_close=AsyncMock())
        viewer = SimpleNamespace(start=lambda: None, close=lambda: None, url="http://127.0.0.1/preview", error=None, frames_decoded=1, finished=SimpleNamespace(is_set=lambda: True))
        with patch.object(probe.shutil, "which", return_value="/test/ffmpeg"), patch.object(probe.protocol().media, "HevcBridge", return_value=bridge) as factory, patch.object(probe, "Preview", return_value=viewer), redirect_stdout(io.StringIO()):
            await probe.preview(device, "paired-camera", 1, "high", open_browser=False, force_hevc=True)
            device.start_stream.assert_not_awaited()
            await factory.call_args.args[1]()
            device.start_stream.assert_awaited_once_with(quality="high", user_app_id="paired-camera")
        bridge.async_close.assert_awaited_once()


class MediaTests(unittest.TestCase):
    def test_real_decode_and_loopback_http_preview(self):
        import av
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp:
            video = Path(temp) / "generated.mp4"
            with av.open(str(video), mode="w") as output:
                stream = output.add_stream("mpeg4", rate=5)
                stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
                for index in range(4):
                    frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), (index * 50, 20, 70)))
                    for packet in stream.encode(frame):
                        output.mux(packet)
                for packet in stream.encode():
                    output.mux(packet)
            viewer = probe.Preview(str(video))
            try:
                viewer.start()
                self.assertTrue(viewer.finished.wait(timeout=10))
                self.assertIsNone(viewer.error)
                self.assertGreater(viewer.frames_decoded, 0)
                self.assertTrue(viewer.frame.startswith(b"\xff\xd8"))
                connection = http.client.HTTPConnection("127.0.0.1", viewer.server.server_port, timeout=5)
                connection.request("GET", f"/{viewer.token}/")
                response = connection.getresponse()
                body = response.read().decode()
                self.assertEqual(response.status, 200)
                self.assertNotIn(str(video), body)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                connection.close()
                connection = http.client.HTTPConnection("127.0.0.1", viewer.server.server_port, timeout=5)
                connection.request("GET", "/wrong-token/")
                response = connection.getresponse()
                self.assertEqual(response.status, 404)
                response.read()
                connection.close()
            finally:
                viewer.close()

    def test_unstarted_preview_can_close_without_hanging(self):
        viewer = probe.Preview("not-opened")
        viewer.close()


if __name__ == "__main__":
    unittest.main()
