# Privacy request correction, 0.4.2

The owner's 0.4.1 diagnostics report HTTP 400 for `cameraFunction/state`; other controls, event-history delivery and local clip saving work. The integration omitted a field that the shipped privacy helper serializes. This corrects the earlier three-field reconstruction in the native findings and 0.4.0 control report.

## Observed request

```text
PUT /unit-entity-management/api/v1/sp/{sp}/units/{unit}/entities/{entity}/devices/{device}/shadow/attribute
```

```json
{"serviceName":"cameraFunction","attributeName":"state","attributeValue":"disable","instanceId":0}
```

Privacy on selects `disable`; privacy off selects `enable`. The final field is an integer in both cases. The existing authenticated client and complete discovered camera binding are retained.

## Static anchors

Source APK SHA-256: `17cf702e67cfa9c0dfa3c12d5b1c1bc8ae7cf79af24cc26c1f0f8177f454e87b`. Matching ARM64 `libcore-main.so` SHA-256: `62b41717f923d2f6f40325bd5b349f2e6b8cc8c864fbffa8121b4f9ef08f3fb9`.

- DEX `classes2.dex`, `i6/m5.S6`, code offset `5673548`: PCs 3–14 load the device, unit and entity identifiers; PCs 15–18 unbox the boolean; PC 19 loads integer zero; PC 20 calls `ControlMonitor.sendCameraFunctionCommand(String,String,String,boolean,int)` with that zero as its final argument.
- Native `hero::ControlMonitor::sendCameraFunctionState`, ELF entry `0xf4b24`: `0xf4b4c` preserves integer argument `w5` in `w24`. The on/off branches join at `0xf4dd4`.
- `0xf4de8–0xf4df0` constructs a JSON integer from `w24`; `0xf4df4–0xf4e00` indexes the same root body with the global at `0x43f000`; `0xf4e04–0xf4e08` assigns that integer. The existing initializer trace establishes this global as `instanceId`.
- `0xf4e40–0xf4e48` serializes the completed root body. The previously established request dispatch at `0xf4e94` uses PUT. The route and enable/disable polarity remain as established in [native findings](native-findings.md).

REA parent dossier: `ev_6108a33ab9de43ed278e6735a531634bd69a6cf47cc72779b0481fafc43c0ab9`; retained assembly view: `ev_f3aafabfddc7b1de43b04cea6873ab9390f703e08fd57d64a6902d7c159f4e12`. Hopper groups the containing procedure under `getServiceAttributeUpdateUrl` at `0xf4848`; the cited instruction addresses, ELF symbol entry and bytes establish the privacy body. Caller reconciliation hit its retention budget, so a complete native call graph is not claimed. No decompiler body was used to infer missing fields.

The machine-readable [selected anchors](privacy-request-anchors.json) preserve the direct DEX instructions, native assembly and prior key-initializer observation. DEX decoding uses the existing bounded offline reader because the Android/JADX provider was unavailable in the original investigation. Those observations are separate from REA-native evidence.

## Implementation and limits

Version 0.4.2 includes `instanceId:0` for privacy on/off through the same four-field writer used by working generic controls. Invalid privacy values remain rejected. The request is sent once; there is no alternate-body retry. State continues to come from the camera's reported shadow, and the existing media-stop behavior is retained.

The request correction is established statically and covered by offline tests. The observed HTTP 400 is consistent with the missing field, but Qubo's error body was not collected and current-server acceptance still needs the owner's camera test. No APK, native library, camera or account was executed/contacted for this investigation; no cryptographic internals were investigated.
