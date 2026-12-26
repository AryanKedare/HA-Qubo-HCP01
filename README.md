# Qubo HCP01 for Home Assistant

An original custom integration for the Qubo HCP01 Cam 360, based on the supplied Qubo 3.3.76 APK and matching ARM64 companion. This is a **beta implementation**, using **qubopy 0.3.6** for account/API operations. Version **0.5.0** plays live video and sound over the same route as the Qubo app, so it no longer depends on the cloud stream that fails with `ERR_STM_003`. Offline validation uses Home Assistant **2026.12.3**.

**Test without Home Assistant:** use the [standalone local tester](standalone/README.md). It provides a guided menu, normal email/OTP sign-in, a localhost video preview, state reports, privacy and PTZ commands, and detection polling.

## Install

The integration is in `custom_components/qubo_hcp01` at the repository root.

In Home Assistant's **Terminal & SSH** add-on, download and run the HCP01 installer:

```sh
curl -fsSLo /config/install-qubo-hcp01.sh https://raw.githubusercontent.com/AryanKedare/HA-Qubo-HCP01/master/install-hcp01.sh
sh /config/install-qubo-hcp01.sh
```

The installer stages the integration and backs up an existing folder under `/config/qubo_hcp01_backups/`. Restart Home Assistant after installation, then add **Qubo HCP01** in **Settings → Devices & services**. Re-run the same commands to update.

For Container/Core with a different config mount, pass its absolute path: `sh install-qubo-hcp01.sh /path/to/ha/config`. To install from a reviewed local checkout, set `QUBO_SOURCE_DIR=/path/to/HA-Qubo-HCP01`. `QUBO_REF` can select an explicit Git ref; it defaults to `master`.

For manual installation:

1. Copy the `custom_components/qubo_hcp01` folder into your Home Assistant configuration directory. The resulting path should be `/config/custom_components/qubo_hcp01/manifest.json` on Home Assistant OS.
2. Restart Home Assistant.
3. Open **Settings → Devices & services → Add integration → Qubo HCP01**.
4. Choose email/password or phone/SMS OTP sign-in, then select your HCP01 cameras. SMS is requested only after you submit your number in the phone flow.
5. Open the camera entity to view video. The integration uses Home Assistant's Stream integration for video and thumbnails.

Home Assistant manages `qubopy==0.3.6`, `paho-mqtt>=2.1.0`, `go2rtc-client>=0.4.0` and the FFmpeg/Stream/Media source dependencies. No separate MQTT broker is required. The optional relay client does not install a camera speaker backend.

Check [VALIDATION.md](VALIDATION.md) for the exact Home Assistant versions exercised.

## H.265 / HEVC video

[qubopy PR #6](https://github.com/selvakk2k/qubopy/pull/6) reports HCP01 Cam360 3MP video being labeled H.264 by the cloud relay even though its payload is H.265. This can produce audio with a blank picture. The PR was open when reviewed, and changes only the upstream CLI.

In **Settings → Devices & services → Qubo HCP01 → Configure**, enable **Force H.265/HEVC** for an affected camera. The default stays off. The integration applies the PR's input `-c:v hevc` and output `-copyinkf` options through HA's configured FFmpeg binary and feeds a correctly labeled MPEG-TS stream to HA. It obtains a fresh cloud session on reconnection and releases the previous lease.

The loopback bridge fans out one FFmpeg process and one authenticated cloud session to concurrent Home Assistant/go2rtc viewers rather than returning HTTP 409 for a second viewer. A slow viewer is disconnected instead of blocking other viewers. This does not register a new go2rtc RTSP stream name; if go2rtc reports RTSP `DESCRIBE 404`, verify its stream alias separately.

**Apple Home / HomeKit Bridge:** For the original HEVC output, leave HomeKit's **Cameras that support native H.264 streams** option unchecked so HomeKit transcodes it. Version **0.3.5** adds a **Video output** menu in Qubo's options: **Original HEVC**, **Efficient software H.264 (1080p/15 FPS)**, or experimental **Pi 4 hardware H.264**. A newly selected H.264 encoder must pass a synthetic encode/decode and late-keyframe test before saving. Select the camera on HomeKit's native H.264 screen only after an H.264 output saves successfully. Existing pairing can be retained; YAML changes are unnecessary. See the [output setup and reversal steps](FEATURES.md#optional-h264-output-for-apple-home), including the frame-rate and source-detail tradeoffs. Hardware failures now report specific reasons; efficient software output provides an option when the Pi encoder is unavailable. CPU improvement and live quality still require testing.

This workaround preserves HEVC video and source audio; playback requires an HEVC-capable viewing client. Core installations need a working configured FFmpeg executable. The integration continues to pin the released `qubopy==0.3.6`; the unmerged CLI flag is not assumed to be available in that release.

## PTZ, person alerts and iCloud recording

Version **0.5.0** connects to the camera the way the Qubo app does and falls back to the cloud stream if that fails. It works when the camera is on another network, carries the camera's sound, and needs no setup. Choose the route under **Configure → Video connection**. Force H.265 is not needed on this route, except to unlock the H.264 outputs. Status reads are also repeated when Qubo's server fails at random. [Findings and limits](evidence/app-video-route-0.5.0.md).

Version **0.4.8** also closes streams with the request the Qubo app uses, because Qubo accepted the 0.4.7 cleanup without freeing the camera's limit. Diagnostics now summarize who Qubo counts as viewers. [Findings and limits](evidence/stream-release-0.4.8.md).

Version **0.4.7** addresses live video stopping with `ERR_STM_003`, which means the camera's stream limit is reached. The integration now closes the sessions it opened when HA stops, reloads or enables privacy, clears its own leftovers when the limit is hit, and retries once. This replaces the identity cooldown from 0.4.6. [Findings and limits](evidence/stream-limit-0.4.7.md).

Version **0.4.6** temporarily sets aside a registered identity rejected with HTTP 400 / ERR_STM_003, so the next normal viewing attempt can use the other discovered same-unit choice. If all registered choices are rejected, cloud calls pause until the cooldown expires. Only an accepted source choice is remembered. Diagnostics add candidate-attempt/cooldown counts and a closed-vocabulary technical error summary with private values removed. [Upstream commit review and remaining test](evidence/upstream-stream-commits-0.4.6.md).

Version **0.4.5** adds **Settings → Devices & services → Qubo HCP01 → existing account entry's ⋮ → Reconfigure** for email/password or phone/SMS sign-in. Use the same Qubo account; cameras, options and remembered stream choices are retained. Update and restart HA first so the new action is registered. Setup authentication failures also explicitly start HA's reauthentication flow. See [sign-in instructions](FEATURES.md#sign-in-again).

Version **0.4.4** selects a stable registered app from the camera's own unit instead of discarding all choices when several exist. A successful source acquisition remembers that choice for later discovery, and session cleanup retains the exact identity used when opening it. ERR_STM_003 triggers bounded discovery refresh for the next viewing attempt. The direct MJPEG fallback now obtains an image from HA's shared stream instead of raising `NotImplementedError`. See [the findings](evidence/stream-identity-0.4.4.md).

Version **0.4.3** limits repeated video-source attempts with a shared 5–60 second backoff and exposes the failing phase, HTTP status and fixed stream-manager code when available. It releases a newly minted session if its returned URL is unusable, and keeps camera controls available after media failure when reported device state remains valid. It also corrects the stale diagnostics version label. See [stream troubleshooting](FEATURES.md#stream-failures) and [the log findings](evidence/stream-recovery-0.4.3.md).

Version **0.4.2** includes the app's integer `instanceId: 0` in privacy on/off requests. The earlier reconstruction missed this field after the native helper's on/off branch. The existing switch and camera power controls use the corrected request. See [the privacy evidence](evidence/privacy-0.4.2.md).

Version **0.4.1** repairs the event-history fallback for cameras whose MQTT connection carries stream/status traffic without detection events. It uses the app's native device/time-filtered history request, parses its service-event rows and delivers new events from the first successful poll. Polling alerts can take one configured interval (60 seconds by default); this does not add image recognition to HA. See [the request evidence](evidence/event-history-0.4.1.md).

Version **0.4.0** corrects the dashboard's device-setting request format, adds Person/Motion detection and Intruder alarm switches, enables supported Motion tracking and Restart controls, and shows the camera's Wi-Fi name. New detection clips save locally by default for **30 seconds**, with configurable duration and a per-camera switch. Record clip and Capture snapshot buttons save to HA's authenticated Media browser. Integration-owned clips and snapshots expire after **five days**; cleanup runs at startup and hourly. See [local recording setup](FEATURES.md#local-clips-and-snapshots).

Version **0.3.5** added efficient software H.264 output and specific encoder failure diagnostics. Version **0.3.4** added bounded clock-offset tolerance for live detections. Follow the [feature setup guide](FEATURES.md) for controls, alerts, Apple HomeKit Secure Video and the optional relay adapter. With only HA OS installed, HCP01 microphone talkback remains incomplete: a verified speaker backend is still required. Qubo's stored-video browser is not implemented.

## Included behavior

| Feature | Behavior |
| --- | --- |
| App video route | Default. Encrypted H.265 video and AAC sound directly from the camera or through Qubo's relay, without re-encoding. Kept for 20 seconds after the last viewer leaves. |
| Cloud video | Fallback. Authenticated RTSP/RTSPS source; thumbnails generated from the stream. Cached idle streams obtain a fresh URL; failed streams request a replacement with throttling. |
| Force HEVC | Optional workaround for H.265 mislabeled H.264. FFmpeg remuxes video and audio over a private loopback connection. |
| Video output | Original HEVC by default; optional shared 1080p/15 FPS H.264 using efficient software or Pi 4 hardware encoding. A newly selected encoder must pass its test. Select native H.264 in HomeKit only while an H.264 output is enabled. |
| Privacy | Inverted camera state: privacy on sends `disable`; off sends `enable`. |
| Recording indicator | Switch when the camera reports `recordingConfig.LEDState`. |
| Pan/tilt | Four directional buttons using the app's `moveUp/Down/Left/Right` commands; uses the app's final cloud command envelope and discovered unit/entity binding. |
| Motion/person detections | HA motion event entity from live authenticated TLS MQTT, with the native event-history poll as fallback. Startup history and duplicate events are suppressed. The person-alert blueprint supports a primary phone and multiple additional phones. |
| Night vision, rotation, recording triggers, Qubo notifications | Selectors appear only when explicit runtime enum options are present. Reported values can also appear as diagnostic sensors. |
| Person/Motion settings | Mutually exclusive camera trigger switches using the app's single reported mode; separate from HA notifications and local recording. |
| Motion tracking | Enabled by default when reported; writes the app's `true`/`false` values. Upgrades enable entities hidden by the integration, preserving user-disabled entities. |
| Intruder alarm | Reported `enable`/`disable` response setting. This arms the camera response; it does not sound the siren immediately. |
| Wi-Fi / SD card | Reported Wi-Fi name, signal, SD status and capacity values. Storage keeps its original value because its unit was not established. |
| Restart | Enabled diagnostic button using the cloud command and complete discovered binding; no camera handle required. |
| Record / Capture | Bounded local clip and snapshot buttons, plus automatic person/motion clips. Five-day expiry applies to both. |
| Optional microphone adapter | Native HA WebRTC signalling to one configured go2rtc source. Requires an independently working speaker backchannel; does not complete HCP01 talkback by itself. |
| Session renewal | Stores issued tokens and its own stable login-device ID; supports reauthentication. Passwords and OTPs are not stored. |

Entities depend on actual reported capabilities. Missing or invalid camera state is unavailable, rather than assumed active. A settings write is followed by a read; the UI continues to show reported device state. Cloud acceptance alone does not prove that the camera applied a setting.

Settings and sensors are added when their reported capabilities arrive, including after setup. Runtime enum metadata may not be included by your cloud/firmware, in which case those selectors remain absent. The four PTZ buttons no longer depend on a camera handle.

## Use in automations

Use the **Detection** event entity and inspect its `event_type` (`motion` or `person`). The `reported_at` attribute carries the camera event time interpreted by this adapter. These are events, not latched occupancy sensors. No automatic clear timer is invented.

Shadow and fallback-history polling defaults to **60 seconds**, configurable from 30 to 300 seconds. Live detections use Qubo's TLS monitor connection independently of that interval. Actual latency and event availability depend on the camera and broker. High/low stream quality is configurable.

## Remaining app parity

End-to-end HCP01 talkback, Qubo cloud/SD recording browsing/downloads, immediate siren/lullabies/text-to-speech, detection zones, detailed AI configuration, preset tours, account mode management, commissioning and Wi-Fi changes, firmware updates, subscriptions, SD formatting and device removal remain incomplete. See the [investigation and checklist](INVESTIGATION.md) for evidence and outstanding questions.

The **ONVIF Info** row in the APK does not establish that your HCP01 exposes an ONVIF/RTSP server. The app's P2P video route is used from 0.5.0; controls still go through Qubo's cloud.

## Verify on your camera

Start with discovery and live viewing, then test privacy, indicator and directional PTZ while observing the camera. Test motion/person events with a new event after the integration has polled once. Verify the app shows the same settings after each write.

For troubleshooting, download the integration's **diagnostics** from Home Assistant's integration menu. Its diagnostics contain model names and attribute names/availability, with no raw cloud response, account identifiers, tokens, Wi-Fi credentials or stream URLs. Share that output and the exact HA/firmware versions to close the remaining runtime gaps. Avoid sharing raw API responses or unredacted debug logs.

## Source and research

The integration source and offline tests are included. [INVESTIGATION.md](INVESTIGATION.md) distinguishes shipped-artifact observations, library behavior, design choices and unknowns. The `evidence` directory preserves the supporting records. No device, account or cloud endpoint was contacted during APK analysis or offline tests.

The cloud client is [qubopy](https://github.com/selvakk2k/qubopy), MIT licensed. Its alpha status and undocumented cloud interfaces mean vendor changes may require updates. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
