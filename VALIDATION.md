# Offline validation

## App route from qubopy 0.4.0 (0.5.1)

The full local suite passed **400 integration tests** against HA 2026.12.3 and the released qubopy 0.4.0, on Python 3.14.0 (HA's declared minimum version check was bypassed); **13 HA-free standalone tests** also passed. The integration's own copy of the app route is gone. Its protocol tests now live in qubopy; the tests kept here play qubopy's stream through the local bridge, FFmpeg and HA's own stream engine.

New cases cover loading the video packages before a stream opens, clearing old packet counts after a failed attempt, and reporting an H.264 check that timed out as `timed_out` instead of `encoder_failed`. This version has not been run against a camera. [Findings and limits](evidence/app-video-route-0.5.0.md).

## Video and sound over the app's route (0.5.0)

The full local suite passed **423 integration tests** against HA 2026.12.3 on Python 3.14.0 (HA's declared minimum version check was bypassed); **13 HA-free standalone tests** also passed. New cases use a local fake cloud, relay and camera, and play both the original and software H.264 outputs in HA's own stream engine.

This version was also run against a real HCP01, outside an installed Home Assistant: 330 seconds of high quality video with sound to two viewers, the software H.264 output, and reopening after 3 seconds. Rewriting one setting with its existing value was accepted ten times out of ten. Pan/tilt, privacy and restart were not sent. The live video failed in HA's stream engine until its timing option was changed; that fix was tested with synthetic video. It then worked in an installed Home Assistant; no diagnostics were collected. [Findings and limits](evidence/app-video-route-0.5.0.md).

## Stream release through v1 and viewer report (0.4.8)

The full local suite passed **375 integration tests** against HA 2026.12.3 on Python 3.14.0 (HA's declared minimum version check was bypassed); **13 HA-free standalone tests** also passed. New cases cover both release versions, a removed app's saved ID and a viewer report without private values. No Qubo request was sent and no camera was tested. [Evidence and limits](evidence/stream-release-0.4.8.md).

## Stream limit recovery and session release (0.4.7)

The full local suite passed **371 integration tests** against HA 2026.12.3 on Python 3.14.0 (HA's declared minimum version check was bypassed), with one upstream HA/aiohttp deprecation warning; **13 HA-free standalone tests** also passed. The connected-viewer close test fails on 0.4.6 and passes on 0.4.7.

A local fake stream manager with a two-session limit was used through the real qubopy client. With two leftover sessions, 0.4.6 got no source and 0.4.7 recovered. With both slots held by other IDs, 0.4.7 left them open and reported the limit. The fake server's behavior is an assumption; no Qubo request was sent and no camera was tested. [Evidence and limits](evidence/stream-limit-0.4.7.md).

## Rejected registered-app failover and upstream review (0.4.6)

The full local suite passed **361 integration tests** against HA 2026.12.3, with one upstream HA/aiohttp deprecation warning; **13 HA-free standalone tests** also passed. New cases reject one discovered same-unit candidate, accept and remember the other, retain that successful choice for later starts, pause SDK calls while all candidates are on cooldown, retry after expiry, preserve unrelated/authentication error behavior and remove private values from a closed-vocabulary error summary.

The four requested upstream commits were checked against installed qubopy 0.3.6: same-unit CLI selection/structured SDK errors, CLI auto-reminting, per-camera IDs/matching teardown and fifteen-second stall handling are already present. HA uses its own shared producer rather than the CLI pipe loop. No library version change was needed.

A separate saved local CLI cache was inspected and normal renewal attempted. The server rejected its expired/invalid refresh token before any device or stream request. That cache was not changed; no camera media was read and no HA installation was modified. Current video restoration remains unverified. The owner's separate 0.4.5 HA diagnostics show successful cloud reads and two registered candidates, with stream start rejected before FFmpeg runs. [Evidence and limits](evidence/upstream-stream-commits-0.4.6.md).

## Manual sign-in and cold-start authentication recovery (0.4.5)

The full local suite passed **354 integration tests** against HA 2026.12.3, with one upstream HA/aiohttp deprecation warning; **13 HA-free standalone tests** also passed. Manual Reconfigure sign-in is tested through both email and phone flows, including same-account checks, preservation of camera selection/video options/remembered stream IDs, saved login-device identity, reload and absence of persisted passwords/OTP codes.

Cold-start regressions remove the integration's flow handler from HA's registry, trigger setup authentication failure at restore/discovery/first-refresh boundaries, and use HA's real ConfigEntry reauthentication helper to verify flow initialization and creation of a repair issue. Only registry/network/task boundaries are replaced. No actual account sign-in or SMS was performed.

## Multiple registered apps and MJPEG fallback (0.4.4)

The full local suite passed **347 integration tests** against HA 2026.12.3, with one upstream HA/aiohttp deprecation warning; **13 HA-free standalone tests** also passed. New cases cover stable selection with multiple same-unit apps, remembered/registered-login preference, exclusion of removed or other-unit choices, saving only a successful source choice, bounded discovery refresh after HTTP 400 / ERR_STM_003 and teardown using the original session identity. Image tests cover the shared-stream JPEG fallback, privacy/error handling and a loopback request through HA's inherited MJPEG handler without the former NotImplementedError/HTTP 500.

The owner supplied diagnostics showing ERR_STM_003 and no paired identity, and confirms multiple Qubo app sessions. This matches the former selection guard's loss of every candidate when more than one existed. The actual registered candidate count and restored video still need an owner test after updating. No live camera/account or HomeKit pairing was accessed by development tests.

## Stream recovery and diagnostics (0.4.3)

The full local suite passed **338 integration tests** against HA 2026.12.3, with one upstream HA/aiohttp deprecation warning; **13 HA-free standalone tests** also passed. New loopback tests verify that concurrent local retries make one cloud attempt, repeated failures back off at 5/10/20/40/60 seconds, and a fresh source succeeds after the deadline. They verify cancellation/lease cleanup and that signed source/error text is absent from bridge logs/diagnostics. Coordinator tests cover cleanup of only the newly minted unusable session, fixed HTTP/vendor-code diagnostics and the downloaded diagnostics version matching the manifest.

The owner's log shows 767 generic source failures while state polling continues; HA and Apple Home fail while Qubo still works, and reloading the integration did not restore video. These tests do not identify or resolve an unknown live cloud error. The owner must attempt live video after updating and provide `data.cameras[0].stream` if it still fails. No live camera/account or HomeKit pairing was accessed.

## Standalone local tester

The [local tester](standalone/README.md) passed **12 separate tests** in a fresh Python **3.14.0** environment with **Home Assistant absent**. These include actual PyAV decoding of a generated MPEG-4 fixture, JPEG conversion, loopback HTTP preview, private token-file permissions, sanitized reports, privacy/PTZ envelopes and stream cleanup on failure. A subprocess also blocks all HA imports while running `doctor`.

Reproduce without installing HA:

```sh
python -m pip install -r standalone/requirements.txt
python -m unittest discover -s standalone/tests -v
```

No Qubo account/camera was contacted by these tests. The browser preview is video-only. The Force HEVC wiring and command ordering are tested with mock subprocesses; the mislabeled HCP01 stream itself has not been retested on hardware.

## Home Assistant integration suite

Initial version 0.4.0 suite: **313 tests passed** against **Home Assistant 2026.12.3**, using Python **3.14.2** and **qubopy 0.3.6**. The Home Assistant version was verified against current public PyPI metadata on 2026-12-22. The separately installed relay dependency is go2rtc-client 0.4.0.

The test environment also used the release's Stream requirements: PyAV 19.0.2, NumPy 2.3.2 and PyTurboJPEG 1.8.3. Pytest was 9.2.0 and pytest-asyncio 1.5.0. The isolated local environment included HA's exact core dependencies except the unrelated Bluetooth package.

## Checked

- Current dashboard generic and privacy four-field `/shadow/attribute` writes (privacy corrected in 0.4.2), exact tracking/LED/alarm dialects, mutually exclusive Person/Motion modes, cloud reboot without a handle, and the Wi-Fi SSID field.
- Migration of integration-disabled tracking/restart entities without changing user-disabled entities. Control failures retain fixed error classes and HTTP status, with no response body in diagnostics.
- Local storage ownership, inode/symlink/hardlink/path guards, corrupt-index refusal, interrupted-save recovery, disk/file/count limits and five-day cleanup restricted to registered files (40 storage tests).
- Installer completeness checks reject packages missing the video constants, library, recorder or relay modules before touching the previous installation.
- Clip lifecycle, detection single-flight, per-camera switches, manual recording, privacy gates, cancellation/failed-output cleanup and authenticated media references. Real synthetic H.264 and HEVC MPEG-TS streams are copied by FFmpeg into playable MP4 files with AAC audio; no video encoder is used by the recorder.
- Optional relay URL/name validation, one selected camera, HA microphone capability gating, offer/answer/ICE ordering, bounded sessions/timeouts, shared HTTP-session ownership and cleanup (44 controller tests plus camera/options tests). Cloud/HLS camera classes do not declare native WebRTC.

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
- Live person events up to two minutes ahead are delivered once with their original identity and normalized delivery time. Larger future offsets, historical startup events and wrong-device messages remain rejected; only the signed clock difference is exported.
- Monitor telemetry diagnostics are bounded, do not manufacture detections from other services, and exclude payload values, raw messages and device/unit identifiers. History diagnostics retain error classes without response text.
- Repository-root install/upgrade and archive downloads: the default `master` ref, an explicitly selected ref, and both current and historical layouts.
- CI uses the HA pytest runtime for integration tests and checks the standalone tool separately without Home Assistant on Python 3.12 and 3.14.2.
- PR #6 codec-option ordering, loopback MPEG-TS delivery, shared concurrent consumers, bounded queues and serialized producer restarts, stalled-process termination and exact cloud-lease release.
- Original HEVC output remains the default. The video-output selector retains enabled 0.3.4 Pi settings and tests each newly selected H.264 backend. A rejected selection preserves saved options and exposes only fixed failure labels, exit codes and decoded frame counts.
- Efficient software H.264 uses the actual superfast/two-thread production arguments in a real synthetic 3MP-to-1080p FFmpeg test, with full-frame and independent later-keyframe decoding.
- Pi 4 output remains opt-in; option validation rejects unavailable hardware without saving, avoids probing an encoder already in use, and permits reverting without hardware access. Probe timeouts and cancellation kill and reap the synthetic-test subprocess.
- The synthetic preflight requests 35 H.264 frames and independently decodes a later keyframe to check headers. It permits 31–35 decoded frames only when the keyframe checks still pass, avoiding false rejection for a short encoder drain. A real FFmpeg synthetic 2304×1296 input is resized to 1920×1080 H.264 at 15 FPS; PyAV decodes all frames and can independently decode the second GOP with its repeated headers. The hardware-argument test substitutes `libx264` for the unavailable Pi encoder, keeping the production filters, GOP, bitstream filter and MPEG-TS arguments. The software-output test uses its actual encoder arguments. Test requirements include HA's ha-ffmpeg 3.2.2 and imageio-ffmpeg 0.6.0 as a portable test executable.
- Installer initial install, upgrade backup, malformed source/domain rejection, failed-activation rollback, symlink rejection and Git archive layout.

## Not checked

No Qubo account, SMS, device, cloud API, emulator or live media stream was contacted. Network boundaries use synthetic responses. Tests do not establish current-cloud acceptance, firmware support, camera acknowledgements, codecs, concurrent players, event latency or full app parity.

The owner separately reports working HA live viewing and person/motion events. This report does not validate the new 0.4.0 control requests or local saves on their camera. The HCP01 speaker backend, actual microphone audio and HA OS relay installation were not tested. Optional relay signalling is not end-to-end HCP01 talkback.

No Raspberry Pi hardware encoder is present on the macOS test host or GitHub runner. The Pi 4 V4L2 encoder, live picture quality, CPU improvement and Apple Home/HKSV playback remain unverified on hardware. Enabling the option runs its actual encode/decode test inside the user's HA Core container. HEVC decoding and scaling are still performed by FFmpeg and may use substantial CPU.

The local macOS host lacks the optional native TurboJPEG accelerator. Camera imports can log a fallback message; no image-decoding or performance claim is made. The suite reports one upstream aiohttp inheritance deprecation warning. The MQTT runtime uses paho-mqtt 2.1.0, matching HA's MQTT dependency.

The imageio-ffmpeg 0.6.0 Linux static executable (FFmpeg 7.0.2) crashed with SIGSEGV in both new HTTP-to-MP4 recording checks on the GitHub runner. Linux CI explicitly installs Ubuntu's FFmpeg and selects it with `QUBO_TEST_FFMPEG=/usr/bin/ffmpeg` for those full round trips; neither codec test is skipped. The macOS checks use imageio's executable. Production always uses HA's configured FFmpeg, with failed subprocess cleanup tested separately.

## Reproduce

Use Python 3.14.2 or newer in a fresh virtual environment:

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q
```

The repository's HCP01 workflow runs this suite from the repository root. The Validate workflow checks the installer and runs hassfest. Remote CI results are separate from the local results above.

## Multi-phone blueprint follow-up

Six notification blueprint checks passed locally against the same HA 2026.12.3 runtime. They cover manual actions with/without an entity name, the original single-phone saved input, multiple additional phones, duplicate suppression and continued attempts after either the primary or an additional phone fails. The fan-out cases run HA's actual script engine and service-target template renderer with fake outbound notification handlers. No real notification was sent. The update preserves the existing `phone` input and adds optional `additional_phones`; users re-import the blueprint and edit their automation without reinstalling the integration.

## Native event-history repair (0.4.1)

The full local HA suite passed **330 tests**, and the HA-free standalone suite passed **13 tests**. The history cases verify the exact native GET route/query, millisecond dates, response and binding guards, native service-event rows, fresh delivery from the first history poll, preserved old-event/duplicate suppression, and coordinator delivery to local recording when live MQTT supplies no detections. Failure diagnostics retain only error class and HTTP status. Standalone event watching now uses the same normal API helper, with a first-poll regression check.

At the 0.4.1 release, the owner's 0.4.0 diagnostics showed 761 selected monitor events containing only stream/status traffic, zero recording events, and a failed OOI fallback. The owner's subsequent 0.4.1 diagnostics now confirm `event_history_status: ok`, 15 emitted history events and a saved local clip. These are owner-provided observations; no account or camera was accessed by the development tests.

## Privacy request repair (0.4.2)

The full local HA suite passed **331 tests**, and the HA-free standalone suite passed **13 tests**. Privacy on and off now assert the native four-field PUT body, including integer `instanceId:0`; the standalone command tests both directions and reads the reported state after writing. Existing camera power, media shutdown, error sanitization and reauthentication tests also pass. One upstream HA/aiohttp deprecation warning remains.

The owner's 0.4.1 diagnostics show HTTP 400 for `cameraFunction/state`. [The corrected native trace](evidence/privacy-0.4.2.md) establishes the omitted integer field. The request correction has not been sent to their server or camera by these tests; the owner still needs to test privacy on and off after updating.
