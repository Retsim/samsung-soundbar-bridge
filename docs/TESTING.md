# Tests et validation

## 1. Automated tests (no hardware, no HA, no broker required)

```bash
pip install -e ".[dev]"
pytest -q
ruff check src tests
```

Coverage by file:

| File | What it proves |
|---|---|
| `tests/test_protocol.py` | exact bytes of all implemented commands against the research; frame parser resync/chunking/0xFF-in-payload; response decoders (source + tuner extra, volume, mute, BT Power, SYSTEM_INFO soundbar/GIGA, power-off notice, repeat, playback status/ack, audio effect, now-playing time); malformed frames; source aliases/labels |
| `tests/test_config.py` | TOML loading, env secrets/overrides, defaults, MAC/channel/source/policy validation, frozen config redacts secrets |
| `tests/test_state_machine.py` | safe startup, music preparation/playback/pause, external source priority, power-off/no retry, unknown/manual/radio disconnect policy, reconnect scheduled/success/exhaustion, bridge telemetry does not clobber SPP retry, telemetry snapshot |
| `tests/test_driver.py` | end-to-end async driver against the in-memory HW-K450 simulator: connect/identify/queries, source switch/next/tuner, controls, unknown frames, timeouts, connection failure, unexpected disconnect callback cause, clean disconnect |
| `tests/test_adapter.py` | sysfs adapter presence probe (missing/present, MAC lookup, fail-safe when sysfs absent) |
| `tests/test_coordinator.py` | startup never connects; prepare music sequence; MA resume; wake via Sendspin when first SPP fails; clean failure when unreachable; external source pauses MA + releases A2DP + no retry; return to TV; TV without SPP does not reconnect; power-off + notice; radio loss retry + recovery; exhaustion; unknown disconnect manual/opt-in retry; manual cause; explicit connect/disconnect; mute toggle + read-back; volume buttons; Sendspin unavailable; A2DP loss manual takeover (streaming and idle); adapter transport outage + recovery; new music clears manual override; optional source probe |
| `tests/test_integrations.py` | Sendspin state parsing, command selection (standby/wake/reconnect/claim), wait_for, malformed payloads; Music Assistant HTTP contract, error/disabled/token handling; MQTT discovery payloads (stable IDs, no unsupported entities, options, templates, availability, device), command dispatch mapping |
| `tests/test_cli.py` | `--check-config`, `--dump-discovery`, `--healthcheck`, example config valid |

The simulator (`src/samsung_soundbar_bridge/simulator.py`) responds to `APP_START`, source switch/next/query, volume/mute/repeat/BT Power, next/previous and `POWER` (including the power-off notice and link drop). It is not a model of the real firmware; it exists to test our code paths deterministically.

## 2. Hardware validation plan (HW-K450)

Environment: host Linux with Docker, paired bar, classic USB dongle first; then the long-range ZEXMTE dongle at ~20 m through a wall. Run with `log_level = "DEBUG"` to capture `TX`/`RX` frames.

### 2.1 Pairing and transport

- [ ] Pair + trust the bar with `bluetoothctl` on the host; A2DP sink appears in PipeWire/PulseAudio or Sendspin bridge.
- [ ] Container starts, MQTT discovery appears, `availability=online`, no SPP connection at startup (`sensor.soundbar_status=disconnected`, `manual_override=true`).
- [ ] Explicit reconnect: SPP connects on channel 1 or 2; `SYSTEM_INFO` reports `HW-K450`; no reboot/bluez restart needed.
- [ ] Restart the container while TV is playing on D.IN: TV is not interrupted and the bar is not woken.
- [ ] Container restart with the bar off: no connection attempt.

### 2.2 Sources

- [ ] `select.soundbar_source = D.IN`: bar switches to optical, response source=1, HA shows `external_source` / `D.IN`.
- [ ] `select.soundbar_source = Bluetooth` (or Prepare Bluetooth): bar switches to BT, A2DP connects, bridge state `bluetooth_connected=true`.
- [ ] `AUX`, `HDMI`, `USB`: each switches and reports the expected source ID (or document if the firmware refuses one; do not expose that source if refused).
- [ ] `POWER` via `button.soundbar_power_off`: record exact effect (standby vs off), whether `FF 08 LL 01 00` arrives, delay; check no retry.
- [ ] Wake from standby through Prepare Bluetooth with BT Power on; record latency and whether an explicit `BLUETOOTH_POWER_ON` is needed.

### 2.3 Audio and coexistence

- [ ] Play Spotify Premium from Music Assistant via `script.soundbar_play_media`; first seconds are audible (A2DP ready before play).
- [ ] While A2DP plays, send D.IN via HA: audio stops/MA pauses, A2DP release policy applied, bar stays on D.IN and does **not** jump back to BT.
- [ ] While A2DP plays, use the physical remote to select D.IN: SPP `SWITCH_SOURCE` unsolicited frame arrives (capture), manual takeover happens, no automatic return to BT.
- [ ] If no unsolicited frame arrives: enable `soundbar.probe_source_on_stream_stop`, repeat, and verify `GET_CURRENT_SOURCE` response; otherwise document that manual detection is unavailable on this firmware.
- [ ] Manual power-off with remote while playing: notice/drop detection stops playback/release; no auto wake/reconnect.
- [ ] A2DP link loss (out of range) while SPP stays up: Sendspin reconnect state; after return, playback resumes; no SPP retry storm.
- [ ] SPP radio loss while A2DP continues: `reconnecting` attempts, re-selects Mobile after SPP returns, returns to playing if stream active; check backoff timing.
- [ ] Unknown SPP drop (e.g. bar remote power-off): default manual takeover; no auto reconnect; HA `stop_reason=indeterminate_disconnect`.

### 2.4 Controls and state

- [ ] `switch.soundbar_mute`: ON toggles once and reads back ON; second ON does not toggle again.
- [ ] `button.soundbar_volume_up/down`: volume changes; `button.soundbar_refresh` updates `sensor.soundbar_volume`; does not reconnect.
- [ ] BT Power setting: turn off via bar/app, confirm `query_bt_power` reports off, prepare music sends ON and wakes.
- [ ] Transport buttons (play/pause/next/prev) on a non-A2DP source (USB) and note which are accepted.
- [ ] `sensor.soundbar_rssi` follows Sendspin bridge telemetry; becomes unknown when bridge state is unavailable.

### 2.5 Stability and range

- [ ] 2–4 h playback with Spotify/radio, idle periods and source switches; watch logs for leaked retries/tasks or reconnect loops.
- [ ] Measure range and drop behavior at ~20 m through the wall with the ZEXMTE dongle; compare with the classic dongle; note RSSI at failure.
- [ ] Check CPU/RAM of the container (idle and playing) and Docker health status.
- [ ] Confirm Zigbee2MQTT and Thread dongles are unaffected.

## 3. Recording results

For each run, attach:

- `DEBUG` logs filtered on `samsung_soundbar_bridge` (TX/RX + state transitions; no secrets);
- `mosquitto_sub` capture of `samsung_soundbar/soundbar/state`, `sendspin/<player_id>/state`;
- bar firmware version (`SYSTEM_INFO` `Backend_Version`/`MICOM_Version` are not parsed by v0.1.0; use the bar menu or the Android app if needed);
- dongle model, BlueZ version, PipeWire/PulseAudio version, distance/obstacles.

Any newly validated command (e.g. `GET_CURRENT_SOURCE`, `POWER`, a source initially not exposed) should be moved from *hardware pending* to *validated* in [`COMMANDS.md`](COMMANDS.md) and covered by a simulator test.
