# PTZ, person alerts and iCloud recording

Update with `install-hcp01.sh` from the `master` branch and restart Home Assistant. Existing Qubo HCP01 entries keep their account and selected cameras. This update is version **0.3.5**.

## Pan and tilt

Open **Settings → Devices & services → Qubo HCP01 → Devices → your camera**. The controls include **Pan left**, **Pan right**, **Pan tilt up** and **Pan tilt down**. Add these button entities to your dashboard to keep the controls beside the camera feed. Each press sends one movement request.

The buttons no longer depend on a discovered camera handle. They use the app's final `payload` and `topic` command envelope. They remain unavailable while privacy is on, state is unknown, or discovery lacks the camera's unit/entity binding. Movement still needs a hardware test; accepting a cloud command does not confirm the motor moved.

## Motion tracking

The Motion tracking entity starts disabled. When the camera reports the setting, enable the entity in **Settings → Devices & services → Entities** (include disabled entities in the filter), then turn on the switch if you want the camera to follow movement. Motor tracking is not required for detection notifications.

## Person notifications

Enable person detection for the camera in the Qubo app. The integration now opens an authenticated TLS connection to Qubo's monitor broker for live `recordingControl/stateChanged` events. It uses the existing Qubo account and a separate randomized MQTT client identifier. Home Assistant's local MQTT integration is not required.

Import [the person notification blueprint](https://github.com/AryanKedare/HA-Qubo-HCP01/blob/master/blueprints/automation/qubo_hcp01/person_notification.yaml) at **Settings → Automations & scenes → Blueprints → Import blueprint**. Create an automation from it, choose the camera's **Detection** entity and your Home Assistant mobile app device, then save. The default alert cooldown is 30 seconds. After saving, use **Run actions** to test phone delivery. This test does not require the Detection entity to have received an event. Allow notifications for the Home Assistant app on your phone. The blueprint requires Home Assistant 2026.12.3 or newer.

The blueprint uses HA's [Event received trigger](https://www.home-assistant.io/triggers/event.received/) with event type `person`. Motion-only events do not send person alerts. Historical startup events, duplicate events and invalid timestamps are suppressed. Live messages must carry a timestamp newer than this listener's startup. Version 0.3.4 accepts a camera/broker clock lead of up to two minutes, normalizes delivery time to receipt time, and retains the original event identity for deduplication. Larger future offsets are still rejected. `last_detection_clock_offset_seconds` reports the measured signed offset (positive means ahead) without exporting the timestamp; check camera/HA clock synchronization if this is large. An accepted adjusted event reports `received_clock_adjusted`.

If the live connection fails, the existing authenticated event-history poll remains available as a fallback. Detection diagnostics show connection status, counters for monitor events and selected-camera events, bounded service/event labels and timestamp-presence flags. Parameter values, device/account identifiers, stream URLs and raw payloads are excluded. Counters represent SDK-normalized events; one MQTT packet can yield several events. The original `events_received` counter counts only matching recordingControl messages; it is not a total MQTT packet count. `event_history_status` distinguishes a poll that has not run from a successful poll or an error class. If Qubo reports a fresh person but HA stays Unknown, trigger one new detection and download diagnostics again. A connected broker alone does not establish that the camera emits compatible detection events. Broker reachability, firmware event output and phone notification delivery still require testing with your camera.

## Apple Home picture quality

Select **High** quality in the Qubo integration options. If Force HEVC is enabled, leave HomeKit's **Cameras that support native H.264 streams** unchecked. HomeKit must encode that HEVC source to H.264. On a Raspberry Pi, check CPU use while Apple Home is playing. Core advertises up to 1920×1080 at 30 FPS by default, while the Apple client negotiates the live stream settings. A clear HA view with a blurry Apple view therefore requires checking HomeKit transcoding and negotiated quality rather than assuming the cloud source is low resolution. See [HomeKit camera options](https://www.home-assistant.io/integrations/homekit/#configuration-variables).

### Optional H.264 output for Apple Home

Version 0.3.5 replaces the experimental hardware checkbox with a **Video output** menu. **Original HEVC** remains the default. An existing enabled 0.3.4 hardware option is retained as Pi 4 output on upgrade.

1. Close the camera's live viewers. Open **Settings → Devices & services → Qubo HCP01 → Configure**.
2. Keep **High** quality and **Force H.265/HEVC** enabled. Under **Video output**, choose **Efficient software H.264 (1080p/15 FPS)**. This works without a V4L2 hardware encoder. Alternatively, a Pi 4 with an accessible hardware encoder can use **Pi 4 hardware H.264 (experimental)**.
3. Submit. A short synthetic black-video encode/decode test checks the newly selected encoder and later keyframe headers before saving. It does not open the camera. A failed test keeps the saved settings unchanged and shows a specific failure reason. Retry with software output if the hardware device is unavailable.
4. After the H.264 selection saves successfully, open **HomeKit Bridge → Configure** for the camera's accessory. On **Cameras that support native H.264 streams**, select this camera and complete the flow. Existing pairing can be retained; YAML changes are unnecessary.
5. Open Apple Home's live video and compare clarity and HA CPU usage. Hardware and software performance, the live camera stream and Apple Home/HKSV playback still require this test.

Both H.264 outputs share **1920×1080, 15 FPS**, at approximately **3 Mbps**, with a requested two-second GOP and preserved source audio. Input above 1080p is explicitly resized and other aspect ratios are padded. HA views and snapshots use this same output, so source detail above 1080p and source frame rates above 15 FPS are reduced. The cloud lease and encoder remain shared among local consumers. Native H.264 copy uses the fixed source bitrate, so a slow remote connection can still struggle.

Efficient software output uses `libx264` with the `superfast` preset, zero-latency tuning and two encoding threads. It avoids HomeKit's separate default software video encode when native H.264 is selected. HEVC decoding, scaling and software encoding still use CPU; no measured CPU-reduction claim is made for a Pi 4. Pi hardware output uses `h264_v4l2m2m`; the Pi 5 has no H.264 hardware encoder. See [Raspberry Pi's encoder comparison](https://pip-assets.raspberrypi.com/categories/685-app-notes-guides-whitepapers/documents/RP-010033-WP-1-H.264%20encoding%20performance%20on%20Raspberry%20Pi%205_series%20computers.pdf).

A failed test is available as `data.video_preflight` in downloaded diagnostics until reload/restart. It contains only the requested output, a fixed status label, numeric exit code and decoded frame count. FFmpeg stderr, paths, URLs and exception messages are excluded. Status labels distinguish `encoder_missing`, `device_unavailable`, `permission_denied`, `device_busy`, `memory_unavailable`, `filters_unavailable`, `timed_out` and video/keyframe validation failures. The 0.3.4 generic error alone does not establish which failure occurred. The test allows a few missing drain frames only if the remaining video contains a decodable later keyframe and the requested keyframe interval.

To revert, first unselect the camera on HomeKit's native H.264 screen, then choose **Original HEVC** in Qubo's output menu. Keep Force HEVC enabled for the original mislabeled source. Select native H.264 in HomeKit only while Qubo is serving an H.264 output.

## Apple iCloud / HomeKit Secure Video

Home Assistant 2026.12.3 includes [HomeKit Secure Video support](https://www.home-assistant.io/integrations/homekit/#homekit-secure-video). An Apple home hub and an iCloud+ plan are required. Setup and pairing happen in your own Home Assistant and Apple Home apps.

1. Add the Qubo camera to **HomeKit Bridge** in **accessory** mode, selecting that single camera entity.
2. In that HomeKit entry's options, choose **HomeKit Secure Video (H.264 recording)** as the camera mode.
3. Use the Qubo **Detection** event entity as the motion trigger. It has the motion device class and belongs to the camera's device, which enables HomeKit's automatic linking. If needed, set `linked_motion_sensor` to the actual `event.…_detection` entity in your HomeKit configuration.
4. For the original **Force H.265/HEVC** output, leave **Cameras that support native H.264 streams** unchecked. HomeKit must encode the HEVC source to H.264; this requires sufficient CPU. If either optional H.264 output is enabled, select the camera on that screen instead, as described above.
5. In Apple Home, enable **Stream & Allow Recording** for the camera and choose the desired recording activity filters.

Your shared-stream fixes are included: local HA and HomeKit readers share one FFmpeg process and cloud lease. Camera on/off actions now use the same reported privacy setting as the Qubo app. Turning the camera off stops its HA media consumer.

Apple's hub manages classification, recording and iCloud upload. This integration does not upload files using an Apple ID. Core's current HomeKit implementation has no prebuffer, so the first seconds of an event may be missing. Recording and playback have not been verified with your home hub.

## Talkback and Qubo recording playback

Live microphone talkback remains unsupported. The APK contains a separate authenticated audio-call setup/teardown path, but opening that session alone does not transmit microphone audio. The cloud RTSPS view and HEVC relay currently carry audio from the camera only. HA's two-way-audio capability is therefore not advertised. [A follow-up trace](evidence/audio-publisher-2026-12-23.md) found the native PCM/AAC publisher, but the complete audio session contract and HA microphone path remain unfinished.

The APK's normal recording metadata and playback request paths have also been identified, but timestamp formats and the complete playback contract remain unverified. Qubo's stored-video browser and downloads are not implemented. See [the feature evidence](evidence/features-2026-12-23.md) for what was established and what remains open.
