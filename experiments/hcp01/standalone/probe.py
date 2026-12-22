#!/usr/bin/env python3
"""Exercise the HCP01 cloud integration without importing Home Assistant."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import getpass
import importlib.metadata
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ssl
import stat
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import uuid4
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SESSION = Path(__file__).resolve().parent / ".state" / "session.json"
LOGIN_NAME = "Qubo HCP01 local test"
_protocol = None


class ProbeError(Exception):
    """An error safe to show without raw cloud responses or credentials."""


def protocol():
    """Load only the three HA-independent source files, bypassing HA bootstrap."""
    global _protocol
    if _protocol is None:
        modules = {}
        for name in ("api", "state", "stream_identity", "media"):
            path = ROOT / "custom_components" / "qubo_hcp01" / f"{name}.py"
            if not path.is_file():
                raise ProbeError("Keep standalone/ beside custom_components/. Download the complete local-test bundle.")
            module_name = f"_hcp01_local_{name}"
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise ProbeError("Could not load the local protocol files")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            modules[name] = module
        _protocol = SimpleNamespace(**modules)
    return _protocol


class SessionFile:
    """Store renewable tokens privately; never save passwords or OTPs."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.path, flags)
        except FileNotFoundError:
            return {}
        except OSError as err:
            raise ProbeError("Could not open the private session file") from err
        with os.fdopen(fd, "r", encoding="utf-8") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                raise ProbeError("Invalid private session file")
            if os.name == "posix" and info.st_mode & 0o077:
                raise ProbeError("The session file must be private. Set its permissions to 600 before retrying.")
            try:
                value = json.load(file)
            except (ValueError, UnicodeError) as err:
                raise ProbeError("Invalid saved session; remove it and sign in again") from err
        if not isinstance(value, dict) or not isinstance(value.get("login_device_id"), str):
            raise ProbeError("Invalid saved session; remove it and sign in again")
        return value

    def save(self, auth) -> None:
        tokens = auth.tokens
        if tokens is None or not tokens.access_token or not tokens.user_uuid:
            return
        data = {
            "version": 1,
            "login_device_id": auth.device_id,
            "tokens": {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "user_uuid": tokens.user_uuid,
                "expires_at": tokens.expires_at,
            },
        }
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".session-", dir=self.path.parent)
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(data, file, indent=2)
                file.write("\n")
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


def select_index(labels: list[str], prompt="Choose a camera") -> int:
    for index, label in enumerate(labels, 1):
        print(f"  {index}. {label}")
    if len(labels) == 1:
        return 0
    while True:
        value = input(f"{prompt} [1-{len(labels)}]: ").strip()
        if value.isdigit() and 1 <= int(value) <= len(labels):
            return int(value) - 1
        print("Enter one of the numbers above.")


async def login(auth) -> None:
    method = input("Sign in using [1] email/password or [2] phone/SMS OTP: ").strip()
    if method == "1":
        email = input("Qubo email: ").strip()
        password = getpass.getpass("Qubo password: ")
        await auth.login_with_email(email, password, device_attribute=LOGIN_NAME)
    elif method == "2":
        isd = input("Country calling code, including +: ").strip()
        phone = input("Phone number, without country code: ").strip()
        if not isd.startswith("+") or not isd[1:].isascii() or not isd[1:].isdigit() or not phone.isascii() or not phone.isdigit():
            raise ProbeError("Enter a +country code and digits-only phone number")
        challenge = await auth.request_phone_otp(phone, isd_code=isd, device_attribute=LOGIN_NAME)
        if not isinstance(challenge.get("uuid"), str):
            raise ProbeError("Qubo did not return a phone-login challenge")
        otp = getpass.getpass("SMS code: ").strip()
        profiles = await auth.get_phone_otp_profiles(phone, otp, isd_code=isd, session_uuid=challenge["uuid"], device_attribute=LOGIN_NAME)
        if not profiles:
            raise ProbeError("Qubo returned no account profiles")
        index = select_index([str(p.get("name") or p.get("email") or f"Account {i + 1}") for i, p in enumerate(profiles)], "Choose an account")
        auth.select_profile(profiles, profile_index=index)
        if auth.tokens is None or not auth.tokens.refresh_token:
            await auth.finalize_phone_login(profiles[index], device_attribute=LOGIN_NAME)
    else:
        raise ProbeError("Choose sign-in option 1 or 2")
    if auth.tokens is None or not auth.tokens.refresh_token:
        raise ProbeError("Qubo did not provide a renewable session")
    print("Signed in. Passwords and SMS codes are not saved.")


@asynccontextmanager
async def cloud(args):
    import aiohttp
    import certifi
    from qubopy import QuboAuth, QuboClient

    store = SessionFile(args.session)
    saved = store.load()
    context = ssl.create_default_context(cafile=certifi.where())
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=context), timeout=aiohttp.ClientTimeout(total=30)
    ) as session:
        auth = QuboAuth(device_id=saved.get("login_device_id") or str(uuid4()), session=session)
        client = QuboClient(auth, session=session)
        try:
            tokens = saved.get("tokens", {})
            if args.command == "login" or (args.command == "run" and not tokens):
                await login(auth)
            elif tokens.get("access_token") and tokens.get("user_uuid"):
                auth.set_tokens(**tokens)
            else:
                raise ProbeError("Sign in first: python standalone/probe.py login")
            store.save(auth)
            yield client
        finally:
            try:
                store.save(auth)
            finally:
                await client.close()


async def discover(client):
    from qubopy.devices.camera import QuboCamera

    devices = await client.get_all_devices()
    cameras = [
        dev if isinstance(dev, QuboCamera) else QuboCamera(dev.info, client, dev.shadow)
        for dev in devices if protocol().state.supported_model(dev.model)
    ]
    if not cameras:
        raise ProbeError("Cloud discovery returned no HCP01. Check the selected Qubo account and cloud connectivity.")
    return devices, cameras


def choose_camera(cameras, choice):
    if choice:
        matches = [dev for index, dev in enumerate(cameras, 1) if choice in (str(index), dev.device_id, dev.name)]
        if len(matches) != 1:
            raise ProbeError("--camera must match exactly one discovered index, UUID or name")
        return matches[0]
    return cameras[select_index([f"{dev.name} ({dev.model})" for dev in cameras])]


def state_report(device, state, identity: str | None) -> dict:
    core = protocol().state
    enabled = core.as_bool(state.get("cameraFunction", "state"))
    def scalar(value):
        return value if value is None or isinstance(value, (str, bool, int, float)) else None
    return {
        "model": device.model.strip(),
        "state_available": state.available,
        "camera_enabled": enabled,
        "privacy_on": None if enabled is None else not enabled,
        "recording_indicator": core.as_bool(state.get("recordingConfig", "LEDState")),
        "motion_tracking": core.as_bool(state.get("motionTracking", "enabled")),
        "night_vision": scalar(state.get("nightModeControl", "mpc_nightMode") or state.get("nightModeControl", "nightMode")),
        "image_rotation": scalar(state.get("videoRotation", "rotation")),
        "wifi_signal_dbm": core.number(state.get("wifiSettings", "signalStrength")),
        "sd_card_status": scalar(state.get("systemDiagnosis", "sdCardStatus")),
        "sd_available_raw": scalar(state.get("systemDiagnosis", "availableExternalStorage")),
        "sd_total_raw": scalar(state.get("systemDiagnosis", "totalExternalStorage")),
        "bindings": {"unit": bool(device.unit_id), "entity": bool(device.entity_id), "handle": bool(device.info.extra_data.get("handleName")), "paired_stream_identity": bool(identity)},
        "attributes": [{"service": service, "attribute": attribute, "has_options": bool(item.options)} for (service, attribute), item in sorted(state.attributes.items())],
    }


async def read_state(device, identity, report_path=None):
    state = protocol().state.parse_shadow(await device.refresh())
    report = state_report(device, state, identity)
    print(json.dumps(report, indent=2))
    if report_path:
        Path(report_path).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Sanitized report saved to {report_path}")
    return state


async def change_privacy(client, device, enabled):
    await protocol().api.async_write_attribute(client, device, "cameraFunction", "state", "disable" if enabled else "enable")
    print("Cloud accepted the privacy request. Reading reported state; verify it on the camera too.")
    await read_state(device, None)


async def move_camera(device, direction):
    state = protocol().state.parse_shadow(await device.refresh())
    if protocol().state.as_bool(state.get("cameraFunction", "state")) is not True:
        raise ProbeError("Confirm the camera is active and privacy is off before moving it")
    handle = device.info.extra_data.get("handleName")
    if not isinstance(handle, str) or not handle:
        raise ProbeError("Discovery did not provide the camera handleName")
    command = {"up": "moveUp", "down": "moveDown", "left": "moveLeft", "right": "moveRight"}[direction]
    await device.send_service_command("panTiltControl", command, handle_name=handle)
    print(f"Cloud accepted {command}; observe the camera to confirm movement.")


async def watch_events(client, device, seconds):
    tracker = protocol().state.DetectionTracker()
    deadline = asyncio.get_running_loop().time() + seconds
    print(f"Watching new motion/person events for {seconds}s. First poll seeds history; trigger a new event after it.")
    first = True
    while asyncio.get_running_loop().time() < deadline:
        records = await client.get_ooi_events(device.unit_id)
        for event in tracker.consume(records, device.device_id):
            print(json.dumps({"event": event.kind, "reported_at": event.reported_at.isoformat()}), flush=True)
        if first:
            print("History seeded. Waiting for new events...", flush=True)
            first = False
        await asyncio.sleep(max(0, min(5, deadline - asyncio.get_running_loop().time())))


class Preview:
    """One verified cloud decoder feeds video-only MJPEG over loopback HTTP."""

    def __init__(self, source: str):
        self.source = source
        self.token = secrets.token_urlsafe(24)
        self.condition = threading.Condition()
        self.frame: bytes | None = None
        self.sequence = 0
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.error: str | None = None
        self.frames_decoded = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/{self.token}/"
        self.http_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.decoder_thread = threading.Thread(target=self.decode, daemon=True)

    def handler(self):
        preview = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers.get("Host") != f"127.0.0.1:{preview.server.server_port}":
                    self.send_error(400)
                    return
                if self.path == f"/{preview.token}/":
                    html = f'<!doctype html><meta charset="utf-8"><title>Qubo HCP01 local preview</title><style>body{{background:#111;color:#eee;font:18px system-ui;text-align:center}}img{{max-width:95vw;max-height:80vh}}</style><h1>HCP01 local preview</h1><p>Live video only. Use Ctrl+C in the terminal to stop.</p><img src="/{preview.token}/frames" alt="Waiting for a frame">'.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
                    self.end_headers()
                    self.wfile.write(html)
                elif self.path == f"/{preview.token}/frames":
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    last = 0
                    try:
                        while not preview.stop.is_set():
                            with preview.condition:
                                preview.condition.wait_for(lambda: preview.sequence != last or preview.finished.is_set() or preview.stop.is_set(), timeout=1)
                                frame, sequence = preview.frame, preview.sequence
                            if frame is not None and sequence != last:
                                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                                self.wfile.flush()
                                last = sequence
                            if preview.finished.is_set():
                                break
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                else:
                    self.send_error(404)

        return Handler

    def decode(self):
        try:
            import av
            import certifi

            # Suppress libav's raw source-URL diagnostics; errors expose only type.
            av.logging.set_level(av.logging.PANIC)
            options = {"rtsp_transport": "tcp", "tls_verify": "1", "ca_file": certifi.where()}
            last = 0.0
            with av.open(self.source, mode="r", options=options, timeout=(15, 10)) as container:
                for frame in container.decode(video=0):
                    if self.stop.is_set():
                        break
                    now = time.monotonic()
                    if now - last < 0.2:
                        continue
                    buffer = io.BytesIO()
                    frame.to_image().save(buffer, format="JPEG", quality=75)
                    with self.condition:
                        self.frame = buffer.getvalue()
                        self.sequence += 1
                        self.frames_decoded += 1
                        self.condition.notify_all()
                    last = now
        except Exception as err:
            self.error = type(err).__name__
        finally:
            self.finished.set()
            with self.condition:
                self.condition.notify_all()

    def start(self):
        self.http_thread.start()
        self.decoder_thread.start()

    def close(self):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        if self.http_thread.is_alive():
            self.server.shutdown()
        self.server.server_close()
        if self.http_thread.is_alive():
            self.http_thread.join(timeout=3)
        if self.decoder_thread.is_alive():
            self.decoder_thread.join(timeout=15)


async def preview(device, identity, seconds, quality, open_browser=True, *, force_hevc=False, ffmpeg_bin="ffmpeg"):
    if importlib.util.find_spec("av") is None or importlib.util.find_spec("PIL") is None:
        raise ProbeError("Install standalone/requirements.txt to enable the browser preview")
    state = protocol().state.parse_shadow(await device.refresh())
    if protocol().state.as_bool(state.get("cameraFunction", "state")) is not True:
        raise ProbeError("Confirm the camera is active and privacy is off before previewing it")
    kwargs = {"quality": quality}
    if identity:
        kwargs["user_app_id"] = identity
    source = None
    viewer = None
    bridge = None
    try:
        from urllib.parse import urlsplit
        if force_hevc:
            binary = shutil.which(ffmpeg_bin)
            if binary is None:
                raise ProbeError("Force HEVC requires an FFmpeg executable. Install FFmpeg or pass --ffmpeg /path/to/ffmpeg.")
            async def get_source():
                return await device.start_stream(**kwargs)
            async def release_source(cloud_source):
                await device.stop_stream(app_session_id=getattr(cloud_source, "app_session_id", None), quality=quality, user_app_id=identity)
            bridge = protocol().media.HevcBridge(binary, get_source, release_source)
            source = await bridge.async_start()
        else:
            source = await device.start_stream(**kwargs)
        parsed = urlsplit(str(source))
        if (bridge is None and parsed.scheme not in ("rtsp", "rtsps")) or not parsed.hostname:
            raise ProbeError("Qubo did not return a usable stream URL")
        viewer = Preview(str(source))
        viewer.start()
        print(f"Open {viewer.url}\nPreview ends after {seconds}s, or press Ctrl+C. The cloud URL is kept private.", flush=True)
        if open_browser:
            await asyncio.to_thread(webbrowser.open, viewer.url)
        deadline = asyncio.get_running_loop().time() + seconds
        while not viewer.finished.is_set() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.2)
        if viewer.error:
            raise ProbeError(f"Video could not be decoded ({viewer.error}). Check camera connectivity and active cloud viewers.")
        print(f"Decoded {viewer.frames_decoded} preview frames.")
    finally:
        if viewer:
            await asyncio.to_thread(viewer.close)
        if bridge:
            await bridge.async_close()
        elif source is not None:
            await device.stop_stream(app_session_id=getattr(source, "app_session_id", None), quality=quality, user_app_id=identity)


def doctor():
    protocol()
    packages = {}
    for name in ("qubopy", "certifi", "av", "Pillow"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    print(json.dumps({"python": sys.version.split()[0], "packages": packages, "ffmpeg_available": shutil.which("ffmpeg") is not None, "home_assistant_required": False, "network_contacted": False}, indent=2))


async def run(args):
    if args.command == "doctor":
        doctor()
        return
    if args.command == "logout":
        args.session.unlink(missing_ok=True)
        print("Local session removed. Revoke the local-test login in Qubo's app to revoke its server session too.")
        return
    async with cloud(args) as client:
        if args.command == "login":
            return
        devices, cameras = await discover(client)
        if args.command == "devices":
            for index, device in enumerate(cameras, 1):
                print(f"{index}. {device.name} ({device.model})")
            return
        device = choose_camera(cameras, args.camera)
        identity = protocol().stream_identity.stream_user_app_id(devices, device)
        if args.command == "status":
            await read_state(device, identity, args.report)
        elif args.command == "privacy":
            await change_privacy(client, device, args.value == "on")
        elif args.command == "ptz":
            await move_camera(device, args.direction)
        elif args.command == "events":
            await watch_events(client, device, args.seconds)
        elif args.command == "preview":
            await preview(device, identity, args.seconds, args.quality, not args.no_browser, force_hevc=args.force_hevc, ffmpeg_bin=args.ffmpeg)
        else:
            await read_state(device, identity)
            while True:
                print("\n1 Status  2 Preview video (60s)  3 Watch events (60s)\n4 Privacy ON  5 Privacy OFF  6 Up  7 Down  8 Left  9 Right  0 Exit")
                choice = input("> ").strip()
                if choice == "0":
                    return
                try:
                    if choice == "1":
                        await read_state(device, identity)
                    elif choice == "2":
                        await preview(device, identity, 60, "high", force_hevc=getattr(args, "force_hevc", False), ffmpeg_bin=getattr(args, "ffmpeg", "ffmpeg"))
                    elif choice == "3":
                        await watch_events(client, device, 60)
                    elif choice in ("4", "5"):
                        await change_privacy(client, device, choice == "4")
                    elif choice in ("6", "7", "8", "9"):
                        await move_camera(device, {"6": "up", "7": "down", "8": "left", "9": "right"}[choice])
                except ProbeError as err:
                    print(str(err))


def duration(value):
    seconds = int(value)
    if not 1 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("Choose 1 to 3600 seconds")
    return seconds


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--session", type=Path, default=DEFAULT_SESSION, help="Private token file; default: standalone/.state/session.json")
    result.add_argument("--camera", help="Camera index, exact name or UUID")
    commands = result.add_subparsers(dest="command")
    run_parser = commands.add_parser("run")
    run_parser.add_argument("--force-hevc", action="store_true", help="Work around H.265 mislabeled H.264; requires FFmpeg")
    run_parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable path for --force-hevc")
    for name in ("login", "logout", "doctor", "devices"):
        commands.add_parser(name)
    status_parser = commands.add_parser("status")
    status_parser.add_argument("--report", type=Path, help="Write the sanitized state summary")
    commands.add_parser("privacy").add_argument("value", choices=("on", "off"))
    commands.add_parser("ptz").add_argument("direction", choices=("up", "down", "left", "right"))
    commands.add_parser("events").add_argument("--seconds", type=duration, default=60)
    preview_parser = commands.add_parser("preview")
    preview_parser.add_argument("--seconds", type=duration, default=60)
    preview_parser.add_argument("--quality", choices=("high", "low"), default="high")
    preview_parser.add_argument("--no-browser", action="store_true")
    preview_parser.add_argument("--force-hevc", action="store_true", help="Work around H.265 mislabeled H.264; requires FFmpeg")
    preview_parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable path for --force-hevc")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    args.command = args.command or "run"
    logging.getLogger("qubopy").setLevel(logging.CRITICAL)
    try:
        asyncio.run(run(args))
        return 0
    except KeyboardInterrupt:
        print("Stopped. Stream cleanup was requested.")
        return 130
    except (EOFError, ProbeError) as err:
        print(str(err) or "Input closed", file=sys.stderr)
        return 1
    except ModuleNotFoundError:
        print("Install the local test dependencies: python -m pip install -r standalone/requirements.txt", file=sys.stderr)
        return 1
    except Exception as err:
        # Vendor error messages can include response bodies or signed URLs.
        print(f"Request failed ({type(err).__name__}). Check login, connectivity and camera availability. No raw cloud response was printed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
