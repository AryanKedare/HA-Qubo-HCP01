# Registered stream identity and direct image fallback, 0.4.4

## Owner evidence

After the 0.4.3 update, stream diagnostics report `QuboCommandError`, HTTP 400, vendor code `ERR_STM_003`, five attempts, zero owned sessions and `has_paired_stream_identity: false`. The camera remains available and history polling succeeds. Earlier working diagnostics reported a paired identity. The owner confirms multiple app sessions in Qubo's Logged In Devices. These observations establish a cloud start rejection before FFmpeg runs; they do not establish an official general meaning for ERR_STM_003.

The accompanying log also contains a direct MJPEG request falling through HA's base `Camera.async_camera_image` / `camera_image` methods to `NotImplementedError`. The 0.4.3 retry sequence is working. Raw logs, app IDs, account identifiers and source URLs are not published.

## Source findings

The integration's former `stream_user_app_id` returned None unless exactly one `MobileApp_` or `Mobile App - ` identity appeared in the camera's unit. Thus adding another registered app could discard the existing working identity. SDK 0.3.6's direct camera call then supplies its own login-device ID, rather than a discovered paired app.

The upstream [client](https://github.com/selvakk2k/qubopy/blob/master/qubopy/client.py) retains that default resolver. Its [CLI](https://github.com/selvakk2k/qubopy/blob/master/qubopy/cli.py) instead selects a paired app before calling the camera API; the [README](https://github.com/selvakk2k/qubopy#readme) documents the registered mobile app requirement. The integration now handles multiple registered choices without silently discarding them. The diagnostic correlation supports this repair; physical cloud acceptance after the repair is not asserted.

## Implementation

- Discover only registered name-prefix identities in the selected camera's own unit. Prefer a remembered successful choice still present, then the current choice, then this login's ID if actually registered, then stable lexical order. No cross-unit fallback or fabricated discovered ID is introduced.
- Save the selected identity privately in config-entry data after a valid source response. Do not remember a rejected acquisition. Removed choices are not reused from storage.
- After HTTP 400 / ERR_STM_003, refresh normal account discovery at most once per minute, preserving the original failure and selecting for the next backoff-governed viewing attempt. This does not retry the same request under a succession of guessed IDs.
- Pin identity and quality to each minted session so a later discovery change cannot change its teardown parameters. Existing shared producer, authentication and TLS behavior are retained.
- Implement `async_camera_image` via HA's existing shared stream, bounded to ten seconds. Privacy/unavailable state or a failed stream returns no image. A JPEG fallback no longer invokes the base unimplemented method.

Diagnostics add only registered candidate count and fixed selection-source labels. No paired IDs or saved config-entry mapping is exposed. Source/unit tests and a local HTTP test of HA's inherited MJPEG handler verify these cases. No live camera, account or HomeKit pairing was accessed during development.
