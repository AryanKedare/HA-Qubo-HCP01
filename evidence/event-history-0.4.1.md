# Native event-history correction, 0.4.1

The owner's current 0.4.0 diagnostics show an authenticated monitor connection with 761 selected-camera messages: 750 `streamControl`, 11 `systemDiagnosis`, zero `recordingControl`. The last detection status is `waiting`; no event reached timestamp filtering. The OOI history fallback reports `QuboCommandError`. Manual notification actions reach all selected phones. These observations identify missing event delivery and a failed fallback, without establishing why this camera omits live recording messages.

## Native dashboard request

The supplied Qubo 3.3.76 base APK SHA-256 is `17cf702e67cfa9c0dfa3c12d5b1c1bc8ae7cf79af24cc26c1f0f8177f454e87b`. Its matching ARM64 `libcore-main.so` SHA-256 is `62b41717f923d2f6f40325bd5b349f2e6b8cc8c864fbffa8121b4f9ef08f3fb9`.

`hero::ControlMonitor::EventHistory::getEventHistoryUrlPath`, VA `0x106d3c`, constructs:

```text
GET /control-monitor/api/v1/sp/{sp}/event-history
```

`getEventHistoryFromCloud`, VA `0x106eec`, adds the selected camera's query fields:

| Query | Construction anchor |
|---|---|
| `deviceUUID` | `0x1070b0`, literal at `0x6bcfa` |
| `unitUUID` | `0x107110`, literal at `0x51538` |
| `entityUUID` | `0x107170`, literal at `0x6e1a6` |
| `fromDate` | `0x1071f0`, literal at `0x719ac` |
| `toDate` | `0x107270`, literal at `0x51543` |
| `priority`, if nonempty | `0x107300`, literal at `0x5b420` |
| `records`, if positive | `0x10735c`, literal at `0x6cd30` |

The path literals are `/control-monitor/api/v1/sp/` at `0x54c1e` and `/event-history` at `0x54c3a`. The request passes HTTP enum 3 at `0x1074c0` to `RestClientHelper::sendHttpRequest` at `0x1074cc`. The earlier dispatcher evidence maps enum 3 to `RestClient::Connection::get` at `0x282554`.

The date query values are milliseconds. When a bound is supplied but the end is zero, the native path takes `std::__ndk1::chrono::system_clock::now()` at `0x1071c0` and divides its duration by 1000. [libc++ declares that duration as microseconds](https://github.com/llvm/llvm-project/blob/main/libcxx/include/__chrono/system_clock.h). Milliseconds are derived from that declaration and the native arithmetic; no live timestamp was captured.

REA retained URL dossier: `ev_183213c79fd891730c34634f16075c06d6bb1c19d13790d91bde4ce5add5f68e`; request dossier: `ev_328b09239b8e8c748de274180b6dec8ac9756b2c11d63ec3d553984ffbbf7d82`. Provider: Hopper through REA. Pseudocode/assembly are static provider representations. Caller reconciliation hit its retention budget, so those native relationship lists are incomplete.

## Active Java caller and response shape

The bounded manual DEX instruction scan identifies the cloud branch of `classes2.dex`, `Li6/m5$v0;->a(Ljg/k;)V`, code offset `5603484`. PC 56 (`0x55811c`) calls native `ControlMonitor.fetchEventHistory(deviceUUID, fromLong, toLong, priority, records)`. This path logs the dashboard tag and receives `ResponseStatus.body`.

PCs 101/103 (`0x558176`/`0x55817a`) construct a **root `JSONArray`** from that body. Each row supplies `deviceUUID` (PC 123) and `timestamp` (PC 131). The caller iterates `services` (PCs 155–177), reads each service's `instanceId`, and copies its `events` JSON into the flattened `RawEvent.eventJSON` (PCs 199–209).

The following is a synthetic schema example, not a captured response:

```json
[
  {
    "deviceUUID": "camera",
    "timestamp": 1798050600000,
    "services": {
      "recordingControl": {
        "instanceId": "0",
        "events": {
          "stateChanged": {"record": "start", "cause": "PERSON_DETECTED"}
        }
      }
    }
  }
]
```

The integration now accepts those native service-event rows alongside the already supported flattened RawEvent shape. It also accepts the `stateChanged.parameters` envelope normalized by the pinned MQTT client. Device filtering, positive person/motion causes, valid timestamps and record-stop rejection still apply.

The earlier `/unit/{unit}/ooi-events` route is declared on `ObotApi`; the bounded direct-invoke scan did not find a caller. That negative result is limited to this supplied DEX coverage. It does not establish that the endpoint never exists, but it does not identify it as this dashboard's history call.

## Adapter behavior and limits

The adapter requests a 15-minute overlapping window with a 200-record limit, validates the root array and rejects oversized/unestablished response envelopes. Those bounds are implementation choices, not recovered app constants. Requests use the existing client's authentication, TLS and renewal behavior; no new credential or server-address mechanism was added.

History now emits fresh events from its first successful poll. The tracker's startup watermark already excludes earlier rows; the old extra first-poll suppression could discard a legitimate new event. MQTT/history deduplication retains the original event identity.

The default poll interval remains 60 seconds (30–300 configurable). A fallback alert can be delayed by that interval. Local clips start at HA event delivery and have no prebuffer. Live monitor subscriptions are unchanged; this change does not add image recognition or manufacture a person event from stream/status traffic.

No Qubo account, camera, APK or native library was executed during the analysis/tests. The request contract and synthetic regressions do not prove current-cloud acceptance. The owner must test a fresh person alert after installing 0.4.1. Diagnostics now expose fixed history status, numeric HTTP failure status, last response row count and cumulative emitted history events, with no raw responses, IDs, stream URLs or credentials.
