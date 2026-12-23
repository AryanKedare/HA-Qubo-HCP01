# Offline validation

## Standalone local tester

The [local tester](standalone/README.md) passed **12 separate tests** in a fresh Python **3.14.0** environment with **Home Assistant absent**. These include actual PyAV decoding of a generated MPEG-4 fixture, JPEG conversion, loopback HTTP preview, private token-file permissions, sanitized reports, privacy/PTZ envelopes and stream cleanup on failure. A subprocess also blocks all HA imports while running `doctor`.

Reproduce without installing HA:

```sh
python -m pip install -r standalone/requirements.txt
python -m unittest discover -s standalone/tests -v
```

No Qubo account/camera was contacted by these tests. The browser preview is video-only. The Force HEVC wiring and command ordering are tested with mock subprocesses; the mislabeled HCP01 stream itself has not been retested on hardware.

## Home Assistant integration suite

Final suite: **149 tests passed** against **Home Assistant 2026.12.3**, using Python **3.14.2** and **qubopy 0.3.6**. The Home Assistant version was verified against current public PyPI metadata on 2026-12-22.

The test environment also used the release's Stream requirements: PyAV 19.0.2, NumPy 2.3.2 and PyTurboJPEG 1.8.3. Pytest was 9.2.0 and pytest-asyncio 1.5.0. The isolated local environment included HA's exact core dependencies except the unrelated Bluetooth package.

## Checked

- Actual HA config-flow, config-entry, coordinator, camera and event APIs import and operate at their tested boundaries.
- Email/password and phone/SMS OTP flows, profile selection, session finalization, same-account reauth, duplicate accounts and camera selection.
- Passwords/OTPs are not written into config entries; renewed tokens are persisted only when changed.
- Native-correlated privacy and generic-setting PUT paths/bodies, and the directional PTZ envelope.
- Missing values stay unknown, empty/malformed shadows remain unavailable, and a failed camera does not invalidate another camera's successful read.
- Runtime enum gating, late capability discovery without reload, privacy inversion, reported-state confirmation and bounded command allowlists.
- Event format, live MQTT retry/cancellation, device/unit filtering, stopped-recording exclusion, startup replay suppression, cross-transport deduplication and delivery while shadow reads fail.
- HA Camera initialization, stream-generated stills, cached-idle source refresh, failure renewal throttling and removal cleanup.
- Paired stream identity selection is restricted to one unambiguous discovered app identity in the camera's own unit.
- Real coordinator construction/shutdown; mocked cloud session teardown and HA shared-session ownership.
- Camera on/off delegates to privacy, stops its media consumer and keeps a disabled camera controllable.
- Notification blueprint and input substitution validated with HA's actual blueprint and Event received trigger schemas. Its phone message renders without a trigger for manual Run actions testing. Phone delivery requires user setup and was not exercised.
- Monitor telemetry diagnostics are bounded, do not manufacture detections from other services, and exclude payload values, raw messages and device/unit identifiers. History diagnostics retain error classes without response text.
- Repository-root install/upgrade and archive downloads: the default `master` ref, an explicitly selected ref, and both current and historical layouts.
- CI uses the HA pytest runtime for integration tests and checks the standalone tool separately without Home Assistant on Python 3.12 and 3.14.2.
- PR #6 codec-option ordering, loopback MPEG-TS delivery, shared concurrent consumers, bounded queues and serialized producer restarts, stalled-process termination and exact cloud-lease release.
- Installer initial install, upgrade backup, malformed source/domain rejection, failed-activation rollback, symlink rejection and Git archive layout.

## Not checked

No Qubo account, SMS, device, cloud API, emulator or live media stream was contacted. Network boundaries use synthetic responses. Tests do not establish current-cloud acceptance, firmware support, camera acknowledgements, codecs, concurrent players, event latency or full app parity.

The local macOS host lacks the optional native TurboJPEG accelerator. Camera imports can log a fallback message; no image-decoding or performance claim is made. The suite reports one upstream aiohttp inheritance deprecation warning. The MQTT runtime uses paho-mqtt 2.1.0, matching HA's MQTT dependency.

## Reproduce

Use Python 3.14.2 or newer in a fresh virtual environment:

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q
```

The repository's HCP01 workflow runs this suite from the repository root. The Validate workflow checks the installer and runs hassfest. Remote CI results are separate from the local results above.
