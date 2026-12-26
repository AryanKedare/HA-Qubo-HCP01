# Upstream stream commit review and rejected-candidate handling, 0.4.6

## Requested commits

The four requested commits form the 0.3.3–0.3.6 stream changes already present in the integration's pinned qubopy 0.3.6. The installed source was checked for the matching resolver, CLI loop/stall argument, off-loop output and retained teardown identity.

| Commit | Change | Current use |
| --- | --- | --- |
| [5473923](https://github.com/selvakk2k/qubopy/commit/54739231b5aa23bd982bc02e4f6f1d6afcbef176) | Same-unit paired app selection and structured API error details | SDK errors are used by HA; the CLI selector is installed, while HA uses its own same-unit selector. |
| [34e043a](https://github.com/selvakk2k/qubopy/commit/34e043a1f560eb3afbc920cff2885166248ef247) | CLI `stream --pipe` retries and fresh sources after EOF | Installed CLI feature. HA runs its own shared producer and backoff rather than launching that CLI command. |
| [80ca04c](https://github.com/selvakk2k/qubopy/commit/80ca04c13a880e4ebfabe1d2a13c1ef86fa40d09) | Per-camera userAppID and matching teardown | Already in the SDK; HA's discovered identity has the camera suffix and its per-session binding is retained. |
| [7330786](https://github.com/selvakk2k/qubopy/commit/733078694ec5d9056a51601c509c5318688fe5fd) | Fifteen-second CLI stall detection and asynchronous pipe output | Installed CLI feature. HA's bridge also bounds reads; the current rejection occurs before FFmpeg starts. |

There is no dependency downgrade or version bump. The upstream test using ERR_STM_003 supplies a synthetic "Stream session rejected" message; it is not an authoritative general mapping of that vendor code.

## New owner evidence

The owner's 0.4.5 diagnostics show successful cloud reads, a paired identity with two candidates, six source attempts, zero owned stream sessions and HTTP 400 / ERR_STM_003. The selected app remains `discovered`; source acquisition has not succeeded. The newer log has working backoff and no former MJPEG NotImplementedError. Thus sign-in and discovery have recovered, while cloud start remains rejected.

The previous selector preferred the same current app again after rejection. Version 0.4.6 sets that exact registered candidate aside for 60 seconds, allowing the other discovered same-unit candidate on the next backoff-governed viewing attempt. If all registered candidates are rejected, it pauses cloud calls until a cooldown expires. Successful acquisition moves that identity to the front of the in-memory order and saves it; other errors do not rotate identities. No arbitrary or cross-unit ID is added to the failover choices.

Diagnostics show only numeric candidate counts/cooldowns and a restricted technical message. The summary accepts a closed vocabulary of common error words after removing URLs, email addresses, quoted values, UUIDs, numeric/opaque fields and unknown words. It is bounded to 240 output characters and is not a raw server response. IDs, credentials and rejected-source URLs are not exported.

## Verification limits

Offline tests cover rejecting one candidate then accepting/remembering the other, pausing when all reject, recovery after cooldown, unrelated-error/auth handling and diagnostic redaction. These do not prove the current backend accepts either app identity. A saved local CLI session was found, but normal renewal failed with an invalid/expired refresh token before any device or stream attempt. That cache was not changed; HA's separate session remains valid according to the supplied diagnostics. No camera media was read and no HA installation was modified.
