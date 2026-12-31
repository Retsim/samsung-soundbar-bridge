# Architecture

## 1. Goals and constraints

The bridge must make a Samsung HW-K450 usable as a Music Assistant / Home Assistant player while preserving normal remote-control use:

- audio is A2DP and stays owned by BlueZ / PipeWire or PulseAudio / Sendspin Bluetooth Bridge;
- control is Samsung SPP/RFCOMM and is owned by this project;
- the two paths are coordinated through MQTT and a pure state machine;
- restarting the server must never wake the bar or interrupt TV;
- a human using the soundbar remote always wins;
- no unsupported entity is published.

Inputs used for the design:

- [`docs/research/PROTOCOL.md`](research/PROTOCOL.md) — SPP frame format, source IDs, command/response catalogue;
- [`docs/research/FINDINGS.md`](research/FINDINGS.md) — feasibility and open hardware questions;
- Sendspin Bluetooth Bridge source snapshot `0b7070b` (2026-12-18): MQTT publisher, command dispatcher and `bt_commands` lifecycle helpers.

## 2. Why this project is a companion (for now)

Sendspin Bluetooth Bridge already provides:

- BlueZ pairing, A2DP sink profile activation, reconnect/standby/idle policies;
- Sendspin player processes, Music Assistant connection, MPRIS/AVRCP;
- MQTT Discovery with per-player JSON state (`sendspin/<player_id>/state`) and commands (`sendspin/<player_id>/cmd/<command>`), including `set_standby`, `reconnect`, `disconnect`, `set_enabled`, `claim_audio`, `set_power_save`, etc.;
- Home Assistant integration, diagnostics and a web UI.

It does **not** open RFCOMM/SPP sockets (no `RFCOMM`, `BTPROTO_RFCOMM`, `00001101` or SPP profile in its source). Adding Samsung control inside the bridge would mean:

1. coupling vendor-specific command tables and source semantics into the generic Bluetooth player lifecycle;
2. handling a second, independent connection to the same BlueZ device while the bridge owns/paces reconnects;
3. changing the bridge's HA entity contract to avoid duplicate `media_player` entities.

A companion service is therefore the cleanest first step:

- it uses the bridge's **public MQTT contract** only;
- the Samsung driver, protocol and state machine are isolated modules that can later be contributed to the bridge as a vendor control provider (for example a `samsung_spp` lifecycle hook in the per-player daemon) without rewriting the protocol layer;
- if the bridge is not used, the same service works with the Music Assistant **Local Audio** Sendspin client, which also plays on the host A2DP sink (see research `ARCHITECTURE.md`, option B′).

The bridge's future extension points, if contributing upstream:

| Bridge area | Current role | Possible Samsung hook |
|---|---|---|
| `bridge/client.py` (`_enter_standby`, `_reroute_to_bt_sink`, reconnect monitor) | Owns A2DP/ACL lifecycle | Select `Mobile (6)` after A2DP connect, park on `D.IN (1)` when entering standby |
| `services/bluetooth/bt_commands.py` | HA/MQTT command helpers | Add vendor `prepare_music`, `return_to_tv`, source commands |
| `services/ha/ha_entity_model.py` | Entity catalogue | Add `select.source` while keeping `media_player` in Music Assistant |
| `services/ha/ha_mqtt_publisher.py` | State projection / MQTT | Publish source/power state from the vendor provider |
| `services/audio/*`, `bridge/daemon_supervisor.py` | A2DP/process ownership | No change needed: audio stays A2DP |

## 3. Runtime components

```mermaid
flowchart LR
    HA["Home Assistant\n(MQTT Discovery + scripts/voice)"] <-->|"MQTT"| MQ[MqttService]
    MQ <-->|"state / cmd/<action>"| CO[Coordinator]
    CO <-->|"TX/RX, requests, events"| DR[SoundbarDriver]
    DR <-->|"RFCOMM SPP"| TP[LinuxRFCOMMTransport]
    TP <-->|"BlueZ ACL"| BAR[(HW-K450)]
    CO <-->|"state / cmd"| SS[SendspinLink]
    SS <-->|"sendspin/<player>/state & cmd"| MQ
    CO <-->|"pause / play / stop"| MA[MusicAssistantClient]
    MA <-->|"HTTP POST /api"| MAS[(Music Assistant)]
    CO --> SM[SoundbarStateMachine\npure reducer]
    SM --> CO
```

### Modules

| Module | Responsibility | Depends on |
|---|---|---|
| `protocol.py` | Frame encoder/parser, validated command builders, response decoders, source mapping | stdlib only |
| `transport.py` | RFCOMM socket with channel fallback, error classification (`radio` / `unknown`) | Linux Bluetooth socket |
| `driver.py` | Async read loop, TX serialization, waiter correlation, event/disconnect callbacks | `protocol`, `transport` |
| `state.py` | Pure explicit state machine (`standby`, `connecting`, `connected`, `playing`, `paused`, `external_source`, `reconnecting`, `disconnected`, `error`) and telemetry snapshot | stdlib only |
| `coordinator.py` | User intents, sequencing, manual-priority arbitration, retry loop, side effects | driver, state, Sendspin, MA |
| `integrations/sendspin.py` | Parses bridge state, produces non-retained lifecycle commands, waiting for A2DP readiness | MQTT topic contract |
| `integrations/music_assistant.py` | `players/cmd/pause|play|stop` over `POST /api` with Bearer token | `aiohttp` |
| `mqtt.py` | MQTT connection/LWT, discovery payloads, retained state, command dispatch, Sendspin topic mirror | `aiomqtt` |
| `simulator.py` | In-memory HW-K450 protocol responder for tests/demos | `protocol` |
| `service.py`, `__main__.py` | Wiring, signals, heartbeat, CLI | all |

### Separation rule

- Samsung-specific bytes live only in `protocol.py` (and the research catalogue).
- Bluetooth lifecycle lives in `transport.py` and `driver.py`.
- Music/A2DP lifecycle lives in Sendspin bridge; this project only requests transitions via its MQTT commands.
- `state.py` has no I/O, so every manual-priority rule is unit-testable in milliseconds.

## 4. State machine

### 4.1 States and telemetry

`SystemState`: `standby`, `connecting`, `connected`, `playing`, `paused`, `external_source`, `reconnecting`, `disconnected`, `error`.

The snapshot keeps separate fields so that one is not confused with another:

| Field | Meaning | Source | Confidence |
|---|---|---|---|
| `power`, `power_estimated` | `unknown` / `on` / `standby` | SPP link present => on; `PowerOffNotice` => standby | always marked estimated unless SPP is up |
| `source`, `source_confirmed` | last reported source ID and whether confirmed by a frame | `SWITCH_SOURCE` response; last known retained across disconnect but `source_confirmed=false` | confirmed vs estimated |
| `spp_connected` | RFCOMM control link | driver | confirmed |
| `bluetooth_connected`, `streaming` | ACL/A2DP and active audio stream | Sendspin bridge state (`bluetooth_connected`, `audio_streaming`) | bridge telemetry |
| `playback_intent` | `idle` / `music` | explicit HA/MQTT actions only | confirmed |
| `stop_reason` | startup, manual source change, power-off, radio loss, retries, reconnect failure, audio link reconnect, explicit disconnect, shutdown | state machine | confirmed event |
| `manual_override` | automation must not auto-reconnect/select Bluetooth | set on startup, external source, power-off, indeterminate disconnect, explicit disconnect; cleared only by explicit music/connect request | confirmed |
| `reconnect_attempt` | current SPP retry number | retry loop | confirmed |
| `volume`, `volume_max`, `muted`, `bt_power` | responses to explicit queries | driver | confirmed when read |
| `model`, `product` | `SYSTEM_INFO` response | driver | confirmed |
| `rssi`, `bridge_health`, `bridge_standby`, `bridge_reconnecting` | bridge telemetry | Sendspin state | bridge-reported |
| `last_error` | last failure message (no secrets) | coordinator | confirmed |

The consolidated MQTT state topic exposes all of them; HA templates pick the relevant fields.

### 4.2 Transitions (summary)

| Event | Condition | New state / effect |
|---|---|---|
| `Startup` | always | `disconnected`, idle, `manual_override=true`, `stop_reason=startup`; **no connection** |
| `ConnectRequested("music")` | explicit music action | intent `music`, override cleared, `connecting` (or `connected` if SPP already up) |
| `SppConnected` | first connection or retry | `connected` (or `playing` if streaming already reported); power on confirmed |
| `SourceEvent(Mobile)` | bar reports Bluetooth | `connected`/`playing`; clears retry counter when playing |
| `SourceEvent(other)`, external | bar changed on its own | `external_source`, idle, `manual_override=true`, `streaming=false`, `stop_reason=manual_source_change`; coordinator pauses MA + parks bridge |
| `SourceEvent(other)`, local command | our `return_to_tv`/`select_external_source` | `external_source`, idle, `stop_reason=source_selected`; no automatic return to Bluetooth |
| `PowerOffEvent` | `POWER` sent or bar notice `08/01/00` | `standby`, power `standby` estimated, idle, `manual_override=true`, no retry |
| `StreamingEvent(true)` | intent music and source Mobile/unknown | `playing`, stop reason cleared |
| `StreamingEvent(false)` | while playing | `paused` if intent music, else `connected` (or stays `external_source`) |
| `SppDisconnected(cause, allow_reconnect)` | retries allowed | `reconnecting`; power estimated on; retry loop |
| `SppDisconnected`, not allowed | manual/unknown/external/idle | `disconnected` (or `external_source`/`standby` preserved), idle, `manual_override=true`, retry counter 0 |
| `TransportOutage` | Bluetooth adapter/dongle missing from sysfs | `reconnecting` if music intent (else `disconnected`), `stop_reason=bluetooth_transport_lost`, `manual_override=false`, SPP/A2DP marked down; auto-recovery probe wakes Sendspin and resumes MA when adapter returns |
| `ReconnectScheduled` | attempt N | `reconnecting`, `reconnect_attempt=N` |
| `ReconnectExhausted` | attempts exhausted | `error`, idle, override true, `stop_reason=reconnect_failed`, `last_error`; MA paused |
| `update_bridge_state(reconnecting=true)` | intent music | `reconnecting`, `stop_reason=audio_link_reconnecting`; **does not start an SPP retry** |
| `ExplicitDisconnect` | user/service | `disconnected`, idle, override true, `stop_reason=explicit_disconnect` |

### 4.3 Manual-priority decision table (brief § 7)

| Situation | Detection | Action |
|---|---|---|
| **A. Voluntary source change** (remote to D.IN/AUX/HDMI/USB) | Unsolicited `SWITCH_SOURCE` response from the bar while no local source command is pending (optionally `GET_CURRENT_SOURCE` probe after stream stop, opt-in) | **Manual takeover**: cancel retry, pause MA (if enabled), publish Sendspin `set_standby=ON` to release A2DP, state `external_source`, no auto return to Bluetooth. A new explicit music request is required. |
| **B. Voluntary power-off** | `FF 08 LL 01 00` (`PowerOffNotice`) or user pressed Power off | Cancel retry, pause MA, release A2DP, state `standby`, `manual_override=true`. A subsequent SPP drop stays `standby`. |
| **C. Accidental radio loss while music intended** | SPP read/write error with a clear radio errno (`ETIMEDOUT`, `EHOSTUNREACH`, `ENETUNREACH`, `EHOSTDOWN`, `ENETDOWN`, `ECONNABORTED`), intent `music`, not manual override, source Mobile/unknown | Controlled retry: `max_attempts` (default 3), backoff (default 2/5/10 s), re-assert Bluetooth source after reconnect; MA keeps its queue; failure => `error` + MA paused. |
| **D. Indeterminate disconnect** | EOF, reset, manual close, anything not provably radio | Default (`unknown_disconnect=manual`): **manual takeover**, no retry, MA paused, A2DP released. Optional `unknown_disconnect=reconnect` uses the same controlled retry path. |
| **E. Local Bluetooth transport outage** | A2DP/SPP drop while the configured adapter (`hci0`) is missing from `/sys/class/bluetooth` (USB dongle/VirtualHere lost) | **Not a user power-off**: do not send `set_standby=ON`, do not pause MA, state `stop_reason=bluetooth_transport_lost`, `manual_override=false`. A background probe waits for the adapter to return, then wakes Sendspin (`set_standby=OFF` / reconnect) and resumes MA if music was streaming. |

Important: a Bluetooth disconnect is **never** interpreted as power-off by itself. Only an explicit `FF 08 LL 01 00` frame (or our own successful `POWER` command) sets `standby`. An unexpected A2DP loss while the adapter is present is manual takeover (bar power-off/remote source change) and parks Sendspin in standby so it cannot auto-wake the bar. A new explicit music stream clears the manual override and becomes `PLAYING` again.

### 4.4 Startup / shutdown policy

- `automation.auto_connect_on_start = false` by default: the service does not connect SPP, does not publish a Sendspin prepare command, and does not touch the bar. It only connects MQTT and publishes state/availability.
- `button.reconnect` / `connect_explicit` is the only no-music action that opens ACL/SPP. It does not change source. Documentation warns that an ACL/A2DP reconnect can trigger Samsung's automatic Bluetooth input switch; that is why it is never automatic at start.
- Graceful shutdown publishes retained MQTT `offline` explicitly (a clean MQTT disconnect does not trigger the broker LWT), cancels retries, sends no bar commands, and closes SPP/MQTT.

## 5. Sequences

### 5.1 Music request (Spotify from HA, no phone)

```mermaid
sequenceDiagram
    participant HA as Home Assistant / Assist
    participant MA as Music Assistant
    participant SB as Samsung Soundbar Bridge
    participant SS as Sendspin BT Bridge
    participant BAR as HW-K450

    HA->>SB: button.press prepare_music
    SB->>BAR: RFCOMM connect + APP_START (SYSTEM_INFO) + probes
    SB->>BAR: query BT Power; if off: BLUETOOTH_POWER_ON
    SB->>BAR: REQUEST_SWITCH_SOURCE(6)  (Mobile/A2DP)
    BAR-->>SB: SWITCH_SOURCE source=6
    SB->>SS: MQTT set_standby OFF / reconnect (non-retained)
    SS->>BAR: A2DP/ACL establish (BlueZ + PulseAudio/PipeWire)
    SS-->>SB: sendspin/state bluetooth_connected=true, standby=false
    SB-->>HA: sensor.soundbar_status = connected / attr bluetooth_connected=true
    HA->>MA: media_player.play_media (Spotify / radio / library)
    MA->>SS: Sendspin audio stream
    SS-->>SB: state audio_streaming=true
    SB-->>HA: state = playing
```

`prepare_music` returns success only once SPP, source Mobile and Sendspin output readiness are confirmed. Home Assistant scripts wait for the MQTT-driven state attribute before calling `media_player.play_media`, so the first seconds are not lost while A2DP comes up. `button.soundbar_music_play` additionally calls `players/cmd/play` on Music Assistant (a resume of the current queue) when MA API access is configured; the queue/track selection remains owned by Music Assistant.

### 5.2 Return to TV

1. `return_to_tv` acquires the operation lock, cancels any retry, sets `manual_override`, intent idle, `source_selected`.
2. Pauses Music Assistant (optional, enabled by config) and publishes Sendspin `set_standby=ON` (non-retained); the bridge parks its daemon on the null sink and disconnects A2DP/ACL.
3. If SPP is connected: sends `REQUEST_SWITCH_SOURCE(1)` and waits for confirmation. If SPP is not connected: does **not** reconnect; records desired source D.IN as estimated only.
4. Any later ACL/A2DP reconnect in TV mode does not re-select Bluetooth because intent is idle and override is true; an explicit music request is required.

### 5.3 Remote-control source change

```mermaid
sequenceDiagram
    participant REM as Remote control / TV
    participant BAR as HW-K450
    participant SB as Samsung Soundbar Bridge
    participant SS as Sendspin BT Bridge
    participant MA as Music Assistant
    participant HA as Home Assistant

    REM->>BAR: Source D.IN
    BAR-->>SB: SPP SWITCH_SOURCE source=1 (unsolicited)
    SB->>SB: SourceEvent(external) -> external_source, idle, override
    SB->>MA: POST /api players/cmd/pause
    SB->>SS: MQTT set_standby ON (release A2DP)
    SS->>BAR: A2DP/ACL disconnect
    BAR-->>SB: SPP link may stay up (control) or drop
    SB-->>HA: state=external_source, stop_reason=manual_source_change
    Note over SB: No retry. No automatic switch back to Bluetooth.
```

If the bar does not emit an unsolicited source frame, or only drops A2DP silently, enable `soundbar.probe_source_on_stream_stop` after bench validation: when Sendspin streaming stops while SPP remains connected and music is intended, the controller sends `GET_CURRENT_SOURCE` (`FF 0B 03 67 A0 00`) on the existing SPP link. A non-Mobile report triggers the same manual takeover. The probe is off by default because the Android app never called that command.

### 5.4 Radio loss and retry

1. RFCOMM read raises a `TransportError` with cause `radio` (or unknown, depending on errno).
2. `on_driver_disconnect` asks the state machine whether retry is allowed. Only `intent=music`, `manual_override=false`, source Mobile/unknown and a radio cause (or opt-in policy for unknown) qualify.
3. Retry loop: attempt 1..N with `backoff_seconds[min(attempt-1, len-1)]`.
4. Before each attempt `ReconnectScheduled` updates state/attempt and HA.
5. On success: `SppConnected`, re-assert `Mobile (6)` over SPP if configured, probe state, return to `connected`, and resume `playing` when the Sendspin stream reports active. MA was never paused, so the queue resumes cleanly.
6. On exhaustion: `error`, `stop_reason=reconnect_failed`, `manual_override=true`, MA paused, no further attempts until explicit user action.

### 5.5 Power-off

- Explicit `power_off`: pause MA, release A2DP, send `POWER` (`FF 0B 02 20 01`), transition to `standby`. The bar typically emits `FF 08 LL 01 00` and drops RFCOMM; both are idempotent.
- Unsolicited `FF 08 LL 01 00`: same side effects, no retry even if a subsequent disconnect is classified as radio.
- No power-on command is sent; `prepare_music` / explicit reconnect trigger ACL/A2DP reconnection which can wake the bar via Bluetooth Power.

## 6. Integration contracts

### 6.1 Sendspin Bluetooth Bridge

The player ID is normally **auto-detected**: Sendspin BT Bridge publishes retained Home Assistant discovery configs (`<discovery_prefix>/<component>/sendspin_<player_id>_<object>/config`) whose `device.connections` contains the soundbar Bluetooth MAC and whose `state_topic` is `sendspin/<player_id>/state`. On connect the MQTT service watches `homeassistant/+/sendspin_+/+/config`, matches the MAC, extracts `player_id`, binds the `SendspinLink` and subscribes to its state topic. No `player_id` is required in config unless you disable auto-detection or run without MQTT discovery.

| Direction | Topic | Payload |
|---|---|---|
| bridge → here | `sendspin/<player_id>/state` | JSON: `enabled`, `bluetooth_connected`, `audio_streaming`, `standby`/`bt_standby`, `reconnecting`, `rssi_dbm`, `health_state`, `last_error` |
| here → bridge | `sendspin/<player_id>/cmd/set_standby` | `ON` to release A2DP/ACL while keeping MA player; `OFF` to wake |
| here → bridge | `sendspin/<player_id>/cmd/reconnect` | `PRESS` to force reconnect |
| here → bridge | `sendspin/<player_id>/cmd/claim_audio` | optional `PRESS` (adapter supports producing it; not sent by default) |
| here → bridge | `sendspin/<player_id>/cmd/set_enabled` | `ON` only when bridge reports player disabled |

State/commands are non-retained when published by this service. The bridge's state topic is normally retained, so a restart immediately catches up.

### 6.2 Music Assistant

`POST <url>/api` with `Authorization: Bearer <SSB_MA_TOKEN>`, body:

```json
{"message_id":"<uuid>","command":"players/cmd/pause","args":{"player_id":"<player_id>"}}
```

Commands used: `players/cmd/pause`, `players/cmd/stop`, `players/cmd/play` (resume only). The token is read from the environment, never logged, never placed in config backups by this project. If MA access is disabled, the controller still reports state; Home Assistant scripts pause `media_player.soundbar` themselves.

### 6.3 Home Assistant MQTT Discovery

- Discovery topic: `<discovery_prefix>/<component>/samsung_soundbar_<node_id>/<object_id>/config`, retained.
- `default_entity_id = <component>.<node_id>_<object_id>` gives stable entity IDs independent of dashboard language or device name (HA 2026 replaced the legacy `object_id` config key with `default_entity_id`).
- Device: `identifiers=[samsung_soundbar_<node_id>]`, `connections=[["bluetooth", "<mac>"]]`, manufacturer Samsung, model from config. The Bluetooth connection lets HA merge the control device with the device card created by Music Assistant / Sendspin bridge when they use the same MAC.
- Availability: `samsung_soundbar/<node_id>/availability`, LWT `offline`, explicit retained `offline` on clean shutdown.
- State: retained JSON on `samsung_soundbar/<node_id>/state`; entities use `value_template`/`json_attributes_topic`.
- Commands: non-retained topics `samsung_soundbar/<node_id>/cmd/<action>`.
- No `number` volume, no `switch` power, no bass/sound-mode entities: see [`COMMANDS.md`](COMMANDS.md).

## 7. Concurrency and Bluetooth safety

- A single coordinator operation lock serializes high-level actions (`prepare_music`, `return_to_tv`, external source select, `power_off`, `connect_explicit`). Driver events are processed quickly inside the read loop; long side effects run in tracked background tasks so MQTT state and inbound Sendspin responses are never blocked.
- Driver write lock serializes RFCOMM writes. Waiter registration happens before bytes are sent; timeouts remove waiters; disconnect fails all pending waiters.
- The driver closes the RFCOMM socket in its read-loop `finally` so a retry always creates a fresh socket.
- The service does not start `bluetoothd`, does not reset adapters, does not call `hciconfig`/`rfkill`, and only opens an RFCOMM client socket to the configured MAC.
- Host BlueZ owns pairing/ACL/A2DP. Sendspin bridge owns A2DP connect/disconnect. If both services run on the same host and adapter, use only one A2DP manager (the bridge); this service never opens A2DP itself.

### 6.4 Zero-config discovery and credentials

- **MQTT broker**: default `127.0.0.1:1883` with host networking in Compose. Anonymous if the broker allows it; otherwise set `SSB_MQTT_USERNAME`/`SSB_MQTT_PASSWORD` directly in Compose. Secrets stay in the local `docker-compose.yml`; no `.env`. MQTT authentication protects both the HA control topics and the Sendspin topics; there is no separate Sendspin token.
- **Soundbar MAC**: auto-detected at startup from paired `org.bluez.Device1` objects via host D-Bus (`discovery.py`); explicit `[bluetooth] mac` wins and is required if several paired soundbars match.
- **Sendspin player**: auto-detected over MQTT discovery as above; if none is found, SPP control still works and A2DP readiness confirmation is skipped.
- **Music Assistant**: mandatory in the Docker setup. Its API needs a long-lived MA token and the MA player ID, passed directly as `SSB_MA_TOKEN` / `SSB_MA_PLAYER_ID` in the Compose environment (no `.env`, no config file). No MA environment variable can provide this token automatically to an external container; it is created in MA UI → Settings → Profile → Security.

## 8. Known gaps / next engineering steps

1. **Hardware validation**: run [`TESTING.md`](TESTING.md) on the HW-K450 with the classic dongle, then the long-range ZEXMTE dongle at ~20 m.
2. **Unsolicited source frames**: confirm the bar emits SPP `SWITCH_SOURCE` when the remote selects D.IN/AUX; if not, validate `GET_CURRENT_SOURCE` and enable `probe_source_on_stream_stop`.
3. **Power-off effect**: confirm `POWER` produces standby and that SPP/A2DP reconnection wakes the bar with Bluetooth Power enabled.
4. **A2DP idle vs released**: decide whether to keep A2DP connected while on D.IN or release it via Sendspin standby; benchmark wake latency vs power saving.
5. **Upstream contribution**: if the companion proves stable, move the `protocol.py` + state machine + Sendspin hooks into a vendor module of Sendspin Bluetooth Bridge to remove the second container (option A in research `ARCHITECTURE.md`).
6. **Home Assistant App packaging** after the Docker image is validated.
7. **Optional absolute volume** only if a future protocol test proves a safe absolute command; do not expose a `number` before that.
