# Apple Home and HomeKit Secure Video (2026.12+)

This custom integration exposes an authenticated Qubo video source, a ring
sensor and a motion sensor in Home Assistant. Apple's Home app can view a
HomeKit camera remotely through a configured Apple TV 4K home hub.

**Status:** Home Assistant browser playback was observed on HCD04C with an
earlier prototype. Apple Home live playback, cloud session renewal, HomeKit
Secure Video/iCloud recordings and simultaneous viewers have **not** been
validated on physical Qubo hardware. This is not a guaranteed HKSV product.

## Requirements

- Home Assistant Core 2026.12 or later (native HKSV was introduced in 2026.12).
- Apple TV 4K configured as your home's Apple home hub.
- Eligible iCloud+ subscription with available recording capacity.
- A Qubo account authenticated through this integration and a camera exposing
  `camera.<name>_live_stream`, `binary_sensor.<name>_motion`, and
  `binary_sensor.<name>_ring`.
- Apple TV and Home Assistant able to communicate on the LAN, with Bonjour/mDNS
  discovery working; avoid Docker port mapping for HomeKit recording ports.

## Installation from this private repository

For now, copy `custom_components/qubo_doorbell` to
`/config/custom_components/qubo_doorbell` and restart Home Assistant.
Add the **Qubo Doorbell** integration using your Qubo account email/password.
Do not place signed stream URLs or your Qubo password in HomeKit configuration.

## Native HomeKit setup

1. Confirm `camera.*_live_stream` opens live video in Home Assistant.
2. Open **Settings > Devices & services > Add integration > HomeKit Bridge**.
3. Before pairing, choose **accessory** mode and select the Qubo live camera.
   Camera accessory mode is required for HKSV.
4. Configure the linked motion and ring/doorbell sensors. They are normally
   associated automatically when linked to the same Home Assistant device.
5. For this single-consumer cloud source, start conservatively with one
   simultaneous camera stream and audio disabled until verified.
6. In the HomeKit camera accessory options, set Camera mode to **HomeKit Secure
   Video (H.264 recording)**.
7. Pair the accessory via the QR code in Apple Home.
8. In Apple Home, enable **Stream & Allow Recording** and the desired motion
   detection/notification settings.
9. Test from cellular/mobile data, then trigger a physical motion event and
   check that an actual recording appears in the Apple Home timeline.

If H.264 pass-through is supported by your actual Qubo feed, HomeKit's native
copy mode can reduce CPU usage. It requires a keyframe interval of 4 seconds or
less. Otherwise use Home Assistant's transcoding option with adequate CPU.

## Important upstream-stream limitation

Qubo's cloud relay supports **one upstream stream consumer**, whereas HA HLS,
HomeKit live viewing and HKSV recording can open **independent FFmpeg/RTSP
connections**. This integration coordinates its own camera and motion-capture
operations and tracks session ownership, but it does not yet include a local
RTSP restreaming server. Consequently:

- HomeKit may fail to start while HA HLS is using the relay, and vice versa.
- HKSV motion recordings may miss their start or fail when the cloud URL
  expires or a competing client connects.
- HomeKit source requests have no reliable viewer-disconnect callback in the
  HA camera API. The integration keeps a conservative reservation for motion
  capture coordination, but **repeat HomeKit requests now replace the previous
  session owned by this integration instead of being rejected as another client**.
  This fixes a false conflict error; it does not make Qubo multi-consumer.
  Replacing a direct session can interrupt an earlier HomeKit viewer.
- An HA HLS worker that is still active remains a distinct upstream consumer.
  Close the HA dashboard live view before starting Apple Home until a local
  multi-client relay is implemented.
- A local multi-client RTSP relay (such as a properly configured go2rtc instance)
  is needed before simultaneous HA and HKSV consumers can be promised. That
  relay must receive renewed signed Qubo URLs without publishing credentials,
  and must be validated on your HCD04C before enabling it for HKSV.

Do not expose RTSPS tokens on the public internet. The Qubo cloud fetch happens
from Home Assistant; Apple Home remote access goes through the Apple home hub,
so no port forwarding to Qubo or the local relay is required.

## Hardware acceptance tests

- HA live opens, remains stable for 10 minutes, and reconnects after idle.
- Physical ring triggers a HomeKit doorbell notification.
- Motion triggers a recording that appears in iCloud.
- Video is playable remotely through Apple Home over mobile data.
- HA and HomeKit concurrent requests do not steal each other's Qubo sessions.
- Closing viewers and unloading the integration frees the upstream relay.
- Qubo app can start playback after Home Assistant stops streaming.
- Test HA restart, Qubo cloud outage, session expiry, and stream start failures.
- Check logs to ensure signed RTSPS tokens are never shared.

References:
- https://www.home-assistant.io/integrations/homekit/
- https://www.home-assistant.io/blog/2026/12/02/release-202612/
- https://github.com/Paras-PC/ha-qubo-doorbell/commit/3ba5c91920c48607bddff2e800aceb9f0afbdc64

## License and attribution

This repository derives from the MIT-licensed Qubo Doorbell integration by
sathishj3257 and uses qubopy by Selva Kumaran K. See LICENSE and README.
