# Test your HCP01 locally, without Home Assistant

This command-line test tool signs in normally to Qubo, discovers HCP01 cameras and lets you test their cloud state, privacy, directional PTZ, motion/person events and video. Python **3.12 or newer** is required. PyAV handles the default preview. The optional Force HEVC workaround also needs an FFmpeg executable.

## Quick start

From `experiments/hcp01` in the repository, or the root of the local-test ZIP:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r standalone/requirements.txt
.venv/bin/python standalone/probe.py run
```

On Windows, use `.venv\Scripts\python.exe` instead of `.venv/bin/python`.

Choose email/password or phone/SMS OTP sign-in, choose your HCP01, and use the numbered menu. Login and reading state happen first. Privacy changes, motor movements and streaming happen only when you choose those menu actions.

The video action opens a local browser preview for 60 seconds. It binds only to `127.0.0.1`, keeps the signed cloud URL inside the Python process and displays video as MJPEG. It has **no audio or talkback**. Close other live Qubo players before testing this single cloud source. Press Ctrl+C in the terminal to stop.

This uses Qubo's cloud, so the computer and camera need Internet access. A user has reported the standalone tester working; per-feature results and the HEVC workaround still need hardware verification.

## Mislabeled H.265 / HEVC streams

For an HCP01 3MP with a blank picture or audio-only cloud stream, use the workaround described in [qubopy PR #6](https://github.com/selvakk2k/qubopy/pull/6). Install FFmpeg separately, then run:

```sh
.venv/bin/python standalone/probe.py preview --force-hevc --seconds 60
```

Use `--ffmpeg /path/to/ffmpeg` for a custom binary. The interactive menu also accepts `run --force-hevc`. The normal preview command is unchanged. The local browser preview remains video-only; the bridge preserves the source's audio for HA consumers.

## Individual checks

```sh
# Offline dependency check; no account or network request
.venv/bin/python standalone/probe.py doctor

# Sign in and keep a renewable local session
.venv/bin/python standalone/probe.py login
.venv/bin/python standalone/probe.py devices

# Read status and optionally save a sanitized report
.venv/bin/python standalone/probe.py status --report local-report.json

# Browser video preview, low quality, for 30 seconds
.venv/bin/python standalone/probe.py preview --quality low --seconds 30

# Observe new detections after the initial history poll
.venv/bin/python standalone/probe.py events --seconds 60

# These commands change the real camera
.venv/bin/python standalone/probe.py privacy on
.venv/bin/python standalone/probe.py privacy off
.venv/bin/python standalone/probe.py ptz left
```

If you have more than one camera, put `--camera 1` (or its exact name) before the command: `python standalone/probe.py --camera 1 status`.

The state/command code is loaded from the same four HA-independent protocol files used by the integration. No Home Assistant module is imported. Keep the `standalone` and `custom_components` folders beside each other.

## Saved session and feedback

Tokens are stored in `standalone/.state/session.json`, with mode 600 on macOS/Linux. That directory is excluded from Git. Passwords and SMS codes are never stored. Remove the local file with `python standalone/probe.py logout`; revoke the **Qubo HCP01 local test** login in the Qubo app if you also want to revoke the server session.

You can share `local-report.json` and the observed results: login, state, preview, PTZ, privacy and a new detection. The report excludes account/device identifiers, tokens, Wi-Fi credentials and cloud media URLs. Do not share the private session file.
