# Installation

Target: **Home Assistant Container** on a Linux mini-PC (the same host can also run Sendspin Bluetooth Bridge and Music Assistant). No Home Assistant runtime is required for development or tests.

## 1. Host prerequisites

| Component | Requirement |
|---|---|
| OS / Docker | Linux x86_64 or arm64, Docker Engine + Compose v2 |
| Bluetooth | BlueZ running on the **host**, dedicated Bluetooth Classic (BR/EDR) USB adapter |
| Pairing | Soundbar paired and trusted once on the host (`bluetoothctl`) |
| Audio | PipeWire/PulseAudio managed by the host / Sendspin bridge (not used directly by this service) |
| MQTT | Existing broker reachable from the container (e.g. Mosquitto add-on/container) |
| Music Assistant | **Mandatory** long-lived API token + player ID (`SSB_MA_TOKEN`, `SSB_MA_PLAYER_ID`) for pause/play, auto-wake and post-outage resume |
| Home Assistant | MQTT integration + MQTT Discovery enabled; Music Assistant integration for the player |

The container never starts `bluetoothd`, never resets the adapter and does not manage Zigbee/Thread dongles.

## 2. Pair the soundbar once on the host

```bash
bluetoothctl
# inside bluetoothctl
power on
agent on
default-agent
scan on
# wait for "[Samsung] Soundbar ..." / "HW-K450", note its MAC
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
connect AA:BB:CC:DD:EE:FF
info AA:BB:CC:DD:EE:FF
```

Notes:

- With two adapters (e.g. an existing classic dongle for tests + the long-range ZEXMTE dongle), BlueZ routes the connection; `adapter` (`SSB_BT_ADAPTER`, default `hci0`) is used for the read-only sysfs presence check that detects dongle/VirtualHere outages. Set it to the controller that actually serves the soundbar. Use a **dedicated** adapter for the soundbar when possible.
- Verify that the A2DP sink profile is available. With Sendspin Bluetooth Bridge installed, use its Hardware/Devices page; otherwise `pactl list cards` / `wpctl status` should show the soundbar.
- SPP uses RFCOMM. The Android app falls back through channels 1 and 2; the same default list is used here (`bluetooth.spp_channels = [1, 2]`). If you know the SDP channel, put it first.

## 3. Check D-Bus / socket permissions

The container needs to open an RFCOMM socket to the paired device. On Linux this requires `CAP_NET_RAW` (not full `privileged`). BlueZ itself runs on the host and is reached through `/run/dbus/system_bus_socket`.

```bash
ls -l /run/dbus/system_bus_socket
getent group messagebus   # typical group allowed to use the system bus
```

- No `group_add` or `.env` setting is required: the container entrypoint starts as root, joins the group that owns the mounted `/run/dbus/system_bus_socket`, grants the single ambient `CAP_NET_RAW` capability needed by RFCOMM, then immediately drops to the unprivileged `appuser` (UID/GID 1000). Docker's default capability set already contains `NET_RAW`; do **not** set `user:` or `cap_drop: ALL` in Compose. No `privileged: true`, no `NET_ADMIN`.
- Make `./config` readable by UID 1000 if you use a config file: `sudo chown -R 1000:1000 ./config` (or `chmod 644 config.toml`).

## 4. Configure in Compose (no `.env`, no config file)

All settings are ordinary environment variables written directly in `docker-compose.yml`. Music Assistant is **mandatory**:

```yaml
    environment:
      SSB_APP_NODE_ID: "soundbar"
      SSB_APP_NAME: "Soundbar Salon"
      SSB_APP_MODEL: "HW-K450"
      SSB_LOG_LEVEL: "INFO"

      SSB_MQTT_HOST: "127.0.0.1"
      SSB_MQTT_PORT: "1883"
      SSB_MQTT_USERNAME: "CHANGE_ME_MQTT_USER"
      SSB_MQTT_PASSWORD: "CHANGE_ME_MQTT_PASSWORD"
      SSB_DISCOVERY_PREFIX: "homeassistant"

      SSB_BT_MAC: ""                  # empty = auto-detect paired Samsung soundbar in BlueZ
      SSB_BT_ADAPTER: "hci0"          # host controller used for read-only outage detection
      SSB_SENDSPIN_PLAYER_ID: ""      # empty = auto-detect via Sendspin MQTT discovery

      SSB_MA_URL: "http://127.0.0.1:8095"
      SSB_MA_TOKEN: "CHANGE_ME_MA_TOKEN"
      SSB_MA_PLAYER_ID: "CHANGE_ME_MA_PLAYER_ID"
```

Only the `CHANGE_ME_*` values need editing:

- MQTT credentials: if the broker allows anonymous, leave username/password empty. Otherwise use the existing broker user/password (same values as Zigbee2MQTT/HA MQTT if applicable).
- Music Assistant token: MA UI → **Settings → Profile → Security → long-lived access tokens**.
- `SSB_MA_PLAYER_ID`: the Music Assistant **player ID** of the soundbar, shown at the top of the individual player settings in MA (Settings → Players → soundbar). It is usually a cryptic UUID/string, not necessarily the Home Assistant `media_player` entity ID. Startup fails with a clear message if the token or player ID is missing.

What stays automatic:

- **Soundbar MAC**: detected from the host's paired BlueZ devices (`[Samsung] Soundbar…`, `HW-K450…`). Set `SSB_BT_MAC` only if several paired soundbars match, or if you disable auto-detection.
- **Sendspin player ID**: Sendspin Bluetooth Bridge's retained HA discovery is matched on the soundbar MAC; its `state_topic = sendspin/<player_id>/state` gives the ID and command prefix. Set `SSB_SENDSPIN_PLAYER_ID` only to bypass detection.
- **D-Bus socket group**: the entrypoint joins the socket's owning group automatically; no `group_add`.

A TOML file (`config/config.toml`) is still supported for non-Docker development (`SSB_CONFIG=...`), but the Docker image and Compose do not need one. To validate the Compose environment without starting the long-running service:

```bash
docker compose run --rm samsung-soundbar-bridge samsung-soundbar-bridge --check-config
# or simply check env resolution without Docker:
SSB_MA_TOKEN=... SSB_MA_PLAYER_ID=... samsung-soundbar-bridge --check-config
```

## 5. Start with Docker Compose

```bash
cp docker-compose.example.yml docker-compose.yml
# For a local build, uncomment `build: .` and use `image: samsung-soundbar-bridge:local`:
#   docker compose up -d --build
docker compose up -d
docker compose logs -f samsung-soundbar-bridge
```

Expected logs:

```text
Starting Samsung Soundbar Bridge 0.1.0
Soundbar Soundbar Salon (HW-K450) at AA:BB:CC:DD:EE:FF; RFCOMM channels=[1, 2]; ...
MQTT 127.0.0.1:1883 topic_prefix=samsung_soundbar/soundbar ...
Startup policy: auto_connect_on_start=False; unknown_disconnect=manual; ...
MQTT connected ...
Using auto-detected soundbar MAC AA:BB:CC:DD:EE:FF
Published 26 Home Assistant discovery payloads
```

At startup the service **does not connect to the soundbar**. It only connects to MQTT and publishes availability/discovery/state. This is intentional: a reboot must not wake the bar or interrupt TV.

Health:

```bash
docker inspect --format '{{.State.Health.Status}}' samsung-soundbar-bridge
# or
docker compose exec samsung-soundbar-bridge samsung-soundbar-bridge --healthcheck
```

## 6. Home Assistant discovery

1. Ensure the MQTT integration is configured and connected to the same broker.
2. After the container starts, go to **Settings → Devices & Services → MQTT** (or **Devices**). A device **Soundbar Salon** (from `app.name`) should appear with entities:
   - `select.soundbar_source`
   - `button.soundbar_prepare_music`, `button.soundbar_return_to_tv`, `button.soundbar_power_off`, `button.soundbar_reconnect`, `button.soundbar_refresh`, `button.soundbar_volume_up`, `button.soundbar_volume_down`, ... (+ `button.soundbar_music_play` if MA is enabled)
   - `switch.soundbar_mute`
   - `binary_sensor.soundbar_bluetooth`, `binary_sensor.soundbar_streaming`, `binary_sensor.soundbar_reconnecting`, `binary_sensor.soundbar_external_source`
   - `sensor.soundbar_status`, `sensor.soundbar_source_active`, `sensor.soundbar_volume`, `sensor.soundbar_disconnect_reason`, `sensor.soundbar_power`, `sensor.soundbar_model`, `sensor.soundbar_rssi`.
3. If entities are unavailable, check `topic_prefix` and the MQTT integration. Discovery configs are retained; restarting HA does not lose them.

See [`HOME_ASSISTANT.md`](HOME_ASSISTANT.md) for scripts, dashboard and voice examples.

## 7. First hardware checks

Do these in order; stop at the first failure and read the logs at `log_level = "DEBUG"` (frames are logged as `TX`/`RX`).

1. **Explicit reconnect** — use `button.soundbar_reconnect` or `button.soundbar_refresh` (refresh only queries if SPP is already connected). Logs should show `Samsung SPP driver connected`, `TX FF 08 02 01 01`, and a `SYSTEM_INFO` response with `HW-K450`.
   - If RFCOMM fails: check bar pairing, bar power, dongle, `spp_channels`, and `CAP_NET_RAW`. The bar must be reachable; `Bluetooth Power` on the bar should be enabled for wake-up.
2. **D.IN** — press `button.soundbar_return_to_tv` while the bar is reachable. TV audio should return. In HA `sensor.soundbar_status` becomes `external_source`, `sensor.soundbar_source_active` = `D.IN`.
3. **Prepare Bluetooth** — press `button.soundbar_prepare_music`. Logs should show source `Mobile` confirmation, then Sendspin `reconnect` (or `set_standby OFF`), then `bluetooth_connected=true` in the bridge state. `sensor.soundbar_status` should become `connected` (or `playing` if audio already flows).
4. **Playback** — in Music Assistant play Spotify/radio to the soundbar player. `binary_sensor.soundbar_streaming` and `sensor.soundbar_status=playing` should follow. Volume via the Music Assistant player (A2DP).
5. **Manual priority** — while playing, use the physical remote to select D.IN. The bar should report `SWITCH_SOURCE` over SPP; the bridge pauses MA, sends Sendspin standby, and stays in `external_source`. It must **not** jump back to Bluetooth.
6. **Power off** — press `button.soundbar_power_off`; check that the bar turns off/standby and that no reconnect occurs. Then test wake via `button.soundbar_prepare_music` with Bluetooth Power enabled.
7. **Radio loss** — move the bar out of range while playing; expect `reconnecting` and attempts 1..3, then either recovery or `error` + `reconnect_failed`. Default unknown disconnects do **not** retry.

The full test plan is in [`TESTING.md`](TESTING.md).

## 8. Using Local Audio instead of Sendspin Bluetooth Bridge

If you do not want Sendspin Bluetooth Bridge:

1. Run Music Assistant's **Local Audio** app (`music-assistant/local-audio-addon`) on the same host and choose the soundbar A2DP sink as its output. It appears in MA as a Sendspin player.
2. With auto-detection enabled (default), no Sendspin bridge discovery exists for the soundbar, so the bridge logs a warning and continues with **SPP-only readiness** (it selects `Mobile` and returns success without waiting for `bluetooth_connected`); set `[sendspin] enabled = false` explicitly if you want to silence the warning.
   - Manage A2DP connection/reconnection with host scripts/systemd; the SPP controller still selects D.IN/Mobile, powers off, queries state, and reports the state via MQTT.
   - A2DP reconnection/standby is not handled by Local Audio, so radio-loss recovery of the audio link is your responsibility. Sendspin BT Bridge is recommended when you want the automated lifecycle.

## 9. Without Docker (development / systemd)

```bash
python3.13 -m venv .venv
. .venv/bin/activate
pip install -e .
SSB_MA_TOKEN=... SSB_MA_PLAYER_ID=... SSB_CONFIG=./config/config.toml samsung-soundbar-bridge
```

On the host, install the `samsung-soundbar-bridge` systemd service if desired; run as a user in the `messagebus` group or with `AmbientCapabilities=CAP_NET_RAW` (and no `bluetoothd` management).

## 10. Home Assistant OS (App/add-on) later

The service is designed to be packageable as a Home Assistant App: it needs host D-Bus access, `NET_RAW`, MQTT configuration, and optionally the Supervisor MQTT service credentials. This repository currently ships Docker/Compose; an add-on wrapper can be added after hardware validation.

## 11. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `Unable to connect RFCOMM SPP ... channel 1/2` | Bar off/out of range, not paired on this host, wrong MAC, wrong channel list, or missing `NET_RAW`. Check `bluetoothctl info` and logs. |
| `AF_BLUETOOTH` / `BTPROTO_RFCOMM` missing | Python was built without Bluetooth socket support; use the official Docker image (Python 3.13 slim has it). |
| Permission denied on `/run/dbus/system_bus_socket` | Check that the socket is mounted at `/run/dbus/system_bus_socket` and readable; the entrypoint automatically joins its owning group. |
| MQTT keeps reconnecting | Broker host/port/credentials; with host networking the local broker is `127.0.0.1`; if the broker is elsewhere set `[mqtt] host` in config.toml. |
| Discovery entities absent | `discovery_prefix` must match HA MQTT; check retained topics with `mosquitto_sub -t 'homeassistant/#' -v`; restart MQTT integration after first discovery if needed. |
| `prepare_music` fails at “soundbar refused Bluetooth source” | Bar returned a source other than 6; bar may be in a mode/state refusing the request, or Bluetooth Power is off. Check `TX/RX` logs. |
| `Bluetooth audio output was not confirmed` | A Sendspin bridge was detected/bound but A2DP did not come up within `wake_timeout`: check the bridge UI and `sendspin/<player_id>/state`. If no bridge exists, prepare succeeds without readiness confirmation instead. |
| `Bluetooth soundbar discovery failed` | Pair the bar on the host first (`bluetoothctl`), mount the D-Bus socket, or set `[bluetooth] mac` explicitly. |
| `power_off unavailable` | SPP not connected; the controller never reconnects just to power off. Press Reconnect or prepare music first. |
| Music stops when TV is selected, then auto-reconnects? | Should not happen. Check the bar actually sent `SWITCH_SOURCE` and logs show `Manual takeover`; if not, validate/enable `probe_source_on_stream_stop`. |
| Volume slider in Music Assistant moves but D.IN volume doesn't change | MA volume controls A2DP only. Use `button.soundbar_volume_up/down` for the bar's own volume on D.IN/AUX/HDMI/USB. |
