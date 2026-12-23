# PTZ, person alerts and iCloud recording

Update with `install-hcp01.sh` from the `master` branch and restart Home Assistant. Existing Qubo HCP01 entries keep their account and selected cameras. This update is version **0.3.3**.

## Pan and tilt

Open **Settings → Devices & services → Qubo HCP01 → Devices → your camera**. The controls include **Pan left**, **Pan right**, **Pan tilt up** and **Pan tilt down**. Add these button entities to your dashboard to keep the controls beside the camera feed. Each press sends one movement request.

The buttons no longer depend on a discovered camera handle. They use the app's final `payload` and `topic` command envelope. They remain unavailable while privacy is on, state is unknown, or discovery lacks the camera's unit/entity binding. Movement still needs a hardware test; accepting a cloud command does not confirm the motor moved.

## Motion tracking

The Motion tracking entity starts disabled. When the camera reports the setting, enable the entity in **Settings → Devices & services → Entities** (include disabled entities in the filter), then turn on the switch if you want the camera to follow movement. Motor tracking is not required for detection notifications.

## Person notifications

Enable person detection for the camera in the Qubo app. The integration now opens an authenticated TLS connection to Qubo's monitor broker for live `recordingControl/stateChanged` events. It uses the existing Qubo account and a separate randomized MQTT client identifier. Home Assistant's local MQTT integration is not required.

Import [the person notification blueprint](https://github.com/AryanKedare/HA-Qubo-HCP01/blob/master/blueprints/automation/qubo_hcp01/person_notification.yaml) at **Settings → Automations & scenes → Blueprints → Import blueprint**. Create an automation from it, choose the camera's **Detection** entity and your Home Assistant mobile app device, then save. The default alert cooldown is 30 seconds. After saving, use **Run actions** to test phone delivery. This test does not require the Detection entity to have received an event. Allow notifications for the Home Assistant app on your phone. The blueprint requires Home Assistant 2026.12.3 or newer.

The blueprint uses HA's [Event received trigger](https://www.home-assistant.io/triggers/event.received/) with event type `person`. Motion-only events do not send person alerts. Historical startup events, duplicate events and invalid timestamps are suppressed. Live messages must carry a timestamp newer than this listener's startup; check the camera's clock if diagnostics report rejected timestamps.

If the live connection fails, the existing authenticated event-history poll remains available as a fallback. Detection diagnostics show connection status, counters for monitor events and selected-camera events, bounded service/event labels and timestamp-presence flags. Parameter values, device/account identifiers, stream URLs and raw payloads are excluded. Counters represent SDK-normalized events; one MQTT packet can yield several events. The original `events_received` counter counts only matching recordingControl messages; it is not a total MQTT packet count. `event_history_status` distinguishes a poll that has not run from a successful poll or an error class. If Qubo reports a fresh person but HA stays Unknown, trigger one new detection and download diagnostics again. A connected broker alone does not establish that the camera emits compatible detection events. Broker reachability, firmware event output and phone notification delivery still require testing with your camera.

## Apple Home picture quality

Select **High** quality in the Qubo integration options. If Force HEVC is enabled, leave HomeKit's **Cameras that support native H.264 streams** unchecked. HomeKit must encode that HEVC source to H.264. On a Raspberry Pi, check CPU use while Apple Home is playing. Core advertises up to 1920×1080 at 30 FPS by default, while the Apple client negotiates the live stream settings. A clear HA view with a blurry Apple view therefore requires checking HomeKit transcoding and negotiated quality rather than assuming the cloud source is low resolution. See [HomeKit camera options](https://www.home-assistant.io/integrations/homekit/#configuration-variables).

## Apple iCloud / HomeKit Secure Video

Home Assistant 2026.12.3 includes [HomeKit Secure Video support](https://www.home-assistant.io/integrations/homekit/#homekit-secure-video). An Apple home hub and an iCloud+ plan are required. Setup and pairing happen in your own Home Assistant and Apple Home apps.

1. Add the Qubo camera to **HomeKit Bridge** in **accessory** mode, selecting that single camera entity.
2. In that HomeKit entry's options, choose **HomeKit Secure Video (H.264 recording)** as the camera mode.
3. Use the Qubo **Detection** event entity as the motion trigger. It has the motion device class and belongs to the camera's device, which enables HomeKit's automatic linking. If needed, set `linked_motion_sensor` to the actual `event.…_detection` entity in your HomeKit configuration.
4. For a camera using **Force H.265/HEVC**, leave **Cameras that support native H.264 streams** unchecked. HomeKit must encode the HEVC source to H.264; this requires sufficient CPU.
5. In Apple Home, enable **Stream & Allow Recording** for the camera and choose the desired recording activity filters.

Your shared-stream fixes are included: local HA and HomeKit readers share one FFmpeg process and cloud lease. Camera on/off actions now use the same reported privacy setting as the Qubo app. Turning the camera off stops its HA media consumer.

Apple's hub manages classification, recording and iCloud upload. This integration does not upload files using an Apple ID. Core's current HomeKit implementation has no prebuffer, so the first seconds of an event may be missing. Recording and playback have not been verified with your home hub.

## Talkback and Qubo recording playback

Live microphone talkback remains unsupported. The APK contains a separate authenticated audio-call setup/teardown path, but opening that session alone does not transmit microphone audio. The cloud RTSPS view and HEVC relay currently carry audio from the camera only. HA's two-way-audio capability is therefore not advertised. [A follow-up trace](evidence/audio-publisher-2026-12-23.md) found the native PCM/AAC publisher, but the complete audio session contract and HA microphone path remain unfinished.

The APK's normal recording metadata and playback request paths have also been identified, but timestamp formats and the complete playback contract remain unverified. Qubo's stored-video browser and downloads are not implemented. See [the feature evidence](evidence/features-2026-12-23.md) for what was established and what remains open.
