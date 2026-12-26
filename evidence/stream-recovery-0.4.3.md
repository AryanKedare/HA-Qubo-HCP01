# HA and Apple Home stream failure, 0.4.3

## Owner evidence

The owner supplied a Home Assistant log spanning December 24–26, 2026. It contains 767 `HCP01 HEVC media producer failed (HomeAssistantError)` warnings beginning at approximately 02:31:58 on December 26. Routine reported-state polling continues to succeed. The local go2rtc RTSP relay then returns repeated 404/502 errors; these are not evidence of a cloud HTTP 404. The raw log and its private connection parameters are not included here.

The owner confirms that HA and Apple Home both fail while the Qubo app works, privacy is off, the failure was unrelated to privacy toggles, and reloading the Qubo integration did not restore either feed.

## Source findings

- The bridge obtains a cloud source before starting FFmpeg. The old warning collapses every `HomeAssistantError` into the same message, hiding the distinction between an API error and an unusable returned URL. The log therefore does not identify the upstream HTTP status or vendor error.
- After a failed producer, new local requests can immediately repeat source acquisition. HomeKit, go2rtc, snapshots and HA reconnects can generate repeated attempts. Existing fan-out serializes concurrent producers but had no failure backoff.
- The SDK's `start_stream` can return a `LiveStreamUrl` carrying a session ID even if its URL is empty/unusable. Previously the coordinator validated the URL before tracking that session, and the bridge never received it to release. This is a source-level cleanup gap; the supplied log does not prove it occurred on this camera.
- Camera entity availability depended on the failed HA media worker as well as reported device state. Keeping the device available when its reported state is valid allows controls and new viewing attempts during media recovery.

## Changes and remaining test

Version 0.4.3 adds a shared 5, 10, 20, 40, then 60 second retry delay after failures. Local attempts during that window receive 503 with Retry-After without another cloud start. Valid output resets the delay. New attempts after the delay obtain a fresh source through the existing authenticated API. Normal viewer cancellation remains separate from producer failure.

An unusable URL carrying a newly minted session now triggers best-effort cleanup of that exact session. No unknown or other viewer's session is selected for cleanup. Diagnostics expose only fixed status/error labels, attempt/session counts, numeric HTTP/process codes and an exact `ERR_STM_` plus three-digit code if present. Exception chaining from cloud start is suppressed to avoid forwarding a signed URL. The diagnostics version now matches the integration manifest.

These changes harden recovery and make the hidden failure diagnosable. They do not prove cloud acceptance or restore the owner's video in a development test. After updating, the owner must make one new live-view attempt and provide only `data.cameras[0].stream` if it still fails. No credentials, account access, live camera access, HomeKit pairing changes or protected-media analysis were used.
