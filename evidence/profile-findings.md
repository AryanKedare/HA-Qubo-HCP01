# APK asset findings: Qubo HCP01 Cam 360

This report describes static packaged JSON declarations. It does not claim that a camera executed any command or emitted any event. Evidence IDs `APK-ASSET-*` identify ordinary local JSON parsing, not REA tool Evidence. The source APK SHA-256 is `17cf702e67cfa9c0dfa3c12d5b1c1bc8ae7cf79af24cc26c1f0f8177f454e87b`.

## Search boundary and validation

All 266 metadata JSON files below `assets/app` outside `ui` parsed successfully. The corpus contains 64 canonical device profiles, 45 service configurations, 32 trigger configurations, 55 commissioning configurations, 32 mode service files, and 32 mode default files. An additional `device/attributes.json` provides global value labels. One noncanonical HCO01 backup file was excluded from model counts; 537 UI images/animations were outside this metadata analysis. [APK-ASSET-001]

The catalog is `work/profile-catalog.json`. It records APK member paths, JSON pointers, source hashes, exact service/action declarations, and inferred Home Assistant mappings. No live cloud request, device connection, application execution, credential recovery, or cryptographic analysis was performed.

## HCP01 identity and declared behavior

`device/HCP01_Device.json` identifies `productName=ptzCamera`, `productDisplayName=Cam 360`. There are 20 settings rows, 14 visible. `products/HCP01_Commissioning.json` agrees on identity and declares `modelNo=HCP01`, `version=1.0`, manufacturer QUBO (key literally `manufature`), and numeric `protocol=1`. The meaning of 1 is not established by these assets. [APK-ASSET-002, APK-ASSET-007]

The following settings rows are observations of UI metadata. Readability and writability here do not establish network routes or valid payloads. Pointers are relative to `assets/app/device/HCP01_Device.json`.

| Pointer | UI title | Declared service.attribute | Visibility / implications |
|---|---|---|---|
| `/displayList/0` | Privacy Mode | `cameraFunction.state` | visible; depends on operational state |
| `/displayList/1` | Recording & Notification | `aisetting.state` | visible; depends on operational state |
| `/displayList/2` | Recording Indication | `recordingConfig.LEDState` | visible |
| `/displayList/3` | Recording Settings | `recordingConfig.triggerEventType` | hidden |
| `/displayList/4` | Notification Settings | `recordingNotification.state` | hidden |
| `/displayList/5` | Security Zone | `maskZone.state` | hidden; not writable in this row |
| `/displayList/6` | Motion Tracking | `motionTracking.enabled` | hidden; depends on operational state |
| `/displayList/7` | Face Mask Detection | `faceMaskDetection.faceMaskDetection` | hidden |
| `/displayList/8` | Rotate Image | `videoRotation.rotation` | visible; reverse_attribute_api; depends on operational state |
| `/displayList/9` | Recording Indication | `recordingConfig.LEDState` | hidden; duplicate of LED row 2 |
| `/displayList/10` | Storage | `storageSpace.storageSpace` | visible |
| `/displayList/11` | Wifi Settings | `wifiSettings.SSIDName` | visible |
| `/displayList/12` | Works With Alexa | `alexaAuthorization.state` | visible |
| `/displayList/13` | Night Vision | `nightModeControl.mpc_nightMode` | visible; depends on operational state |
| `/displayList/14` | Time Zone | `timeZoneSetting.offSet` | visible; depends on operational state |
| `/displayList/15` | ONVIF Info | `onvifInfo.onvifInfo` | visible |
| `/displayList/16` | About Device | `deviceInfo.deviceInfo` | visible |
| `/displayList/17` | Restart Your Device | `deviceReboot.commands` | visible |
| `/displayList/18` | Audio Boost | `audioBoost.audioBoost` | visible |
| `/displayList/19` | Remove Device | `deviceInfo.deviceInfo` | visible |

`Privacy Mode` has `cameraFunction.state` and placeholder `enable`, while the service and mode files call that same field `Camera State`. The subtitle says privacy turns off the camera and recording. This does not resolve whether a Home Assistant privacy switch must invert the wire state. Read the actual command-building code or verify on the device before choosing a polarity. `videoRotation.rotation` explicitly uses `reverse_attribute_api`, so its conversion also needs code evidence. [APK-ASSET-002, APK-ASSET-003, APK-ASSET-005]

Several writable UI rows are navigation hooks: `storageSpace.storageSpace`, `onvifInfo.onvifInfo`, `deviceInfo.deviceInfo`, and `audioBoost.audioBoost` do not by themselves define wire attributes. The About row and Remove Device row use the same service/attribute pair, demonstrating why `isWritable=true` alone cannot safely generate commands. The ONVIF label establishes a settings entry, not enabled ONVIF support or a usable stream URL. [APK-ASSET-002]

## HCP01 declared service/action surface

Source: `assets/app/services-configuration/HCP01_Services.json`. These are 8 declarations, with read/write flags, not a complete firmware schema. [APK-ASSET-003]

| Pointer | Service.attribute | Read / write | Action details |
|---|---|---|---|
| `/services/0` | `recordingConfig.triggerEventType` | True / True |  |
| `/services/1` | `recordingControl.record` | True / True |  |
| `/services/2` | `cameraFunction.state` | True / True |  |
| `/services/3` | `playAudio.playAudio` | False / True | `paramterName=play`; `type.name=audio` |
| `/services/4` | `textToSpeech.speak` | False / True | `paramterName=sentence`; `type.name=message` |
| `/services/5` | `playCmsAudio.cmsContentUuid` | False / True | `paramterName=play`; `type.name=lullaby` |
| `/services/6` | `playAudio.playAudio` | False / True | `paramterName=play`; `type.name=siren` |
| `/services/7` | `textsms.command` | False / True | `type.name=message` |

`playAudio.playAudio` appears twice, once for audio and once for siren. A map indexed only by service/attribute would lose this distinction. The parameter key is literally misspelled `paramterName`. Accepted argument structures, audio IDs, siren start/stop values, recording values, CMS discovery and permissions are not defined here. `textsms.command` appears to request a mobile notification; treating it as Home Assistant notify would require its actual server contract. [APK-ASSET-003]

The only exact command-like setting triplet in the focused device profile is `deviceReboot.commands=reboot` at `/displayList/17`. The HTTP/MQTT envelope is not established by that declaration. Do not execute it as part of setup or discovery. [APK-ASSET-002]

## HCP01 detection and event templates

Source: `assets/app/triggers-configuration/HCP01_Triggers.json`. There are 12 trigger templates. Only motion and person are visible in this packaged UI. Hidden templates are not evidence that HCP01 firmware or the account supports the associated feature. `paramOperator=0` is consistently present, but its evaluation semantics are not established. [APK-ASSET-004]

| Pointer | Service / event / attribute | Exact value | Visible |
|---|---|---|---|
| `/triggers/0` | `recordingControl` / `stateChanged` / `cause` | `COMMAND` | False |
| `/triggers/1` | `recordingControl` / `stateChanged` / `cause` | `NoRecording` | False |
| `/triggers/2` | `recordingControl` / `stateChanged` / `cause` | `MOTION_DETECTED` | True |
| `/triggers/3` | `recordingControl` / `stateChanged` / `cause` | `BABY_CRYING_DETECTED` | False |
| `/triggers/4` | `recordingControl` / `stateChanged` / `cause` | `PERSON_DETECTED` | True |
| `/triggers/5` | `recordingControl` / `stateChanged` / `cause` | `FACE_MASK_NOT_DETECTED` | False |
| `/triggers/6` | `recordingControl` / `stateChanged` / `cause` | `PET_DETECTED` | False |
| `/triggers/7` | `recordingControl` / `stateChanged` / `cause` | `OBSTRUCTION_DETECTED` | False |
| `/triggers/8` | `recordingControl` / `stateChanged` / `cause` | `BREACH_DETECTED` | False |
| `/triggers/9` | `ooiService` / `objectOverObjectFound` / `objectTypeFirst` | `Pet` | False |
| `/triggers/10` | `ooiService` / `ooiStateChanged` / `lastActivity` | `Inert` | False |
| `/triggers/11` | `ooiService` / `ooiStateChanged` / `recognizedUUID` | `` | False |

Use event/device-trigger designs for detections until reset semantics are known. A binary sensor held true after a single event would invent persistent state. Event delivery transport, timestamps, replay/deduplication behavior, reset messages and account entitlements need separate code or runtime evidence.

## HCP01 modes and values

`modes/ModeSupportedDevices.json#/modeSupportedDevices/8` includes HCP01. `modes/device/HCP01_Service.json#/services` lists `recordingConfig.triggerEventType`, `recordingNotification.state`, `cameraFunction.state`, and hidden `babyMonitoring.state`. [APK-ASSET-005]

Home, Away, and Night are **identically initialized** in `modes/modeConfig/HCP01_Modes_Config.json#/modeConfiguration`: each applies `recordingConfig.triggerEventType=personDetected`, `recordingNotification.state=Person`, `babyMonitoring.state=enable` (hidden), and `cameraFunction.state=enable`. Every command declares `instanceId=0`, `type=attributes`. These are packaged templates, not account settings or distinct camera modes. Exposing three modes with inferred behavior would be incorrect. [APK-ASSET-005]

`device/attributes.json` contains global display translations for `enable`, `disable`, `auto`, `motionDetected`, `personDetected`, `NoRecording`, `HIGH_SENSITIVITY`, `MEDIUM_SENSITIVITY`, `LOW_SENSITIVITY`, and the display variants `Motion`, `Person`, `None`. It also includes audio-boost label candidates `1.0`, `2.0`, `3.0`, `4.0`. These translations do not define which values each HCP01 attribute accepts. Preserve exact case and types. For example, `personDetected`, `PERSON_DETECTED`, and `Person` are different strings in recording settings, event causes, and notification settings respectively. [APK-ASSET-002, APK-ASSET-004, APK-ASSET-005, APK-ASSET-006]

## Home Assistant mapping proposals (design inferences)

| Feature | Suggested entity/action | Condition before enabling |
|---|---|---|
| Camera enabled / privacy | Switch | Verify polarity; never toggle while discovering |
| Recording LED | Configuration switch | Verify on/off literals; deduplicate rows 2 and 9 |
| Night vision | Configuration select | Verify valid values for `mpc_nightMode`; global labels only suggest enable/disable/auto |
| Image rotation | Configuration switch/select | Verify reverse conversion and angle/boolean representation |
| Motion tracking | Configuration switch | Hidden capability; require actual firmware capability/state |
| Recording trigger and Qubo notification preference | Configuration select(s) | Obtain complete per-attribute schema and preserve Qubo notification behavior |
| Motion/person detection | Event entity/device triggers | Establish authenticated event subscription, delivery and deduplication |
| Camera recording | Camera recording action or switch | Verify actual command payload and persistence |
| Siren/audio/TTS/lullaby | Siren or explicit service actions | Verify type-specific payload, stop command and content authorization |
| Restart | Diagnostic button, disabled by default | Verify command envelope; do not invoke automatically |
| Home/Away/Night | Account select or scenes | Read actual account mode API and settings; do not copy identical packaged defaults |
| Video/snapshot/PTZ/talkback/playback | Camera and related actions | No transport, stream URI or payload is defined by this metadata scope |

Wi-Fi changes, device removal, factory reset, SD-card formatting and account/media deletion should not be inferred from navigation rows or included in discovery. HCP01 has a visible device-removal row and onboarding reset instructions; these are distinct from normal status/control APIs. [APK-ASSET-002, APK-ASSET-007]

## Broader catalog and reconstruction limits

Family counts below are design classifications inferred from model identifiers and product names; they are not claims of firmware compatibility. [APK-ASSET-001]

| Family | Profiles | Models |
|---|---:|---|
| air_purifier | 8 | HPH01, HPH02, HPH03, HPH04, HPH05, HPH06, HPH07, HPH08 |
| camera | 25 | HCB01, HCI01, HCM01, HCO01, HCO04, HCO06, HCO07, HCP01, HCP02, HCP03, HCP04, HCP05, HCP06, HCP07, HCP10, HCP11, HCP12, HCP14, HCP15, HCP16, HCP17, HCP18, HCP19, HCP21, HCP22 |
| display | 1 | HDT01 |
| hearable_glasses | 1 | HHF01 |
| heater | 1 | HRH02 |
| hub | 2 | HBH01, HHL01 |
| light | 3 | HBW01, HLB01, HLB10 |
| lock | 10 | HLM01, HLM02, HLM04, HLM05, HLM07, HLM08, HLM09, HLM10, HLR01, HLW01 |
| plug | 3 | HSP01, HSP02, HSP10 |
| sensor | 7 | HDS01, HEB01, HGS01, HMS01, HSA01, HVS01, HWL01 |
| video_doorbell | 3 | HCD01, HCD04, HCD05 |

HSP01 service configuration declares `switchControl.power` and read-only `powerMeasurement.consumption`. HSP02/HSP10, HLB01/HLB10, HPH01–08 and HRH02 declare `lcSwitchControl.power`. HPH01–03 mode files instead identify `productName=smartPlug`, with `switchControl.power`; their templates appear copied from a plug. Do not merge those blindly with purifier state. Other model-name discrepancies appear in the catalog under APK-ASSET-008, including camera-generation aliases.

For locks, packaged setting rows include master/admin PIN changes, user profiles, silent mode, passage mode and gateways, but there are no lock service configuration files in this scope. No unlock protocol, BLE behavior or credential operation was inferred. For sensors, schemas identify contact, motion/occupancy, vibration, smoke, gas and water-leak labels. Battery placeholders such as `OK` are not percentages. Read-only and hidden declaration flags do not demonstrate live cloud availability.

The assets do not establish authentication, device discovery routes, commands envelopes, cloud state refresh, offline behavior, streaming, PTZ, SD/cloud playback, subscriptions, notifications, provisioning protocol, or feature enforcement. The parent investigation must use actual code and a user-authorized device/account to close those gaps. No entire-app parity claim is supported by this asset pass.

## Evidence index

Each ID is backed by hashes and JSON pointers in `profile-catalog.json`:

- **APK-ASSET-001** — Scoped inventory and JSON validation.
- **APK-ASSET-002** — HCP01 settings UI declarations.
- **APK-ASSET-003** — HCP01 service/action declarations.
- **APK-ASSET-004** — HCP01 event trigger templates.
- **APK-ASSET-005** — HCP01 Home/Away/Night scene defaults and mode service declarations.
- **APK-ASSET-006** — Global value labels.
- **APK-ASSET-007** — HCP01 commissioning UI state machine.
- **APK-ASSET-008** — Cross-profile metadata inconsistencies.
