# Camera controls, local clips, alerts and Apple Home

Update with `install-hcp01.sh` from the `master` branch and restart Home Assistant. Existing Qubo HCP01 entries keep their account and selected cameras. This update is version **0.5.0**, validated offline against HA **2026.12.3**.

## Sign in again

After updating to 0.4.5 and restarting HA, open **Settings → Devices & services → Qubo HCP01**, then the **⋮ menu beside the existing account entry → Reconfigure**. Choose Email and password or Phone and SMS code and sign in to the same account. Opening the menu sends no SMS; a phone sign-in requests a code only when you submit the phone form. HA updates and reloads the existing entry after successful sign-in, preserving cameras, video options and remembered stream choices. Passwords and SMS codes are not saved.

Authentication failures during token restoration, discovery or the first state refresh now explicitly start HA's reauthentication flow. The direct Reconfigure action is available when you need to renew sign-in yourself. [Implementation and cold-start regression](evidence/manual-signin-0.4.5.md).

## Video connection

From 0.5.0 the camera opens over the Qubo app's own route, with sound, and falls back to the cloud stream. **Configure → Video connection** can limit it to one of them. In diagnostics, `stream.route` shows which was used, `stream.app_route` its last result, and `stream.app_connection` live packet counts.

If `stream.app_route.last_error` is `viewer_limit`, too many app sessions were open or recently closed. Wait half a minute, or close live view on other phones. `no_connection` means the camera did not answer; `no_video` means it answered but sent nothing playable. [Findings and limits](evidence/app-video-route-0.5.0.md).

## Stream failures

`ERR_STM_003` means the camera's stream limit is reached; the Qubo app shows "Video Limit reached" for it. Version 0.4.7 closes sessions the integration left open and tries once more, at most every two minutes. It also releases streams when HA stops, reloads or turns privacy on. Earlier versions misread this code as a rejected app identity. [Evidence and limits](evidence/stream-limit-0.4.7.md).

If `stream.status` stays `stream_limit_reached`, close live view in the Qubo app and on every other phone, tablet or TV, then open the camera in HA again. `stream.stale_cleanup` counts cleanup requests that Qubo accepted, that found nothing open and that failed. Acceptance alone does not mean a slot was freed; `recovered` shows whether the second start worked. From 0.4.8, `stream.viewers` summarizes who Qubo counts before and after cleanup, without IDs, and streams are also closed with the app's own request. [Findings](evidence/stream-release-0.4.8.md). `stream.unreleased_session_count` counts sessions still waiting to be closed.

`stream.last_error.summary` keeps only a fixed vocabulary of technical words from the backend message, with other values replaced by `[redacted]`. `stream.identity` reports the registered-app count and selection source, without IDs. The integration prefers a previously successful app, then this login's app if registered, then a stable choice from the camera's own unit.

If Apple Home and HA both lose video while Qubo still works, update/restart HA and try opening the camera once. Leave the Qubo app's live view closed during this comparison. Allow up to 60 seconds between new attempts after repeated failures. Existing HomeKit pairing can be retained.

Download Qubo integration diagnostics after the attempt and inspect `data.cameras[0].stream`. This includes the cloud-start status, attempt count, numeric HTTP status, fixed `ERR_STM_` code when available and a restricted technical summary; the bridge reports source/producer failure, process exit code and retry countdown. No raw error body, source URL, session identifier or credentials are included. A missing HTTP code can mean a transport/timeout failure or an unusable successful response; it does not prove a server rejection. A ready cloud source with `producer_empty` points to failure after source acquisition.

Local relay 404/502 errors may be consequences of an unavailable upstream. They do not establish that Qubo returned HTTP 404. See [the observed log sequence](evidence/stream-recovery-0.4.3.md). The upstream status/code and registered-app candidate count distinguish a missing pairing from later producer failure. Live cloud acceptance still requires a camera test.

## Privacy mode

Turn **Privacy mode** on to disable the camera, or off to enable it. Camera power actions use the same setting. Version 0.4.2 restores the integer `instanceId: 0` omitted from the earlier privacy request; the owner's 0.4.1 diagnostics reported HTTP 400 for this setting. Both directions now match the app's native request. After updating and restarting HA, test privacy on and off and confirm the camera's reported state. [Request evidence](evidence/privacy-0.4.2.md).

## Pan and tilt

Open **Settings → Devices & services → Qubo HCP01 → Devices → your camera**. The controls include **Pan left**, **Pan right**, **Pan tilt up** and **Pan tilt down**. Add these button entities to your dashboard to keep the controls beside the camera feed. Each press sends one movement request.

The buttons no longer depend on a discovered camera handle. They use the app's final `payload` and `topic` command envelope. They remain unavailable while privacy is on, state is unknown, or discovery lacks the camera's unit/entity binding. Movement still needs a hardware test; accepting a cloud command does not confirm the motor moved.

## Motion tracking

Motion tracking is enabled when the camera reports its setting. Upgrading clears the integration's old disabled default for this entity and Restart camera; entities you disabled yourself stay disabled. Turn on Motion tracking if you want the camera to follow movement. Tracking is separate from person/motion event delivery.

## Detection settings, alarm and restart

Person detection and Motion detection control the camera's single recording-trigger mode. Turning one on selects that mode and turns the other off when confirmed by the camera. Turning off an active mode selects `NoRecording`; turning off an already-off mode leaves the active mode unchanged. These controls appear when `recordingConfig.triggerEventType` is reported, even if the vendor omits its enum metadata.

Intruder alarm arms/disarms the camera's reported response setting; it does not immediately sound the siren. Restart camera sends the app's cloud reboot command without requiring a camera handle. Recording indicator and privacy retain their separate meanings. Wi-Fi name reads the camera's reported SSID; Wi-Fi credentials are never included in diagnostics.

Version 0.4.0 changes generic settings to the current dashboard's flat `/shadow/attribute` request and explicit setting values. After each write the UI continues to show reported camera state. If a setting is rejected, diagnostics include `last_control_error` with the operation, error class and HTTP status when available, without the response body. [Request evidence](evidence/app-controls-0.4.0.md) distinguishes the current caller from the older helper.

## Local clips and snapshots

New person/motion events automatically start a **30-second** clip by default. Change the length from **10–120 seconds** in Qubo's integration options, or turn off **Save detection clips** for an individual camera. Record clip saves a manual clip of the configured length. Capture snapshot saves an image. The camera must be available with privacy off. Recording and notification delivery are independent.

Open **Media → My media → qubo_hcp01** to browse the saved files. HA may label My media using your configured media folder name. Entry and camera subfolders use opaque identifiers, and filenames include UTC time. Last saved clip and Last saved snapshot sensors expose the corresponding `media_content_id` for automations. Media stays behind HA's authenticated media service; nothing is placed in `/config/www`.

Clips copy the video from the existing shared producer and encode audio to AAC. Recording does not open a second cloud lease or video encoder. The selected video-output mode still determines whether the shared producer itself encodes H.264. HEVC clips need an HEVC-capable player. Recording starts after detection delivery and stream startup; there is no prebuffer. Further events during an active clip do not extend it or create overlapping clips.

Clips and snapshots **older than five days** are removed at startup and by hourly cleanup. This applies only to files registered in this integration's private media library. Other HA media and backups are untouched. Files remain on disk while HA is stopped and are pruned on the next startup. Clips are bounded to 256 MiB; storage must retain at least 256 MiB free, with additional file-count limits. A full or invalid library stops new saves and exposes a fixed Local media status rather than deleting unrelated files. Local storage is under the configured HA media directory, normally `/media/qubo_hcp01` on HA OS.

## Person notifications

Enable Person detection for the camera in HA or the Qubo app. The integration opens an authenticated TLS connection to Qubo's monitor broker for live `recordingControl/stateChanged` events. It uses the existing Qubo account and a separate randomized MQTT client identifier. Home Assistant's local MQTT integration is not required.

Import [the person notification blueprint](https://github.com/AryanKedare/HA-Qubo-HCP01/blob/master/blueprints/automation/qubo_hcp01/person_notification.yaml) at **Settings → Automations & scenes → Blueprints → Import blueprint**. Create an automation from it, choose the camera's **Detection** event entity and a **Primary phone**, then select everyone else under **Additional phones**. Each phone must be registered with this HA server through the Home Assistant Companion app, with notification permission enabled. Save the automation and keep it enabled. The default alert cooldown is 30 seconds for the automation; duplicate phone selections receive one attempt per alert. A phone that fails does not stop attempts to the remaining phones.

For an existing imported blueprint, use its **⋮ → Re-import blueprint** menu, then edit the existing automation to add phones. The old primary-phone selection is retained. This is a blueprint update; reinstalling or restarting the Qubo integration is unnecessary. After saving, use **Run actions** to test all selected phones without waiting for a detection. The blueprint requires Home Assistant 2026.12.3 or newer. Additional phones use their mobile-app notification entities, which must be enabled.

The blueprint uses HA's [Event received trigger](https://www.home-assistant.io/triggers/event.received/) with event type `person`. Motion-only events do not send person alerts. Historical startup events, duplicate events and invalid timestamps are suppressed. Live messages must carry a timestamp newer than this listener's startup. Version 0.3.4 accepts a camera/broker clock lead of up to two minutes, normalizes delivery time to receipt time, and retains the original event identity for deduplication. Larger future offsets are still rejected. `last_detection_clock_offset_seconds` reports the measured signed offset (positive means ahead) without exporting the timestamp; check camera/HA clock synchronization if this is large. An accepted adjusted event reports `received_clock_adjusted`.

The event-history poll runs as a fallback even when MQTT is connected. Version 0.4.1 replaces the failing OOI call with the dashboard's native `/event-history` request, including the selected camera's binding and millisecond time bounds. It decodes the native service-event rows and accepts fresh events from the first successful poll, while rejecting pre-startup history and duplicates. If the broker supplies no recording events, a person alert can arrive after the next poll (60 seconds by default, configurable from 30–300). Clips start when HA receives the event; polling has no prebuffer and can miss the person's earlier activity. [Request and response evidence](evidence/event-history-0.4.1.md). Detection diagnostics show connection status, counters for monitor events and selected-camera events, bounded service/event labels and timestamp-presence flags. Parameter values, device/account identifiers, stream URLs and raw payloads are excluded. Counters represent SDK-normalized events; one MQTT packet can yield several events. The original `events_received` counter counts only matching recordingControl messages; it is not a total MQTT packet count. `event_history_status` distinguishes a poll that has not run from a successful poll or an error class. Version 0.4.1 adds `event_history_http_status` (numeric failure status when available), `event_history_records` (last successful response size, or null on failure), and `event_history_events_emitted` (accepted events during this entry's lifetime). If Qubo reports a fresh person but HA stays Unknown, trigger one new detection and download diagnostics again. A connected broker alone does not establish that the camera emits compatible detection events. Broker reachability, firmware event output and phone notification delivery still require testing with your camera.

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

**HCP01 talkback is not complete with HA OS alone.** The APK has separate audio-call setup/teardown and PCM/AAC publication paths. The current cloud viewing bridge receives camera audio and cannot deliver microphone audio to its speaker. [Publisher evidence](evidence/audio-publisher-2026-12-23.md) records the remaining session-contract questions.

An optional native HA microphone adapter is included for an **existing, independently verified go2rtc speaker/backchannel source**. This only supplies HA-to-relay signalling. Installing go2rtc does not supply an HCP01 speaker backend, and the integration does not install or run the supplied reference project's companion. No reference-project implementation was copied.

If you already have such a source, enter the relay's root HTTP(S) URL, registered stream name and one selected camera in Qubo's options. The API must be reachable from HA Core; credential-bearing URLs are rejected and API authentication is not configured by this version. Use a trusted private-network endpoint. The setup checks server/name availability, not speaker compatibility. Enable the microphone option only after the source's return audio works independently. Leave the URL empty for the default cloud/HLS camera. Relay mode replaces the selected camera's frontend viewer with WebRTC; an unavailable relay has no automatic HLS fallback. Cloud viewing remains the default for other cameras.

Enable HA's **Settings → System → Labs → Two-way audio** preview for the native microphone button. Browser microphone access requires trusted HTTPS. Current HA Companion apps also support their documented local-HTTP exceptions. See HA's [two-way audio guide](https://www.home-assistant.io/integrations/camera/#two-way-audio) and [camera entity API](https://contributors.home-assistant.io/core/entities/camera/#two-way-audio). Relay sessions close on privacy actions and entity/entry unload; the HA-owned HTTP session remains open.

The APK's normal recording metadata and playback request paths have been identified, but their complete playback contract remains unverified. Qubo cloud/SD recording browsing and downloads are not implemented. HA's new local clips above are separate from those recordings. See [the feature evidence](evidence/features-2026-12-23.md).
