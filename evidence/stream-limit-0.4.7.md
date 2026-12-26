# Stream limit and unreleased sessions, 0.4.7

## Owner evidence

The 0.4.6 diagnostics and log show working sign-in, polling and event history, with every live start refused: HTTP 400 / `ERR_STM_003`, restricted summary "device stream limit [redacted]", both registered app IDs tried, no owned sessions. The go2rtc 404/502/503 lines follow from the bridge having no source.

## What the code means in the app (static analysis of 3.3.76)

- `libcore-rest.so` maps `ERR_STM_003` to status 5002 and `ERR_STM_015` to 5010.
- `RecordingCameraActivity.Qa` and `RecapAiEventActivity.cc` handle 5002 and 5010 in the same branch. In the former it shows `txt_limit_reached`, "Video Limit reached".
- `ERR_STM_002` maps to 5001. The live start `i6.m5.f0` then stops streaming, clears all sessions and starts again.
- The cleanup is `DELETE /stream-manager/api/v2/.../device/{camera}` with `appSessionId=` empty, `type=low` and the app's `userAppID`.

Versions 0.4.4 to 0.4.6 read `ERR_STM_003` as a rejected app identity. That was wrong: changing identity cannot free a limit that belongs to the camera, and the 0.4.6 cooldown only paused attempts.

## How the integration left sessions open

| Path | Evidence |
| --- | --- |
| Closing the bridge (reload, update, privacy) with a viewer connected waited for that viewer before stopping the producer, so the release was never reached | Reproduced: the new regression test times out on 0.4.6 |
| HA stop/restart does not unload config entries, and nothing listened for the stop event | HA 2026.12.3 source |
| A failed release, or one that took over five seconds, was dropped without another try | Source |
| A start cancelled or timed out before Qubo answered lost its session ID | Source; ordinary viewer departure did not trigger it in simulation |

Which of these filled this camera's slots is not known.

## Change

- The bridge ends viewers and releases the session before waiting for connections to close.
- HA stop closes viewers and releases sessions.
- A start always completes in the background, so its session can be released. Failed releases are tried again before the next start. `ERR_STM_005` (already closed) counts as released.
- On 002, 003 or 015 the integration clears sessions for its own IDs, waits two seconds and retries once, at most every 120 seconds.
- Identity rotation and its cooldown are removed.

The cleanup IDs end in the camera ID. The app's own stream ID is read from its `deviceUUID` setting without that suffix, so a phone's live view should not be affected.

## Limits

Update: on the owner's camera Qubo accepted this cleanup but the limit remained. See [0.4.8](stream-release-0.4.8.md).

No request was sent to Qubo and no camera was tested. That an empty session ID closes every session of an app ID is inferred from the app's use of it. Slots held by phones or other viewers are not freed. If the redacted word turns out to describe a quota rather than concurrent viewers, cleanup will not help; 0.4.7 recognizes more words in `last_error.summary` to show this.
