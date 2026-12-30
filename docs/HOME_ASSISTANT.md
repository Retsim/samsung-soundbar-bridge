# Home Assistant

The bridge publishes MQTT Discovery payloads; no custom component is required. Music Assistant remains the only `media_player` for the soundbar; this bridge adds hardware-specific controls, state and diagnostics.

## 1. Entities

Entity IDs are explicit (`object_id` in discovery), so they do not depend on the device name or dashboard language.

| Entity ID | Type | Values / action | Notes |
|---|---|---|---|
| `media_player.<ma_player>` | `media_player` | owned by Music Assistant | Spotify, radio, library, queue, playback, A2DP volume |
| `select.soundbar_source` | `select` | `D.IN`, `Bluetooth`, `AUX`, `HDMI`, `USB` | direct SPP source selection; selecting `Bluetooth` runs the full music-preparation sequence (intent = music) |
| `switch.soundbar_mute` | `switch` | `ON` / `OFF` | implemented as toggle + read-back; state is `OFF` until read |
| `button.soundbar_prepare_bluetooth` | `button` | `PRESS` | connect SPP, ensure BT Power, select Mobile, wake A2DP via Sendspin, wait until ready; does **not** start playback |
| `button.soundbar_start_music` | `button` | `PRESS` | prepare + `players/cmd/play` (resume current MA queue); present only when `[music_assistant] enabled = true` |
| `button.soundbar_return_to_tv` | `button` | `PRESS` | pause MA, release A2DP, select `D.IN` |
| `button.soundbar_power_off` | `button` | `PRESS` | pause MA, release A2DP, send `POWER`; no auto-retry |
| `button.soundbar_reconnect` | `button` | `PRESS` | explicit SPP connect + Sendspin wake/reconnect; never changes source |
| `button.soundbar_refresh` | `button` | `PRESS` | read volume/mute/BT Power if SPP already connected; never reconnects |
| `button.soundbar_volume_up` / `button.soundbar_volume_down` | `button` | `PRESS` | SPP relative ±1 step; use the MA player volume for A2DP |
| `button.soundbar_play_pause`, `stop`, `next`, `previous`, `repeat` | `button` | `PRESS` | SPP transport for the bar's own media (mostly non-A2DP sources) |
| `binary_sensor.soundbar_bluetooth` | `binary_sensor` | `on` / `off` | **SPP control link** (`spp_connected`); attributes include bridge `bluetooth_connected` |
| `binary_sensor.soundbar_streaming` | `binary_sensor` | `on` / `off` | A2DP audio streaming active (from Sendspin bridge) |
| `binary_sensor.soundbar_reconnecting` | `binary_sensor` | `on` / `off` | state `connecting` or `reconnecting` |
| `binary_sensor.soundbar_external_source` | `binary_sensor` | `on` / `off` | state `external_source` (TV/AUX/HDMI/USB) |
| `sensor.soundbar_state` | `sensor` | `disconnected`, `connecting`, `connected`, `playing`, `paused`, `external_source`, `reconnecting`, `standby`, `error` | all JSON fields are attributes |
| `sensor.soundbar_active_source` | `sensor` | `D.IN`, `Bluetooth`, `AUX`, `HDMI`, `USB`, `unknown`, ... | last reported or estimated source |
| `sensor.soundbar_volume` | `sensor` | raw current SPP level | also `volume_max` in state attributes; not a percentage |
| `sensor.soundbar_stop_reason` | `sensor` | `none`, `startup`, `manual_source_change`, `manual_power_off`, `manual_intervention`, `source_selected`, `radio_loss_retry`, `indeterminate_disconnect`, `reconnect_failed`, `audio_link_reconnecting`, ... | why the last stop/disconnect happened |
| `sensor.soundbar_power` | `sensor` | `unknown`, `on`, `standby` | estimated (see `power_estimated`); SPP link up ⇒ on; power-off notice ⇒ standby |
| `sensor.soundbar_model` | `sensor` | e.g. `HW-K450` | from `SYSTEM_INFO` |
| `sensor.soundbar_rssi` | `sensor` | dBm | from Sendspin bridge state; `unknown` if unavailable |

Not published intentionally: `number` absolute volume, `switch` power, bass/woofer, sound modes, night mode, EQ. See [`COMMANDS.md`](COMMANDS.md).

### Consolidated state JSON

`samsung_soundbar/<node_id>/state` (retained) contains:

```json
{
  "state": "connected",
  "power": "on",
  "power_estimated": false,
  "source": 6,
  "source_label": "Bluetooth",
  "source_confirmed": true,
  "spp_connected": true,
  "bluetooth_connected": true,
  "streaming": false,
  "playback_intent": "music",
  "stop_reason": "none",
  "manual_override": false,
  "reconnect_attempt": 0,
  "volume": 20,
  "volume_max": 50,
  "muted": false,
  "bt_power": true,
  "model": "HW-K450",
  "product": 1,
  "rssi": -64,
  "bridge_standby": false,
  "bridge_reconnecting": false,
  "bridge_health": "healthy",
  "last_error": null
}
```

## 2. MQTT commands

All commands are published on `samsung_soundbar/<node_id>/cmd/<action>` and are **never retained**.

| Action | Payload | Effect |
|---|---|---|
| `source` | `D.IN`, `Bluetooth`, `AUX`, `HDMI`, `USB` | select source; `Bluetooth` = prepare music sequence |
| `prepare_music` | `PRESS` | prepare A2DP without starting playback |
| `music_play` | `PRESS` | prepare + MA `players/cmd/play` |
| `return_to_tv` | `PRESS` | pause MA + release A2DP + select `D.IN` |
| `power_off` | `PRESS` | pause MA + release A2DP + send `POWER` |
| `reconnect` | `PRESS` | explicit reconnect (source unchanged) |
| `refresh` | `PRESS` | query state if already connected |
| `mute` | `ON` / `OFF` | toggle only if needed, then read back |
| `volume_up` / `volume_down` | `PRESS` | relative SPP ±1 |
| `play_pause`, `stop`, `next`, `previous`, `repeat` | `PRESS` | SPP transport |
| `disconnect` | `PRESS` | release A2DP, close SPP, mark explicit disconnect (not exposed in discovery by default) |

## 3. Music start without losing the first seconds

Home Assistant `button.press` is fire-and-forget over MQTT: the service call returns before the controller has finished preparing A2DP. Use a script that waits for the bridge's `bluetooth_connected` attribute, then calls `media_player.play_media`.

[`examples/homeassistant/scripts.yaml`](../examples/homeassistant/scripts.yaml) provides:

- `script.soundbar_prepare_music` — press `button.soundbar_prepare_bluetooth`, then wait until `state_attr('sensor.soundbar_state','bluetooth_connected')` is true and `bridge_standby` is false (timeout 15 s).
- `script.soundbar_play_media` — calls `soundbar_prepare_music`, then `media_player.play_media` on the Music Assistant player.
- `script.soundbar_return_to_tv` — pauses MA and presses `button.soundbar_return_to_tv`.
- `script.soundbar_power_off` — presses `button.soundbar_power_off`.
- `script.soundbar_resume_music` — presses `button.soundbar_start_music`.

Example call from an automation or dashboard:

```yaml
action: script.soundbar_play_media
data:
  media_content_id: "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"
  media_content_type: playlist
```

The exact `media_content_id` format depends on your Music Assistant providers (Spotify URI, radio URL, library URI, etc.). Browsing and choosing media stays in Music Assistant.

### Starting playback from the Music Assistant UI or Spotify Connect

If playback is started directly in Music Assistant (not via the script), the bridge is not involved until you press **Prepare Bluetooth** / select `Bluetooth` first. Recommended flow:

1. Press `button.soundbar_prepare_bluetooth` (or run `script.soundbar_prepare_music`).
2. Start the track in Music Assistant / Spotify Connect.
3. The player is already connected over A2DP, so the first seconds play normally.

`button.soundbar_start_music` resumes the current Music Assistant queue once preparation is ready, which is convenient for a “Resume music” dashboard button.

## 4. Dashboard

See [`examples/homeassistant/dashboard.yaml`](../examples/homeassistant/dashboard.yaml). It combines:

- the Music Assistant `media_player` card (playback, artwork, title, volume);
- source, mute, state, Bluetooth/streaming binaries, reported volume, stop reason, RSSI;
- buttons: prepare Bluetooth, start music, return to TV, power off, volume ±, reconnect, refresh.

## 5. Voice control (Assist / Home Assistant Voice)

Use native Assist media intents against the Music Assistant `media_player` and expose the scripts/buttons as Assist entities or script aliases.

| Spoken request | Mechanism |
|---|---|
| “Play music in the living room” / “Play my Spotify playlist” / “Put on jazz” | Native Assist media intents target the Music Assistant `media_player.soundbar`. Ensure `script.soundbar_prepare_music` ran first (automation, dashboard, or a “music mode” script); the MA provider resolves Spotify/radio/library queries. |
| “Turn up / down the volume” | Native Assist volume intent on `media_player.soundbar` (A2DP volume via MA) or `button.soundbar_volume_up/down` for the bar's own level on D.IN. |
| “Stop the music” | Native Assist pause/stop on `media_player.soundbar`; optional automation calls `button.soundbar_return_to_tv` if you want TV audio restored. |
| “Put the soundbar back on TV” | Script alias `Soundbar Return to TV` → `script.soundbar_return_to_tv` (pause MA + release A2DP + D.IN). |
| “Turn off the soundbar” | Script alias `Soundbar Power Off` → `script.soundbar_power_off` (button `soundbar_power_off`). |
| “Reconnect the soundbar” | Script alias → `button.soundbar_reconnect`. |

Recommended voice setup:

1. In **Settings → Voice assistants → Assist**, expose `media_player.soundbar` and the `script.soundbar_*` entities to Assist.
2. Give the scripts voice-friendly aliases (e.g. “Return the soundbar to TV”, “Turn off the soundbar”).
3. For “play X in the living room” flows that must work from standby/TV, create a HA script/automation that calls `script.soundbar_prepare_music` before the media intent (or add a HA **Assist** intent/automation trigger of your choice). No custom voice server is implemented here.

## 6. Automations

By default (`[music_assistant] enabled = false`), the controller has no Music Assistant API token and therefore cannot pause MA itself. [`examples/homeassistant/automations.yaml`](../examples/homeassistant/automations.yaml) is then the normal way to pause `media_player.soundbar` when the bar leaves Bluetooth; the controller still releases A2DP through Sendspin and enforces manual priority. If you enable the optional Music Assistant API integration, the controller pauses MA itself and the automation becomes defense-in-depth. The automation file also creates a persistent notification when `sensor.soundbar_stop_reason` becomes `reconnect_failed`.

## 7. MQTT debugging

```bash
# State + availability (retained)
mosquitto_sub -h BROKER -v -t 'samsung_soundbar/soundbar/state' -t 'samsung_soundbar/soundbar/availability'

# Discovery configs
mosquitto_sub -h BROKER -v -t 'homeassistant/+/samsung_soundbar_soundbar/+/config'

# Sendspin bridge state and commands (from/to bridge)
mosquitto_sub -h BROKER -v -t 'sendspin/+/state' -t 'sendspin/+/cmd/+'

# Manual test: switch to D.IN (non-retained)
mosquitto_pub -h BROKER -t 'samsung_soundbar/soundbar/cmd/source' -m 'D.IN'
```

The state topic is retained; command topics must not be retained. If you use `mosquitto_pub -r` by mistake, clear it with `-r -n`.

## 8. Renaming and multiple soundbars

- Entity IDs are `<component>.<app.node_id>_<object_id>`. With the default `node_id = "soundbar"` they are `select.soundbar_source`, `button.soundbar_prepare_bluetooth`, `sensor.soundbar_state`, etc. Change `node_id` before the first start to use another prefix; discovery `unique_id` values are also based on it.
- Multiple soundbars: run one container per soundbar with a distinct `app.node_id` (hence entity prefix), `mqtt.topic_prefix`, MQTT `client_id`, `bluetooth.mac` and Sendspin/MA `player_id`. Each instance needs its own dedicated Bluetooth adapter (or at least its own A2DP link budget) and config file.
- To rename entity IDs after discovery in a single-soundbar setup, customize them in Home Assistant; the MQTT topics remain stable.
