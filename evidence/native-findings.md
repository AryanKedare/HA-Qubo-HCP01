# Matching ABI split: HCP01 native request findings

This follow-up supersedes the earlier base-only conclusion that the required ABI artifact was unavailable. The base APK omits native code, but its original folder contains the matching `config.arm64_v8a.apk`. No APK, device, cloud, or native library was executed.

The ABI manifest declares `com.hero.iot`, versionCode `776`, split `config.arm64_v8a`, and splitTypes `base__abi`. The package `manifest.json` identifies the same base and ABI companion. These declarations establish a matching package candidate; APK signer equivalence was not separately checked.

- ABI APK SHA-256: `c2fa2521c09157d7cd058ca276df5c2424cf05bfeb64f86945a1293306929663`
- REA ABI artifact Evidence: `ev_1b3fc94bd76ae087127324165b96f61b9cd91b1f8cbe8f7bebce3538d6fd2aab`
- `libcore-main.so` SHA-256: `62b41717f923d2f6f40325bd5b349f2e6b8cc8c864fbffa8121b4f9ef08f3fb9`

Only eight relevant core/JNI/REST libraries were extracted to `work/apk-native`. LLVM `objdump` 21 recognizes the ELF64 little-endian AArch64 image and recovers dynamic symbols and assembly. REA's Hopper provider first used a wrong default launcher location; supplying the installed launcher via scoped `HOPPER_LAUNCHER_PATH` resolved that location error, but the provider then failed at launch. No successful native REA session or snapshot was established. The evidence below is manual static evidence, **not REA native decompilation**.

Machine anchors, raw instruction words, file offsets, literal locations, selected initialization instructions, and boundaries are in `evidence/native-protocol.json`. `APK-NATIVE-*` are local labels, not REA Evidence IDs.

## PUT semantics are confirmed

`hero::RestClientHelper::sendHttpRequest` at VA `0x282178` saves the incoming `hero::httpMethod` argument `w3`. At `0x2823bc`, it reloads that value and dispatches:

| Enum | Static target |
|---|---|
| 1 | `RestClient::Connection::post`, call `0x282508` |
| 2 | `RestClient::Connection::put`, call `0x282428` |
| 3 | `RestClient::Connection::get`, call `0x282554` |
| 4 | `RestClient::Connection::del`, call `0x282484` |

This is normal HTTP operation selection. Security-connection routines and cryptographic implementations were not inspected.

## Generic service property updates use `/shadow`

`hero::ControlMonitor::sendUpdateServiceAttribute`, VA `0xf6d2c`, size `0x16f0`, constructs this root body:

```json
{
  "service": "<serviceName>",
  "attributes": {"<attributeName>": "<attributeValue>"},
  "instanceId": 0
}
```

This example shows the reconstructed schema with synthetic placeholders. The attribute object is parsed from the caller's JSON string. It is not a nested AWS desired/reported state document.

The code assigns a service string at `0xf6f08–0xf6f20`, assigns parsed JSON at `0xf6f34–0xf6f74`, and assigns an integer instance ID at `0xf6f88–0xf6fa0`. Its keys are local static `std::string` objects initialized from ordinary ASCII constants:

| Global | Key | Static initialization source |
|---|---|---|
| `0x43fbb0` | `service` | Immediate bytes `serv` and overlapping `vice`, initialization instructions `0xfff50–0xfff9c` |
| `0x43f018` | `attributes` | Literal `0x6e070`; copy instructions `0xfed68–0xfed90` |
| `0x43f000` | `instanceId` | Literal `0x5c634` first eight bytes plus `Id` suffix; instructions `0xfeb38–0xfeb44`, `0xfed48–0xfed64` |

`getServiceAttributeUpdateUrl` at `0xf4848` appends:

```text
https://<server>/unit-entity-management/api/v1/sp/<sp>/units/<unit>/entities/<entity>/devices/<device>/shadow
```

Path literal references occur at `0xf4920`, `0xf4934`, `0xf49c4`, `0xf49f4`, `0xf4a24`, and `0xf4a54`. The caller builds `v1` at `0xf6e48–0xf6e58`. `0xf7208` invokes the HTTP dispatcher with `w3=2` (PUT) and operation `w4=132`.

C++ argument mapping from static use is: first string is device UUID, second is service name, third is JSON attributes, integer is instance ID, last string is unit UUID. Entity UUID comes from the located Device object. URL helper parameters are passed and appended in unit/entity/device path order; do not infer path parameter order from the textual C++ signature alone.

`sendUpdateGenericServiceAttribute` at `0xf85c4` independently calls the same dispatcher with method 2 and operation 132 at `0xf89f0`. It was not fully reconstructed.

## Camera privacy uses the four-field `/shadow/attribute` DTO

`hero::ControlMonitor::sendCameraFunctionState`, VA `0xf4b24`, size `0x114c`, uses `getCamerafunctionStateUrl` at `0xf45f8`. That builder contains `/unit-entity-management/api/v1/sp/` and ends with `/shadow/attribute` (literal `0x6e194`, reference `0xf478c`).

Its body contains:

```json
{
  "serviceName": "cameraFunction",
  "attributeName": "state",
  "attributeValue": "<enable-or-disable>",
  "instanceId": 0
}
```

The key objects `0x440230/0x440248/0x440260` are initialized from literal strings `serviceName` (`0x6cc08`), `attributeName` (`0x58362`), and `attributeValue` (`0x6f471`), with stores at `0x100a1c`, `0x100a44/0x100a48`, and `0x100a78/0x100a84`. The service value references the initialized `cameraFunction` string from literal `0x718b3`; the attribute value follows a boolean branch. The DEX finding APK-DEX-002 independently establishes `disable` means camera off/privacy on.

**Correction in 0.4.2:** the earlier trace missed the final field. After both boolean branches join, `0xf4de8–0xf4e08` constructs an integer JSON value from the saved final argument and assigns it under the global at `0x43f000`, initialized to `instanceId`. DEX caller `i6/m5.S6` supplies zero. See [the complete privacy correction](privacy-0.4.2.md) for REA evidence and coverage limits.

The call at `0xf4e94` passes method enum 2 (PUT) and operation 128. This confirms the flat library DTO and method for camera function. It does not prove that the same endpoint/DTO should be used for every generic camera setting; `/shadow` uses the different `service/attributes/instanceId` schema above.

## Cloud command PUT is also explicit in DEX

`classes2.dex`, `Li6/m5;->ja(m5,String,String,String,String,q)V`, code offset `5739292`, selects literal `PUT` at PC 8 and stores it in the request's method field. PC 36 formats:

```text
/unit-entity-management/api/v1/sp/<sp>/units/<unit>/entities/<entity>/devices/<device>/command
```

PC 94 stores the caller's body string; PC 121 invokes `RestClient.a`. The log label is `sendGenericMqttCommand`. Full raw anchors are in `evidence/dex-command-endpoint-xrefs.json`.

The earlier HCP01 PTZ resource independently proves the UI's service command envelope. The full caller chain from that envelope into this particular REST body remains only partially traced. The native image also has a separately named MQTT publish path; method/route proof does not show which transport a running HCP01 selects.

## Coverage limits

Static request construction is established for the two property paths and the command PUT selector. Authenticated cloud acceptance, device acknowledgement, current firmware capabilities, subscriptions, fresh event timestamps, stream lifecycle, and media compatibility still need runtime verification. OOI/event-history/stream native implementations were not expanded in this bounded pass. No cryptographic-protection internals, secrets, or bypasses were investigated.
