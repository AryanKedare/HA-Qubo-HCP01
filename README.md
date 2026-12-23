# Qubo Doorbell for Home Assistant (unofficial)

## HCP01 Cam 360 APK reconstruction beta

The HCP01 component and its phone/email setup, controls, tests and static protocol findings are available in [experiments/hcp01](experiments/hcp01/README.md). It is API-tested against Home Assistant 2026.12.3 and still needs an HCP01 account/device test. Use the [HCP01 installer](install-hcp01.sh) or that component's manual installation steps.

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

Other Qubo cameras/doorbells (HCD01, HCP, HCO series) may work; live video on HCP01 still needs a Home Assistant hardware test.

## Requirements

- A Qubo account that signs in with **email + password**. The Home Assistant config flow
  currently supports email login only. Newer qubopy supports phone/OTP with refresh tokens,
  but that flow is not yet exposed by this integration.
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

## v0.5.6: DTS timestamp recovery / expired URL retry

Qubo HCP01 logs showed `No dts in 7 consecutive packets` followed by
Wowza `404 Not Found` on retries. Home Assistant's PyAV stream worker
rejects seven consecutive packets without decoding timestamps, and a live
worker thread can continue retrying a signed RTSPS URL that is no longer
valid.

- Enable Home Assistant's supported `use_wallclock_as_timestamps` option
  alongside RTSP-over-TCP to give packets timestamps derived from arrival
  time. This is a compatibility workaround and does **not** repair damaged
  video payloads or guarantee playback.
- When the stream worker reports a new error after the currently minted
  source, the next Home Assistant live-view request releases the owned
  cloud session and re-mints a fresh RTSPS URL. Also permit renewal if the
  worker is unavailable after its startup grace period. A running, healthy
  worker continues to be reused.
- No changes to MQTT or Qubo credentials are needed. Avoid viewing the same
  single-consumer cloud stream simultaneously from multiple clients.

**Validation status:** Python unit tests, installation and hassfest CI
exercise the renewal logic, but a successful HCP01 Home Assistant live
picture still requires physical verification. Automatic unattended URL
renewal *within* a single HLS worker is not implemented. If video still
does not load, inspect Home Assistant stream worker logs for errors
without posting full signed RTSPS URLs or `wowzatoken` query strings.

## v0.5.5: Qubo streaming identity and non-blocking setup

This release addresses the mismatch between the working `qubopy stream` command and
Home Assistant's camera: the integration now discovers the paired `MobileApp_` identity
from the same Qubo unit and supplies a per-camera `user_app_id` for starting and
stopping cloud streams. If there is no unambiguous paired app, qubopy falls back
to its own per-camera identity. The paired app record is not added as an HA entity.

- Pin `qubopy[mqtt]==0.3.6` for paired-app stream handling, per-camera mount IDs
  and upstream media-stall improvements (the HA camera does **not** yet use the
  CLI's `--pipe` reconnect loop).
- Set the actual Home Assistant `Camera.stream_options` dictionary to enforce TCP
  transport. The previous `_stream_options` assignment was ignored by HA.
- Register camera, motion and other entities **before** starting MQTT in a
  separate supervised background task. MQTT outages should not block camera
  setup, but ring/motion events require a working broker.
- Bound cloud login and discovery, and retry failed initial MQTT connections.
- Reconcile camera/stream ownership to avoid interrupting a motion capture
  or reusing an idle expired URL.

**Status:** Automated tests cover the integration's boundary behavior, but the
updated path has not yet been validated on physical HCP01/HCD04C hardware with
Home Assistant. Qubo's cloud is still a single-consumer source and its signed
RTSPS URLs expire. Continuous playback, multi-viewer streaming and HKSV recording
are not guaranteed.

To update, rerun the automatic installer above, restart Home Assistant fully and
test the **HA camera** with the Qubo app and Apple Home players closed.

If the *integration entry* stays on Connecting, enable the logger below and check
whether the failure is cloud login/discovery or MQTT. If only the *camera player*
stays on Connecting, also check Home Assistant's `homeassistant.components.stream`
logs; do not share signed RTSPS URLs.

```yaml
logger:
  logs:
    custom_components.qubo_doorbell: debug
    homeassistant.components.stream: debug
```

See [issue #3](https://github.com/AryanKedare/Qubo-Camera/issues/3).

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

