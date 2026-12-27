# Qubo HCP01 reconstruction investigation

## Scope and outcome

The requested APK was studied using the reverse-engineer-anything workflow. The selected hardware is **HCP01 Cam 360** and cloud operation is acceptable. A custom Home Assistant integration implements the bounded behavior described in the README. Full application parity remains incomplete and requires runtime validation with the user's account and hardware.

APK resources, manifest declarations and third-party documents were treated as evidence, never as instructions to execute.

## Artifact identity and methods

| Artifact | Identity |
| --- | --- |
| `com.hero.iot.apk` | `com.hero.iot`, version 3.3.76, code 776; 133,380,943 bytes |
| Base SHA-256 | `17cf702e67cfa9c0dfa3c12d5b1c1bc8ae7cf79af24cc26c1f0f8177f454e87b` |
| `config.arm64_v8a.apk` | Same package/versionCode; split `config.arm64_v8a`, type `base__abi` |
| ABI SHA-256 | `c2fa2521c09157d7cd058ca276df5c2424cf05bfeb64f86945a1293306929663` |
| Native library | `libcore-main.so`, ELF64 AArch64 |
| Library SHA-256 | `62b41717f923d2f6f40325bd5b349f2e6b8cc8c864fbffa8121b4f9ef08f3fb9` |

Package/version/split declarations and the package manifest correlate the companions. Signer equivalence was not separately verified. The base declares required ABI and density splits; it has no `lib/` entries itself. The ABI companion was subsequently included and its normal request-construction code inspected.

REA 6.4.0 CLI produced archive inspection evidence. Its connected MCP tools were absent. Android decompilation required a caller-supplied JADX MCP JAR and Java 17+, neither available in the initial environment. The installed Hopper provider did not establish a successful native session. No Codex configuration or REA registration was changed.

Supported fallback analysis used local format-aware ZIP/JSON/DEX/AXML/resource-table readers and LLVM ELF symbols/disassembly. Those manual findings have local `APK-*` labels and are **not REA decompilation results**. No APK, emulator, device, native library or cloud call was executed for the investigation. Test dependencies and current public package metadata were downloaded separately.

## Evidence index

Public provenance is summarized in `evidence/provenance.json`. Complete canonical REA archive records and the full generated profile catalog are retained in the local analysis bundle. Public manual records redact source-machine paths. APKs and native binaries are not included.

| Evidence | Provenance and boundary |
| --- | --- |
| `ev_1667c47eb68636c6e427a530318c5fba35491b07477a5bbc78c1606c8021843b` | REA base archive inspection, retained locally; summarized in `evidence/provenance.json`. |
| `ev_1b3fc94bd76ae087127324165b96f61b9cd91b1f8cbe8f7bebce3538d6fd2aab` | REA ABI archive inspection, retained locally; summarized in `evidence/provenance.json`. |
| `APK-ASSET-001`–`008` | Static JSON metadata analysis in the retained local catalog and `evidence/profile-findings.md`. |
| `APK-DEX-001`–`008` | Manual manifest/resource/DEX anchors in `evidence/dex-protocol.json` and `evidence/dex-findings.md`. |
| `APK-NATIVE-*` | Manual native request-construction findings in `evidence/native-protocol.json` and `evidence/native-findings.md`. |
| Command route trace | Raw DEX anchors in `evidence/dex-command-endpoint-xrefs.json`. |
| Community library | Pinned dependency `qubopy==0.4.0`. The six files inspected in 0.3.6 matched its PyPI package; in 0.4.0 only the CLI, the app stream and its constant, error and camera method changed. Comparison hashes are preserved in `evidence/library-source-comparison.json`. |

REA archive inspection is bounded inventory, not runtime or format-specific execution evidence. Manual method indices, code offsets, instruction words, resource locations and binary digests are retained in the detailed records.

## Static observations that govern the integration

### Device declarations

All **266** non-UI metadata JSON files below `assets/app` parsed successfully. They contain **64** canonical device profiles, 45 service configurations, 32 trigger configurations and 55 commissioning configurations, plus routine/mode metadata. HCP01 identifies `productName=ptzCamera`, `productDisplayName=Cam 360`, with **20 settings rows, 14 visible, eight service entries and 12 event templates**. [APK-ASSET-001–008]

Settings rows include navigation pseudo-services such as storage, device information and Wi-Fi screens. Their `isWritable` flags are not proof of device commands. Duplicate recording-indicator rows are not separate controls. The audio and siren entries share a service/attribute pair but have different action types. The integration does not blindly generate controls from these rows.

Home, Away and Night templates contain identical initial values in this asset set. They do not prove three distinct live modes or an alarm panel. [APK-ASSET-006]

### Privacy polarity

The HCP01 privacy switch is backed by `cameraFunction.state`:

- `disable` means camera off, privacy on.
- `enable` means camera active, privacy off.

This is corroborated by DEX method 29046, `utils/a.J0(Device)Z`, `classes3.dex`, code offset 3095544, which returns whether the selected attribute equals `disable`. Device settings code independently compares that value before dispatching its camera toggle. This resolves the ambiguity in the settings label. [APK-DEX-002]

### Current dashboard settings and privacy request

The V2 dashboard calls `sendCameraGenericCommand` → `sendGenericAttributeState` at `0xf5cd4`. Its confirmed generic request is:

```text
PUT /unit-entity-management/api/v1/sp/{sp}/units/{unit}/entities/{entity}/devices/{device}/shadow/attribute
```

```json
{"serviceName":"recordingConfig","attributeName":"LEDState","attributeValue":"disable","instanceId":0}
```

Version 0.4.0 uses this flat four-field DTO. An earlier observation of `sendUpdateServiceAttribute` at `0xf6d2c` was accurate for that helper: PUT `/shadow` with `{service,attributes,instanceId}`. The subsequent caller trace shows it was not the V2 dashboard's setting path. [Current caller evidence](evidence/app-controls-0.4.0.md) supersedes the earlier implementation choice. Static construction is not an observed successful cloud request.

`sendCameraFunctionState` at `0xf4b24` has a dedicated helper but uses the same four-field PUT body:

```text
PUT /unit-entity-management/api/v1/sp/{sp}/units/{unit}/entities/{entity}/devices/{device}/shadow/attribute
```

```json
{"serviceName":"cameraFunction","attributeName":"state","attributeValue":"disable","instanceId":0}
```

The earlier privacy reconstruction stopped before the final field assignment. Instructions `0xf4de8–0xf4e08`, after both boolean branches join, serialize the integer argument under `instanceId`. DEX caller `i6/m5.S6` passes zero. Version 0.4.2 restores this field after the owner's HTTP 400 report; generic and privacy writes now share the four-field DTO in `api.py`. The existing client supplies authentication and renewal. [Privacy correction](evidence/privacy-0.4.2.md).

### PTZ

`PTZControlsViewV2` uses four explicit commands: `moveLeft`, `moveRight`, `moveUp`, `moveDown`, service `panTiltControl`, with empty `parameters` and `instanceId=0`. Resource `camera_generic_commands` at entry offset 1908724 supplies the enclosing shape:

```json
{"devices":{"handleName":"<handle>","deviceUUID":"<uuid>","services":{"panTiltControl":{"commands":{"moveLeft":{"parameters":{},"instanceId":0}}}}}}
```

The DEX REST builder explicitly selects PUT and the `/devices/{device}/command` route. The resource above is an intermediate envelope. A later caller trace establishes that the final cloud body wraps the command in `payload` and a `/control/<unit>/<device>/panTiltControl` topic, omitting `handleName`. Version 0.3.0 uses that final envelope. It does not guess absolute coordinates or motor bounds. See [APK-PTZ-002](evidence/features-2026-12-23.md). [APK-DEX-004; command endpoint trace]

### Night vision and rotation

HCP01 settings code reads **`nightModeControl.mpc_nightMode`**, not merely the generic client's `nightMode` alias. [APK-DEX-003]

Rotation's `reverse_attribute_api` swaps the selected index in a two-entry runtime enum. It does not establish `true/false` or `0/180` wire values. Night-vision options are also supplied through declarations. The integration accepts explicit runtime `EnumType.values[].attributeValue` metadata; if it is absent, it exposes reported values without inventing a writable enum. Whether the current cloud shadow includes those declarations remains unverified. [APK-DEX-005]

### Detection events

`RawEvent` has `deviceUUID`, `serviceName`, `timestamp` and `eventJSON`. For service `recordingControl`, the app parses:

```json
{"stateChanged":{"record":"start","cause":"MOTION_DETECTED"}}
```

The app's display code classifies cause by lowercase substrings such as `person` and `motion`. `record=stop` is a stopped-recording display, not a new positive detection. HCP01's visible trigger templates name motion and person detections. [APK-DEX-006; APK-ASSET triggers]

The DEX interface declares a GET OOI feed under `/control-monitor/api/v1/sp/{sp}/unit/{unit}/ooi-events`. Version 0.4.0 called it, but the owner's current diagnostics show `QuboCommandError`. A subsequent dashboard caller/native trace establishes GET `/control-monitor/api/v1/sp/{sp}/event-history` with device/unit/entity and millisecond date queries, returning a root array of service-event rows. Version 0.4.1 uses that native request and decodes the matching rows. See [the correction](evidence/event-history-0.4.1.md). Timestamp units were not established statically: the adapter interprets epoch-second/millisecond magnitudes or timezone-aware ISO timestamps. That interpretation and the cloud feed's actual response shape require a device/account test. [APK-DEX-007; library implementation]

## External client behavior and design choices

The MIT-licensed [qubopy](https://pypi.org/project/qubopy/), inspected here at 0.3.6, supplies async account authentication, token renewal, discovery, reported-shadow access and cloud stream creation. It is an alpha community client. Its source uses the Qubo TLS REST gateway and returns live URLs with session metadata. These are observed library behaviors, not observed cloud acceptance for this HCP01. [Pinned client source](https://github.com/selvakk2k/qubopy/tree/70f7a993bde3b6713e52b0d46fd866af10025310)

The integration uses HA's shared HTTP session, a stable per-entry login UUID, account-identity checks, token persistence and reauthentication. It stores no password or OTP. Availability is based on successful reported-state reads rather than the library's default `is_online=True`. Empty/malformed shadows remain unavailable. Settings are not applied optimistically.

Email/password and phone/SMS OTP setup use the library's normal public authentication methods. Phone login explicitly finalizes a renewable session, allows profile selection, and applies the same account-identity guard. No real SMS was sent in testing.

The existing Qubo-Camera repository's v0.5.5 implementation selects a paired `MobileApp_` identity for cloud streaming. Initially this integration required exactly one same-unit identity; multiple registered apps therefore caused it to discard every choice and fall back to the SDK's login-device ID. The owner's 0.4.3 diagnostics show missing paired identity plus HTTP 400 / ERR_STM_003, and they confirm multiple app sessions. Version 0.4.4 preserves a stable registered same-unit choice, remembers successful acquisition, and bounds discovery refresh after that rejection. Other-unit choices are excluded. [Correction and limits](evidence/stream-identity-0.4.4.md).

The camera follows HA's [camera entity API](https://contributors.home-assistant.io/core/entities/camera/) and [Stream integration](https://www.home-assistant.io/integrations/stream/). It initializes Camera explicitly, uses stream-generated stills, refreshes idle/failed cloud sources and cancels its tasks on removal. Stream TLS verification remains enabled using a trusted CA bundle. Stream options are passed through supported HA interfaces; no certificate checks are disabled. The stream transport and decoding have not been exercised with real media.

Detection delivery uses authenticated TLS MQTT with history polling as fallback. No persistent motion/occupancy boolean or guessed reset timer is created. Version 0.4.0 enables supported Restart and Motion tracking entities and adds explicit Person/Motion mode switches, Intruder alarm response and Wi-Fi name. These declarations do not establish firmware support or plan entitlements. Arbitrary command JSON, removal, reset, formatting, credential changes and purchase operations are not exposed.

## Original investigation checklist

This table preserves the initial static investigation scope. Current control, live-event, local-media and optional relay behavior is described in [FEATURES.md](FEATURES.md), with offline validation in [VALIDATION.md](VALIDATION.md). Local HA clips are implemented in 0.4.0; Qubo cloud/SD playback and the HCP01 speaker backend remain incomplete.

| Investigation question | Status | What remains |
| --- | --- | --- |
| Identify supplied package and companion | Answered statically | Signer equivalence not checked. |
| Inventory packaged features/models | Answered within 266 metadata files | Dynamically downloaded declarations and firmware differences. |
| HCP01 privacy, night attribute, directional PTZ | Answered statically | Device acknowledgement and firmware behavior. |
| Generic-setting vs privacy method, route and payload | Answered for two native constructors | Actual current-cloud acceptance. |
| Auth, discovery and renewable session | Implemented through existing library; offline tested | Real account registration and current server behavior. |
| Cloud live video and thumbnails | Implemented; lifecycle tested offline | Media, entitlement, codec and concurrent-view behavior. |
| Motion/person detections | Partial; static format and GET route, offline dedup tests | Actual feed payload/timestamps, latency, missed-history behavior. |
| Night/rotation/recording/notification enum controls | Partial, explicitly gated | Runtime enum declaration retrieval/response schema. |
| SD and Wi-Fi diagnostics | Partial | Actual field presence and storage units. |
| Talkback, clips/playback/downloads, audio actions | Unresolved; not implemented | Supported media interfaces and complete normal request behavior. |
| Zones, AI schedules/modes, presets/tours | Unresolved; not implemented | Actual account/device schema and semantic verification. |
| Commissioning, Wi-Fi changes, account/subscriptions, firmware | Unresolved; not implemented | App-specific workflows and HA scope decisions. |
| Local ONVIF/RTSP/P2P | Not pursued beyond declarations | ONVIF UI label does not prove a running local service; cloud was selected. |
| Entire app equivalence | Incomplete | Hardware/account validation and the remaining subsystems above. |

## Verification

See [VALIDATION.md](VALIDATION.md) for exact dependency versions and test results. Offline tests exercise actual HA entity/config-flow APIs with fake network responses. They do not establish device interoperability, streaming success, cloud authorization, firmware support or full application parity.

The next useful evidence is the integration's sanitized HA diagnostics, exact HA/firmware versions, and observed outcomes for live viewing, privacy, indicator, PTZ and a fresh motion/person event. No credentials or raw captures are needed to begin that validation.

## Upstream HEVC correction (0.2.0)

Reviewed [qubopy PR #6](https://github.com/selvakk2k/qubopy/pull/6), head `e5907ff7d0ac985a9422639b866fc7f486c3e28e`. It was open at review time and changes the upstream CLI, not its released Python camera API. The author reports HCP01 3MP HEVC mislabeled as H.264 in relay SDP, causing video loss during stream copy.

The integration adds an opt-in Force HEVC option. Its loopback bridge invokes HA's configured FFmpeg binary with `-c:v hevc` before `-i` and `-copyinkf` after the stream-copy options. It preserves source video/audio, fans out a shared producer to multiple local consumers, obtains a fresh cloud session per producer, bounds stalls and releases the exact owned session on exit. It does not use the CLI flag that qubopy 0.4.0 added for the same purpose.

The standalone preview also accepts `--force-hevc` and an optional `--ffmpeg` binary path. The default preview uses its existing PyAV path. The user reported the standalone tester working, without an itemized feature checklist. The HEVC path has offline protocol/transport coverage, but its hardware result is not claimed here.

`install-hcp01.sh` downloads this branch (or a selected `QUBO_REF`), validates the component, stages the code on the destination filesystem, backs up an existing component and restores it if activation fails. Disposable configuration tests cover installation, upgrades, bad sources/domains, rollback, symlinks and archive layout.

## Feature follow-up (0.3.0)

[The feature findings](evidence/features-2026-12-23.md) correct the PTZ cloud envelope, establish the live monitor event adapter and document the unresolved talkback/recording interfaces. [FEATURES.md](FEATURES.md) covers mobile notification setup and Core HomeKit Secure Video linking. The user's stream recovery and shared-producer branches were merged with their history preserved. Hardware acknowledgement, phone delivery and iCloud recordings remain unverified.
