# Stream release through v1 and viewer report, 0.4.8

## Owner evidence

0.4.7 diagnostics: "device stream limit reached", four cleanup requests accepted, none refused, and the retry still met the limit. The owner removed all registered apps in Qubo, leaving one discovered ID.

- Accepted cleanup requests therefore do not prove a stream slot was freed. Two IDs were tried in two qualities and Qubo accepted all four, whether or not anything was open.
- 0.4.7 cleared only IDs still registered. Sessions opened with a removed app's ID were not named.

## App findings (static analysis of 3.3.76, `libcore-stream.so`)

- `deleteRTSPStream` sends `DELETE /stream-manager/api/v1/...` with `type`, `userAppID` and `appSessionId`. `stopCall` and `clearAllSessions` use it for known RTSP sessions.
- `deleteP2pAndRtsps` sends the v2 request with an empty session ID. `clearAllSessions` sends this too.
- `getNumberOfUsersOfStream` sends `GET` to the v1 stream address. Its response format was not found in the app.

qubopy 0.3.6 starts streams through v1 and stops them only through v2. If v2 does not free a v1 RTSP slot, each viewing would leave one in use. That fits the evidence but is not proven.

## Change

- Each session is closed through v1 and v2. Either acceptance, or `ERR_STM_005`, counts as released.
- Limit cleanup uses both versions and also names the last app ID that worked, even if it is no longer registered.
- When the limit is hit, `stream.viewers` records the user-count response before and after cleanup: field names, small numbers, list lengths and how many IDs end in this camera's ID. Text values, large numbers and unusual field names are not exported.

## Limits

The app was not seen sending an empty session ID through v1. That request still carries only this integration's IDs. IDs of removed apps that never worked since 0.4.4 were not saved and cannot be named. No Qubo request was sent during development, so recovery is unverified.
