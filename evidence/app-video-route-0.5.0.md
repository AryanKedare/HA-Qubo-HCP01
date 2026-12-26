# Video and sound over the app's route, 0.5.0

## Owner evidence

Cloud RTSP starts were refused with `ERR_STM_003` while the Qubo app kept playing the same camera. The owner asked for the integration to work the way the app does. The camera is on a different network from the test machine.

## App findings (static analysis of 3.3.76)

- The app requests a session with `POST /stream-manager/api/v3/.../p2p?isPTT=false`. The reply holds a session ID, a 16-byte AES key and IV, and a relay address.
- `POST /stream-manager/api/v2/.../p2pCall` passes the app's own address and that relay address to the camera. The answer arrives over MQTT as `p2pCallStarted`.
- Both sides exchange signed connection checks, similar to STUN but with Qubo's own cookie `0x244A2112` and HMAC-SHA1 under the session key.
- Media is RTP encrypted with AES-128-GCM. The nonce is the 12-byte header and a little-endian rollover count, XORed with the IV. Type 96 is video and type 97 is sound.
- `endP2pCall` over MQTT and `PUT .../p2p` close a session.

## Live findings (owner's HCP01, 2026-12-26)

- Both qualities are H.265 with 16 kHz mono AAC. High is 2304x1296 at about 15 pictures a second.
- Video came through the relay. Direct paths failed between these two networks.
- VPS, SPS and PPS arrive as separate packets before each keyframe, about every 2.7 seconds, each marked as a finished picture. Dropping them leaves nothing decodable.
- `ERR_STM_019`, "P2P session limit reached", appeared after about three sessions within 30 seconds, although each had been closed. It cleared by itself after roughly 20 to 30 seconds.
- Qubo's server randomly answered most status reads with `ERR_UNKNOWN_001` or `ERR_DB_001`, once ten times in a row. The same read then worked. Ten of ten repeated writes of an unchanged setting were accepted.

- A 330-second run with two viewers received 4,828 pictures and 5,149 sound frames each. 8 of 23,454 video packets were lost and none failed to decrypt. Reopening after 3 seconds reused the session.
- Home Assistant's stream engine rejected the live video with "Error muxing stream" while it replaced the stream's times with arrival times. Synthetic video failed the same way and plays without that setting.
- A saved login was issued for 60 minutes, and so was its renewal key. Renewal was still accepted a few minutes after that and refused about ten minutes after.

## Change

- `app_video.py` opens the session, connects, decrypts, and writes MPEG-TS without re-encoding. The existing local bridge shares it between Home Assistant, HomeKit, snapshots and clips. H.264 output still uses FFmpeg.
- **Video connection** offers automatic (app route, then cloud), app route only, or cloud only. Automatic is the default.
- The integration uses its own viewer ID, not the phone's.
- The session is kept for 20 seconds after the last viewer leaves, to stay clear of `ERR_STM_019`. Privacy, unload and shutdown close it at once.
- Automatic and app-only modes no longer ask Home Assistant to use arrival times. Cloud-only mode still does.
- Reads, including camera discovery, are tried up to 20 times for the two random errors. Control commands are sent once.

## Limits

- The timing fix was developed against synthetic video in Home Assistant's stream engine. The owner later reported 0.5.0 working in their installed Home Assistant. That report did not say which route, quality or output was in use, and no diagnostics were collected.
- Low quality was received from the camera, but not through the shared bridge.
- If Home Assistant is off for more than about an hour, the saved login may expire and need signing in again.
- Direct video on the camera's own network has not been tested.
- Talkback is unchanged and is not provided by this route.
- Watching in the Qubo app at the same time was not tested.
- The protocol is undocumented, so a Qubo update could break this route. The cloud stream remains as the fallback.
