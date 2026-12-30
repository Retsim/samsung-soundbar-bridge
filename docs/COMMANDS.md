# Commands and features

This page separates what is **implemented and tested** in the bridge, what is **demonstrated by static analysis but not yet validated on the HW-K450**, and what is **deliberately not exposed**.

Legend:

- **Code + tests**: frame and logic covered by `tests/` (including the in-memory simulator).
- **Static**: command actually used by the Samsung app for the soundbar path; to confirm on the bar.
- **Not exposed**: feature present in the APK but unproven on the HW-K450 or not reliably supported.

## 1. Commands exposed in Home Assistant

| Function | Entity / action | SPP frame | Response | Status |
|---|---|---|---|---|
| Select D.IN | `select.soundbar_source` = `D.IN` | `FF 0B 02 67 01` | `SWITCH_SOURCE` source=1 | Code + tests; static |
| Select Bluetooth / A2DP | `select.soundbar_source` = `Bluetooth` (or `button.soundbar_prepare_bluetooth`) | `FF 0B 02 67 06` | `SWITCH_SOURCE` source=6 | Code + tests; static |
| Select AUX | `select.soundbar_source` = `AUX` | `FF 0B 02 67 13` (19) | `SWITCH_SOURCE` source=19 | Code + tests; static |
| Select HDMI | `select.soundbar_source` = `HDMI` | `FF 0B 02 67 04` | `SWITCH_SOURCE` source=4 | Code + tests; static |
| Select USB | `select.soundbar_source` = `USB` | `FF 0B 02 67 03` | `SWITCH_SOURCE` source=3 | Code + tests; static |
| Next source | not exposed (diagnostic) | `FF 0B 03 67 90 00` | `SWITCH_SOURCE` | Static |
| Read source | optional probe after audio stops | `FF 0B 03 67 A0 00` | `SWITCH_SOURCE` | Static (present, not called by app UI); `probe_source_on_stream_stop` opt-in, default off |
| Prepare music | `button.soundbar_prepare_bluetooth` | `APP_START` + probes + `REQUEST_SWITCH_SOURCE(6)` + Sendspin lifecycle commands | `SYSTEM_INFO`, `SWITCH_SOURCE`, Sendspin state | Code + tests; hardware sequence pending |
| Start / resume music | `button.soundbar_start_music` (when MA enabled) | as above + `POST /api players/cmd/play` | — | Code + tests |
| Return to TV | `button.soundbar_return_to_tv` | `REQUEST_SWITCH_SOURCE(1)` | `SWITCH_SOURCE` source=1 | Code + tests; static |
| Power off | `button.soundbar_power_off` | `FF 0B 02 20 01` | often `FF 08 LL 01 00` then disconnect | Code + tests; exact effect pending |
| Volume + / − | `button.soundbar_volume_up` / `volume_down` | `FF 0B 03 7F 01 01/00` | no dedicated ack; read with `REQ_CUR_VOLUME` | Code + tests; static |
| Read volume | `sensor.soundbar_volume` (on connect / refresh) | `FF 0B 02 7F 00` | `FF 0B LL 7F 00 cur total` | Code + tests; static |
| Mute / unmute | `switch.soundbar_mute` | `FF 0B 02 74 00` (toggle) | read with `FF 0B 03 74 10 00` → `FF 0B LL 74 00 mute` | Code + tests; static |
| Bluetooth Power | internal “BT Power” (not a separate entity; used by prepare) | `FF 08 03 9D 00 01/00`, read `FF 08 03 9D 10 00` | `FF 08 LL 9D 00 mode` | Code + tests; static |
| Model / identity | `sensor.soundbar_model` | `FF 08 02 01 01` (`APP_START`) | `FF 08 LL 64 …` (`SYSTEM_INFO`) | Code + tests; static |
| Play/pause, stop, next, previous, repeat | `button.soundbar_play_pause`, etc. | `FF 0B 02 04 00`, `FF 0B 02 03 01`, `FF 0B 02 05 00`, `FF 0B 02 06 00`, `FF 0B 03 19 00 00` | `PLAYBACK_NEXT/PREVIOUS` for next/prev | Code + tests; static (mostly useful outside A2DP / USB playback) |
| Reconnect | `button.soundbar_reconnect` | SPP connect + Sendspin `set_standby OFF` or `reconnect PRESS` | SPP / Sendspin state | Code + tests; does not change source |
| Refresh state | `button.soundbar_refresh` | volume/mute/BT Power queries if SPP already connected | responses | Code + tests |
| Disconnect | not exposed in discovery (MQTT `disconnect`) | close SPP + `set_standby ON` | — | Code + tests |

### Deliberately not published

| Function | Reason |
|---|---|
| `number` absolute volume | The Android app has no absolute volume command; `FF 0B 02 7F xx` is unvalidated. A2DP volume stays in Music Assistant; D.IN/AUX/HDMI/USB volume is adjusted by ±1 steps. |
| Power `switch` | No explicit power-on command exists; `POWER` is only a power-off/standby request. A switch would falsely imply reliable power-on. |
| Bass level, `WOOFER`, `SOUND_MODE`, `SURROUND_MODE`, `NIGHT_MODE` | Present in the command table and the SAT/GIGA remote, absent from the soundbar UI; HW-K450 support unproven. |
| EQ, GIGA Sound, football mode, instruments | GIGA/party features, hidden or irrelevant on the HW-K450. |
| Tuner, CD, USB1/USB2, AUX2 | Outside HW-K450 or not shown for this model. |
| Source 64 `Bluetooth` | Added in 1.5.16, hidden for HW-J/HW-K (`H() == false`). `Mobile` (6) is the HW-K450 A2DP source. |

## 2. Key frames

| Command | Bytes | Parameters / notes |
|---|---|---|
| `APP_START` | `FF 08 02 01 01` | Triggers `SYSTEM_INFO`. |
| `REQUEST_SWITCH_SOURCE` | `FF 0B 02 67 <source>` | One-argument form for D.IN/Mobile/HDMI/AUX/USB. |
| `REQUEST_SWITCH_SOURCE` tuner | `FF 0B 03 67 12 <am>` | `am=0` FM, `1` AM; not used for the soundbar. |
| `POWER` | `FF 0B 02 20 01` | Power-off request used by the app behind a confirmation dialog. |
| `VOLUME_UP/DOWN` | `FF 0B 03 7F 01 01/00` | Relative ±1 step. |
| `REQ_CUR_VOLUME` | `FF 0B 02 7F 00` | Read current/max level. |
| `MUTE` | `FF 0B 02 74 00` | No parameter: toggle; state must be read separately. |
| `REQ_CUR_MUTE` | `FF 0B 03 74 10 00` | Read mute state. |
| `BLUETOOTH_POWER_ON/OFF` | `FF 08 03 9D 00 01/00` | Enable/disable soundbar Bluetooth power. |
| `REQUEST_CURRENT_BT_POWER_MODE` | `FF 08 03 9D 10 00` | Read BT Power. |
| `PLAY_PAUSE` | `FF 0B 02 04 00` | Toggle playback. |
| `STOP` | `FF 0B 02 03 01` | Stop. |
| `F_SKIP` / `R_SKIP` | `FF 0B 02 05 00` / `FF 0B 02 06 00` | Next / previous track. |
| `TOGGLE_REPEAT_MODE_REMOTE` | `FF 0B 03 19 00 00` | Repeat key; query `REQ_CUR_REPEAT` = `FF 0B 03 19 10 00`. |

General frame: `FF | GG | LL | OO | DATA[LL-1]`. See [`research/PROTOCOL.md`](research/PROTOCOL.md).

## 3. Responses used by the bridge

| Response | Header | Useful payload | Use |
|---|---|---|---|
| `SWITCH_SOURCE_COMMAND_RESPONSE` | `FF 0B LL 67` | `source u8`, `[extra u8 if LL==3]` | confirmed source, external source change |
| `CUR_VOLUME_RESPONSE` | `FF 0B LL 7F` | ignored byte, `cur`, `total` | `sensor.soundbar_volume`, attributes |
| `CUR_MUTE_RESPONSE` | `FF 0B LL 74` | ignored byte, `mute` | `switch.soundbar_mute` |
| `CUR_REPEAT_RESPONSE` | `FF 0B LL 19` | `raw u8` | diagnostic |
| `PLAYBACK_NEXT` / `PLAYBACK_PREVIOUS` | `FF 0B LL 05/06` | `00` | transport acknowledgement |
| `SYSTEM_INFO_RESPONSE` | `FF 08 LL 64` | 3 ignored bytes, `product`, then flags (GIGA) or `ModelName` (soundbar) | `sensor.soundbar_model` |
| `CUR_BT_POWER_MODE_RESPONSE` | `FF 08 LL 9D` | ignored byte, `mode` | BT Power |
| `CUR_GET_CONNECTION_STATE` / power-off notice | `FF 08 LL 01` | `00` | `PowerOffNotice` → standby, no retry |
| `PLAYBACK_STATUS_RESPONSE` / `CUR_PLAY_STATUS_RESPONSE` | `FF 0D LL 85/83` | status | debug log only; not used for decisions |
| `AUDIO_EFFECT` | `FF 0A LL DA` | modes + EQ bands | decoded, debug log; no exposed entity |

## 4. Compatible models

- **HW-K450**: primary target. Source list derived from the app code: `D.IN`, `AUX`, `Mobile` (A2DP), `USB`, `HDMI`. `ModelName` must contain `HW-K` for this profile; the bridge logs a warning if another model is detected.
- **Other Samsung soundbars** covered by the same app (HW-J/K/M/N/R, `HW-Q6*R` per Play Store): basic framing and much of the command table are shared, but exposed sources, GIGA/party features and model rules differ. Do not reuse this configuration without validation.
- **GIGA / MX-J / MX-JS**: unsupported; the bridge logs a warning if `product=0`.

## 5. Remaining hardware validation

See [`TESTING.md`](TESTING.md). Priority: D.IN, Mobile, A2DP/SPP coexistence, `POWER`, wake via BT Power, unsolicited source-change frame, D.IN volume, and optionally `GET_CURRENT_SOURCE`.
