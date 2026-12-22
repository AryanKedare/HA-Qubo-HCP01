# Qubo Doorbell for Home Assistant (unofficial)

A custom Home Assistant integration for **Qubo video doorbells** (Hero Electronix), built on the
[qubopy](https://github.com/selvakk2k/qubopy) library. It gives you a real-time **doorbell ring**
sensor, **motion** events, and the **visitor snapshot** that Qubo uploads when someone rings.
It also exposes an on-demand **live camera** on the same device.

> **Unofficial.** Not affiliated with or endorsed by Qubo / Hero Electronix. It uses Qubo's cloud
> (REST + MQTT) via qubopy, so it can break if Qubo changes their service.

## Tested on

| Device | Model | Status |
|---|---|---|
| Qubo Video Doorbell Pro | HCD04C | ✅ ring, snapshot, motion photo & clip, events; live camera prototype verified on HA 2026.11.3 |

Other Qubo cameras/doorbells (HCD01, HCP, HCO series) may work for events; reports welcome.

## Requirements

- A Qubo account that signs in with **email + password**. Phone-number/OTP accounts only get a
  1-hour session from Qubo's cloud, which is not usable for 24/7. Workaround: create an email-based
  Qubo account and share the doorbell to it from the Qubo app.
- Home Assistant Core 2026.12 or newer for native HomeKit Secure Video (basic HA camera features were developed against 2026.11.3).

## Installation

### Automatic installation (Home Assistant Terminal & SSH)

The repository is public, so no GitHub token is required. In the **Terminal & SSH** add-on, run:

```sh
curl -fsSLo /config/install-qubo.sh https://raw.githubusercontent.com/AryanKedare/Qubo-Camera/main/install.sh
sh /config/install-qubo.sh
```

The installer validates the downloaded integration, backs up an existing
`custom_components/qubo_doorbell` folder into `/config/qubo_doorbell_backups/`,
and replaces only the integration files. It does not restart Home Assistant;
**restart Home Assistant from Settings > System** to load the updated Python code.
Re-run the same commands to update to the latest `main`.

On Home Assistant Container or Core, where `/config` may not be the host path,
use `sh install.sh /absolute/path/to/ha/config`. The script requires
`curl` or `wget`, `tar`, and standard POSIX shell utilities. You can
[review the script](install.sh) before executing it.

### HACS (custom repository)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/AryanKedare/Qubo-Camera`, type **Integration**.
2. Install **Qubo Doorbell**, then restart Home Assistant.

### Manual installation

Copy `custom_components/qubo_doorbell` into your Home Assistant
`config/custom_components/` folder and restart.

## Setup
Settings → Devices & services → **Add integration** → **Qubo Doorbell** → enter your Qubo email and password.
The session appears in the Qubo app under *Account → Logged-in devices* as **Home Assistant**; logging it out
there revokes access (Home Assistant will then ask you to sign in again).

## What you get (per doorbell)

| Entity | Description |
|---|---|
| `camera.<name>_live_stream` | On-demand cloud video, linked to the existing device; supports camera on/off |
| `binary_sensor.<name>_ring` | Turns **on for 15 s** when the button is pressed |
| `binary_sensor.<name>_motion` | Pulses on motion / person events (if enabled in the Qubo app) |
| `image.<name>_last_visitor` | Photo of the most recent visitor — downloaded and stored locally (`config/qubo_doorbell/`), so it survives link expiry and restarts until the next ring replaces it |
| `sensor.<name>_last_event` | The latest raw event (`service / event`) with parameters as attributes — handy for debugging |
| `sensor.<name>_snapshot_history` | Number of photos kept in the snapshot history; size, limit, folder, oldest/newest as attributes |

## Home Assistant MQTT SSL warnings

**Fixed in integration 0.5.2.** Older versions pinned `qubopy[mqtt]==0.2.0`,
which created its default SSL trust context inside the asyncio event loop. Home
Assistant logged blocking calls to `load_default_certs` and
`set_default_verify_paths` at `listener.start()`.

This integration now pins `qubopy[mqtt]==0.3.2`, which loads certificates in
an executor without disabling TLS verification. Replace the integration files
and **fully restart Home Assistant** so it installs the updated requirement.
If the warning persists, check the installed qubopy version and share a
redacted, fresh trace. See [issue #2](https://github.com/AryanKedare/Qubo-Camera/issues/2).

## v0.5.4: restore the verified camera playback path

A user reported that the camera was working with upstream commit
[`3ba5c919`](https://github.com/Paras-PC/ha-qubo-doorbell/commit/3ba5c91920c48607bddff2e800aceb9f0afbdc64)
but later builds remained on **Connecting**.

Version **0.5.4 restores the original upstream camera, motion capture,
integration setup, and authentication flow byte-for-byte**. The experimental
stream reuse, session replacement, and background MQTT startup modifications
have been backed out. The only intentional runtime dependency difference from
the known-working commit is `qubopy[mqtt]==0.3.2`, which fixes the blocking
SSL certificate loading reported on modern Home Assistant.

**This is a compatibility rollback, not a confirmed hardware fix.** The
original implementation was tested with HA 2026.11.3; its HomeKit Secure Video
recording and simultaneous viewers remain unverified.

To update, rerun the automatic installer above and restart Home Assistant
completely. It backs up the old files without modifying your credentials or
the HomeKit pairing. First test the camera in **Home Assistant only** with
the Qubo app and Apple Home live player closed.

If the player still displays **Connecting**:

- Identify whether the Qubo **integration** itself is still setting up, or
  whether **only the camera video player** is connecting. They have different
  causes.
- Check **Settings > System > Logs** and enable the integration logger below
  if necessary. Share a sanitized error, not Qubo credentials or signed URLs.

```yaml
logger:
  logs:
    custom_components.qubo_doorbell: debug
```

The previous v0.5.3 background MQTT startup change was reverted because it
did not resolve the reported problem. See
[issue #3](https://github.com/AryanKedare/Qubo-Camera/issues/3).

## Apple Home and HomeKit Secure Video

See **[Apple HomeKit / HKSV setup and limitations](docs/homekit-secure-video.md)**. An Apple TV 4K home hub, iCloud+, HA 2026.12+, motion sensor, and an accessory-mode HomeKit camera are required. The Qubo cloud source is **single-consumer**: two independent RTSP clients (such as HA and HKSV recording) can conflict. This repository does **not** claim tested simultaneous HA + HKSV recording or uninterrupted iCloud recording. Use an independently verified local restreamer for multiple upstream clients.

## Live video

Open the device's **Live stream** camera, or add a Picture Glance/Picture Entity
card with **Camera view: Live**. See
[`examples/doorbell_live_card.yaml`](examples/doorbell_live_card.yaml) for a card
with live video and the existing device entities. Replace the example IDs with
those on your device page; entity IDs depend on your area and device names.

Home Assistant opens an authenticated Qubo cloud RTSPS session using TCP and
serves video through its built-in `stream` integration. No go2rtc add-on or
public port forwarding is required. Opening a live card starts video; use a
static preview and tap to open the camera if you prefer viewing only on demand.
The preview is the **last visitor photo**, not a fresh live frame, and may be
unavailable until the first snapshot has been saved.

- HomeKit may call the camera source directly; another Qubo cloud consumer can prevent this stream from opening. The existing camera intentionally avoids stealing active sessions.
- Qubo's cloud relay permits one upstream consumer. Close live viewing in the
  Qubo app before opening Home Assistant. This is not a guaranteed 24/7 feed.
- Motion photos/clips are skipped while HA is starting or serving live video.
  If a motion capture is already running, retry live viewing after it finishes.
- Turn the camera **off**, then **on**, to stop the HA consumer and reconnect
  with a fresh URL. HA's stream worker also stops after its normal idle timeout.
- Cloud teardown is best effort: qubopy 0.2.0 returned `False` during the hardware
  probe, so a server-side stop acknowledgement is not guaranteed.
- Browser playback was verified on HCD04C / HA 2026.11.3. Audio, other models,
  prolonged viewing, and reopening after idle/URL expiry need hardware coverage.

See [validation details and remaining coverage](docs/live-stream-testing.md).

## Snapshot history (optional, off by default)

Settings → Devices & services → **Qubo Doorbell** → **Configure**:

| Option | Default | Meaning |
|---|---|---|
| Save snapshot history | off | Keep a copy of every visitor photo (ring and motion) |
| Folder name (inside Media) | `qubo_doorbell` | A single folder name under Home Assistant's media folder |
| Photo size limit (MB) | 100 | When photos grow past this, the **oldest photos are deleted automatically** |
| Also save motion / person photos | off | On motion/person alerts, grab one frame from the live stream (see below) |
| Minimum gap between motion photos (seconds) | 60 | At most one motion capture per this many seconds |
| Also save short video clips on motion / person | off | Record a clip from the same stream session |
| Clip length (seconds) | 15 | 5–60 |
| Video size limit (MB) | 500 | Separate cap for clips; oldest clips deleted first |

Photos and clips are saved as `media/<folder>/<YYYY-MM-DD>/<HH-MM-SS> <kind>.jpg` / `.mp4`, where kind is
`ring`, `motion` or `person`, and can be browsed and played in **Media → My media**.

**How motion photos work.** Qubo's motion/person alerts don't include a downloadable photo (only a file
path on the doorbell), so the integration briefly opens Qubo's cloud live stream, grabs one frame with
`ffmpeg` (≈ 5–10 s after the alert), and closes the stream. With clips enabled, the same session records
the clip (video copied without re-encoding, audio as AAC) and the photo is its first frame. It skips the grab during a ring (the ring
already gives a photo) and while the Qubo app was viewing in the last 30 s, because Qubo's cloud stream
allows only one viewer.

Every real-time event is also fired on the Home Assistant bus as **`qubo_event`**, so you can trigger
automations on anything the doorbell sends.

### Event sequence for one button press (HCD04C)

| Order | `service` | `event_name` | Notes |
|---|---|---|---|
| 1 | `call` | `incomingCall`, then `stateChanged` (`state: ringing`) | Call to the app starts |
| 2 | `doorbell` | `visitorAtDoor` | |
| 3 | `doorbell` | **`doorbellPressed`** | **The ring** — used by the Ring sensor |
| 4 | `recordingControl` | `stateChanged` (`cause: DOORBELL_PRESSED`) | Recording starts |
| 5 | `call` | `snapshotAvailable` | `parameters.snapshotUrl` = time-limited photo link |
| 6 | `call` | `missedCall`, then `stateChanged` (`state: idle`) | Nobody answered |

See [`examples/doorbell_ring_automation.yaml`](examples/doorbell_ring_automation.yaml) for a phone alert that
adds the visitor photo a few seconds later.

## Privacy & security
- Your Qubo email/password are stored in Home Assistant's config entry (like other cloud integrations) and are
  sent only to Qubo's servers by qubopy.
- The last visitor photo is saved in `config/qubo_doorbell/` (not in `www`, so it is not publicly served).
- Snapshot history (if enabled) goes into the media folder, which only signed-in Home Assistant users can open.
- Snapshot links are pre-signed, expiring URLs from Qubo's storage. Anyone holding a link can open it until it
  expires — don't post them publicly.
- The integration only subscribes to Qubo's `monitor` MQTT topics (no control channel).

## Not (yet) supported
- Continuous recording / guaranteed 24/7 live video.
- Answering / two-way talk.

## Credits
- [qubopy](https://github.com/selvakk2k/qubopy) by Selva Kumaran K (MIT) — does all the Qubo cloud work.

## License
MIT
