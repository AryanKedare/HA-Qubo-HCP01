# HCP01 APK static protocol findings

**Update:** The matching `config.arm64_v8a.apk` companion was subsequently found in the original package folder. References below to missing native code describe the initial, base-APK-only scope. The artifact gap is resolved; see `evidence/native-findings.md` and `evidence/native-protocol.json` for verified native request construction. The original DEX instruction anchors remain valid.

Source: `com.hero.iot.apk`, SHA-256 `17cf702e67cfa9c0dfa3c12d5b1c1bc8ae7cf79af24cc26c1f0f8177f454e87b`.

REA artifact Evidence: `ev_1667c47eb68636c6e427a530318c5fba35491b07477a5bbc78c1606c8021843b`. The DEX observations below were made with the separate local Python readers `work/dex_inspect.py` and `work/android_tables.py`; **APK-DEX labels are local findings, not REA Evidence IDs**. REA's Android/JADX operation was unavailable. No app, network request, or emulator was executed.

Machine evidence with raw method indices, instruction words, file offsets, resource entry offsets, source SHA-256s, and limitations is in `evidence/dex-protocol.json`.

## Confirmed static observations

| Finding | Observation | Evidence anchor |
|---|---|---|
| APK-DEX-001 | Manifest declares `com.hero.iot`, Qubo `3.3.76`, versionCode `776`, min SDK `26`, target SDK `36`. It requires `base__abi,base__density` and `com.android.vending.splits.required=true`. | Binary XML manifest tag offset `56864`; requiredSplitTypes attribute `56980`; metadata tag `114596`. |
| APK-DEX-002 | `cameraFunction/state=disable` means camera off, so privacy **on** maps to `disable`; camera active/privacy off maps to `enable`. | `classes3.dex`, method `29046`, `Lcom/hero/iot/utils/a;->J0(Device)Z`, code offset `3095544`. |
| APK-DEX-003 | Device settings code reads `nightModeControl` with attribute `mpc_nightMode`. | `classes2.dex`, `DeviceSettingActivity.ga`, method `41345`, code offset `4955712`, PCs `447/457`; event callback method `41377`, PCs `460/480`. |
| APK-DEX-004 | PTZ taps format `panTiltControl` → `commands` → directional command, with `{"parameters":{},"instanceId":0}`. Names: `moveLeft`, `moveRight`, `moveUp`, `moveDown`. | `classes3.dex`, `PTZControlsViewV2` methods `27270`, `27271`, `27276`, `27277`; left code offset `2938440`, PCs `33/35/37/39`. |
| APK-DEX-005 | Rotation's `reverse_attribute_api` is an inverted **enum-index UI mapping**, not proof of boolean or numeric angle values. | `classes2.dex`, `DeviceSettingAdapter$DeviceSettingRow1.b`, code offset `4973056`, PCs `150–315`. |
| APK-DEX-006 | Recording events parse `RawEvent.eventJSON` as JSON with `stateChanged.record` and `stateChanged.cause`. Detection display lowercases cause and searches for `person`, `motion`, or `pet`. `record=stop` displays stopped recording. | `classes2.dex`, method `452`, `LB9/c;->h(Device,RawEvent,Z)Event`, code offset `1630452`, PCs `1544–1640`, `1766–2024`. |
| APK-DEX-007 | Named cloud route templates and an annotated GET OOI route are present. | `classes2.dex`, `Lcom/hero/iot/data/network/ObotApi;`, class definition offset `1350504`; field/method anchors in JSON. |
| APK-DEX-008 | Significant implementation is absent from DEX because the methods are native and the required ABI split was not supplied. | Native method flags `0x100`, `code_offset=0`; ZIP contains no `lib/` files. |

### Privacy trace

`utils/a.J0` loops over `Device.deviceAttributes`, selects service `cameraFunction`, attribute `state`, logs `is Camera Offff`, and returns `attributeValue.toLowerCase().equalsIgnoreCase("disable")` (PCs 13–71). `DeviceSettingActivity.o4` compares the requested camera function value with `disable` before calling its camera-toggle presenter (PCs 982–996). This corroborates the polarity; the asset row alone was ambiguous.

### PTZ envelope

The Android string resource `0x7f1300b6`, key `camera_generic_commands`, has value:

```json
{"devices":{"handleName":"%1$s","deviceUUID":"%2$s","services":{"%3$s":{"%4$s":{"%5$s":%6$s}}}}}
```

`resources.arsc` entry offset `1908724`, value offset `1908732`. PTZ tap handlers supply, in order, device handle name, device UUID, `panTiltControl`, `commands`, a directional command, and the empty parameter/instance object. This proves the **UI's constructed envelope**, not that every firmware accepts each command over every transport.

The long-press path additionally contains `startPan`/`stopPan`, with transport selection between the streaming manager's `sendOpequeMessage` and an API callback. Do not substitute long-press commands for bounded taps without separate verification.

### Rotation and night vision

The toggle handler accepts an `EnumType` only if it has exactly two values. With `reverse_attribute_api`, checked and unchecked choose opposite entries from the default mapping; it extracts the chosen `UIAttributeValueDTO.attributeValue`. Therefore obtain valid values from the account/device's actual declaration schema. This static code does not establish literal values such as `0`, `180`, `normal`, or `reverse`.

The HCP01 night-vision attribute name is confirmed as `mpc_nightMode`, but the valid enum must likewise be corroborated with the runtime schema. A generic library field named `nightMode` does not override this APK observation.

### Event shape

`RawEvent` declares `deviceUUID`, `entityUUID`, `unitUUID`, `userUUID`, `serviceName`, `eventJSON` (String), `timestamp` (long), `operationalState`, `instanceId`, `priority`, plus UI fields. `EventModel` and dashboard `DeviceEvents` repeat the simpler `deviceUUID/eventJSON/instanceId/operationalState/priority/serviceName/timestamp` model. These fields have no JSON-name annotations in the DEX.

For `recordingControl`, the parser reads:

```json
{
  "serviceName": "recordingControl",
  "timestamp": 0,
  "eventJSON": "{\"stateChanged\":{\"record\":\"start\",\"cause\":\"MOTION_DETECTED\"}}"
}
```

This example expresses the parser's expected structural shape; it is **synthetic**, not a captured event. `reportedTimeStamp` is copied from `RawEvent.timestamp`. `generatedTimeStamp` can be inferred separately from an image filename; using the raw timestamp for freshness is the supported mapping here. Timestamp units were not established by this investigation. Stop events must not be interpreted as positive new detections.

### Cloud templates

These are named constants, so HTTP verbs, response schema, availability, and HCP01 behavior remain unknown unless separately corroborated:

| Name | Template |
|---|---|
| `FETCH_RTSP_STREAM` | `/stream-manager/api/%1$s/sp/%2$s/stream/unit/%3$s/device/%4$s?timestamp=%5$s&type=%6$s&streamSourceCamera=%7$s&deviceType=%8$s` |
| `FETCH_SHADOW_ATTRIBUTE` | `/unit-entity-management/api/%1$s/sp/%2$s/devices/%3$s/deviceshadow` |
| `REQ_UPDATE_MULTIPLE_ATTRIBUTE` | `/unit-entity-management/api/%1$s/sp/%2$s/units/%3$s/entities/%4$s/devices/%5$s/shadow` |
| `UPDATE_SHADOW_ATTRIBUTE` | `/unit-entity-management/api/%1$s/sp/%2$s/units/%3$s/entities/%4$s/devices/%5$s/shadow/attribute` |
| `UPDATE_SHADOW_COMMAND_ATTRIBUTE` | `/unit-entity-management/api/%1$s/sp/%2$s/units/%3$s/entities/%4$s/devices/%5$s/command` |
| `GET_LAST_EVENT` | `/control-monitor/api/%1$s/sp/%2$s/lastEvent` |
| `REQ_VMS_EVENTS` | `/vms/api/%1$s/sp/%2$s/units/%3$s/devices/%4$s` |

The method `ObotApi.getOOIEvents` (`24533`) has an actual GET-style annotation (`Lki/f`, conventional Retrofit obfuscated GET, route `/control-monitor/api/v1/sp/{spId}/unit/{unitUUID}/ooi-events`) and declares `spId/unitUUID` path values; `Subscriber-Key/User-UUID/Token-Type/Source-Device-Id` header values; `deviceUUID/recoUUID/fromTimeStamp/toTimeStamp/objectType/records` query values. The semantic GET identification is inferred from the annotation family's consistent conventional mapping, not a network capture.

## Reconstruction limits and remaining work

- The supplied artifact is a base split. `DeviceManager`, `ControlMonitor`, `M_StreamingManager`, and `SimpleMqttClient` contain native methods implementing cloud/control/streaming behavior. Their code cannot be reconstructed from their declarations; obtaining the original required ABI split would resolve an evidence gap, without implying runtime success.
- No account or HCP01 runtime evidence was available. Device declaration enums, event timestamp units/retention, stream authorization/lifecycle, live command acknowledgement, transport choices, firmware variation, and cloud feature entitlements remain unverified.
- The local readers are bounded format parsers, not JADX or a Dalvik verifier. They decode the ASCII selectors used above and retain raw words/offsets for audit. They do not reconstruct arbitrary control flow or prove enforcement.
- Only ordinary authenticated API interoperability and device feature mapping were investigated. No cryptographic internals, secret extraction, authentication bypass, or pinning bypass was pursued.
