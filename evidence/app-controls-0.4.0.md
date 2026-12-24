# HCP01 control contracts: caller tracing correction

**The current camera dashboard writes generic settings with PUT `/shadow/attribute` and a four-field DTO.** The integration's `{service, attributes, instanceId}` body to `/shadow` follows a different shipped helper; it was not the V2 dashboard's setting path. **Privacy correction in 0.4.2:** its dedicated helper also includes `instanceId`; the earlier three-field description was incomplete. See [the corrected trace](privacy-0.4.2.md).

Sources: Qubo 3.3.76 base APK SHA-256 `17cf702e67cfa9c0dfa3c12d5b1c1bc8ae7cf79af24cc26c1f0f8177f454e87b`; matching ABI split; `libcore-main.so` SHA-256 `62b41717f923d2f6f40325bd5b349f2e6b8cc8c864fbffa8121b4f9ef08f3fb9`. Existing REA artifact Evidence IDs: `ev_1667c47eb68636c6e427a530318c5fba35491b07477a5bbc78c1606c8021843b`, `ev_1b3fc94bd76ae087127324165b96f61b9cd91b1f8cbe8f7bebce3538d6fd2aab`. These new findings are manual DEX/ELF observations, not REA native decompilation. No app, library, camera, or cloud request was executed. The local analysis record `control-contract-evidence.json` retains bounded raw instruction anchors; the locations below identify the reproducible sites. `APK-CONTROL-*` below are local labels.

## APK-CONTROL-001: generic camera attribute writes

```text
PUT /unit-entity-management/api/v1/sp/{sp}/units/{unit}/entities/{entity}/devices/{device}/shadow/attribute
```

```json
{"serviceName":"recordingConfig","attributeName":"triggerEventType","attributeValue":"personDetected","instanceId":0}
```

The example uses a confirmed app value. Use the same flat schema for other generic camera settings, with string `attributeValue`; retain discovered unit/entity/device binding and established authentication. No `handleName` or topic is part of this request.

Trace: `DashBoardFragmentV2.T9`/`ka`/`la`/`ma` → `s7/L.U2` → `s7/C.l0` → `i6/q5.l0` implemented by `i6/m5.l0` → `i6/V4.a` → `i6/m5.Ja` → `ControlMonitor.sendCameraGenericCommand(deviceUUID, unitUUID, entityUUID, service, attribute, value, 0)`.

`classes2.dex` method `49272`, `m5.Ja`, code offset `5750052`, PCs 3–19 read those device identifiers and invoke the native method. `libjni-main.so` `ControlMonitorJni::sendCameraGenericCommand` at VA `0x40b20` calls C++ `sendGenericAttributeState` at `0x40ee8`. In `libcore-main.so`, `sendGenericAttributeState` starts at `0xf5cd4`:

- `0xf5df4` invokes `getCamerafunctionStateUrl`, the previously established `/shadow/attribute` URL builder at `0xf45f8`.
- `0xf5e50–0xf5ef0` assign `serviceName`, `attributeName`, `attributeValue`, and integer `instanceId` to one root JSON object. The globals are `0x440230`, `0x440248`, `0x440260`, and `0x43f000`; their ASCII initialization was established in the previous native evidence.
- `0xf60a4` invokes `RestClientHelper::sendHttpRequest` with method enum 2 (PUT), operation 128. The previous dispatcher trace maps enum 2 to `Connection::put`.

**Privacy uses the same four-field DTO:** `{serviceName:"cameraFunction", attributeName:"state", attributeValue:"enable"|"disable", instanceId:0}`. Its dedicated native helper adds `instanceId` after its boolean branches join; `disable` means privacy on/camera off. This corrects the initial incomplete body trace.

An older settings path, `DeviceSettingActivity.W9` (code offset `4930996`), builds `{devices:{deviceUUID,services:{service:{instanceId,attributes:{attribute:value}}}}}` and sends it through `ControlMonitor.sendCommandFromUI`. Its presence does not justify replacing the V2 dashboard's verified flat write with an inferred REST bridge.

## APK-CONTROL-002: detection recording mode

`recordingConfig/triggerEventType` is **one enum value**, with exact spellings:

| Selection | Value |
|---|---|
| Motion | `motionDetected` |
| Person | `personDetected` |
| Off | `NoRecording` |

There is no delimiter, list, or bit mask in these callers. `classes2.dex` `DashBoardFragmentV2.ka/la/ma`, methods `34710/34713/34716`, code offsets `4139848/4140220/4140656`, pass those values to `s7/L.U2` with service `recordingConfig`, attribute `triggerEventType` (PCs 37–44). Doorbell models branch to `vdbTriggerEventType`; HCP01 takes the ordinary attribute branch.

`classes3.dex` `RecordingPreferencesActivity.onMotionSelected/onPersonSelected`, methods `22986/22988`, code offsets `2595128/2595632`, write the selected single mode; deselecting it writes `NoRecording`. App analytics explicitly distinguish switching from Person to Motion.

Recommendation: a three-option recording/detection-mode select, or mutually exclusive Person/Motion switches. Turning off an already-off switch should leave the other active mode unchanged. These are camera recording-trigger settings, separate from HA notification delivery.

## APK-CONTROL-003: tracking, intruder response, indicator, Wi-Fi name

| Feature | Binding | Values / interpretation | Anchor |
|---|---|---|---|
| Motion tracking | `motionTracking/enabled` | String `true` / `false` | Dashboard `T9`, method `34652`, code `4132480`, PCs 23/25 and 149–159; reported state uses `Boolean.parseBoolean` in `ua` PC 293. |
| Intruder alarm response | `intruderAlarmControl/intruderAlarm` | `enable` / `disable`; enable configures the person-triggered response, not an immediate siren command | Dashboard `ua`, method `34796`, code `4143596`, PCs 310–344 compare the reported value with `enable`; bundled camera profiles such as `HCP10_Device.json` initialize it to `disable`. |
| Recording indicator | `recordingConfig/LEDState` | `enable` / `disable`, not boolean strings | `EventRecordingsActivity.onRecordingIndication`, method `41685`, code `5009168`, PCs 60/64 choose values; PCs 67/71 bind the service/attribute. HCP01's profile also uses `enable`. |
| Wi-Fi network name | `wifiSettings/SSIDName` | Read reported string; sensor only | `DeviceSettingAdapter.k0`, method `41486`, code `4987388`, PCs 12/28 select the exact service/attribute and return its value. |

Intruder response is absent from the bundled HCP01 device profile, though the shared app knows it. Expose it when runtime reported attributes/capabilities support it; shared code does not establish support or an entitlement on every HCP01 firmware. Hidden profile visibility is a UI declaration, not proof a reported runtime capability is unusable.

## APK-CONTROL-004: cloud reboot without `handleName`

```text
PUT /unit-entity-management/api/v1/sp/{sp}/units/{unit}/entities/{entity}/devices/{device}/command
```

```json
{
  "payload": {
    "devices": {
      "deviceUUID": "<device>",
      "services": {
        "deviceReboot": {
          "commands": {
            "reboot": {"instanceId": 0, "parameters": {"": ""}}
          }
        }
      }
    }
  },
  "topic": "/control/<unit>/<device>/deviceReboot"
}
```

The unusual empty-string parameter entry is the exact cloud-constructor output, not a proposed placeholder normalization. `DeviceSettingActivity.o4`, method `41369`, code `4938112`, PCs 3930–4017, builds the topic from unit/device UUID, calls `Bb/g.i(topic, deviceUUID, "", "deviceReboot", "reboot", "")`, then calls `i8/D.U1(unit, entity, device, true, body)`. The builder `classes3.dex` `Bb/g.i`, code `1273796`, inserts its final/third string arguments as the parameter key/value (PC 10), adds integer `instanceId:0`, wraps `commands`, `services`, `devices`, `payload`, and `topic`, and never inserts `handleName`.

`i8/D.U1`, method `50510`, code `5786516`, forwards to `i8/C.O1`; this is the same command repository family already traced for PTZ. The previously established command builder explicitly chooses PUT `/command`.

A separate protocol==6 branch at PCs 3901–3925 invokes the generic local helper with `{"parameters":{},"instanceId":0}`. Keep the cloud branch and alternate protocol distinct; do not retry an alternative command body after a rejected reboot. The HA reboot entity can depend on complete discovered binding and camera availability, without requiring `extra_data.handleName`.

## Recommended implementation changes and limits

1. Change generic property requests to the verified four-field flat DTO on `/shadow/attribute`; include the same `instanceId:0` in privacy requests (corrected in 0.4.2).
2. Expose the exact recording-mode values even when the SDK omits enum metadata, provided the attribute is actually reported. Use explicit dialects for tracking, alarm response, and LED.
3. Use the exact cloud reboot envelope above and remove the unrelated handle-name requirement. Add a read-only Wi-Fi SSID sensor from the reported attribute.
4. Validate requests with contract tests, then verify physical effects on the user's camera. Static construction cannot establish cloud acceptance, acknowledgement timing, firmware support, or plan entitlements.

TLS and authentication behavior remain unchanged. No cryptographic internals or secrets were investigated. These findings guided the separately implemented and offline-tested 0.4.0 control changes.
