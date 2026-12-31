# Samsung Soundbar Bridge

Turn an older Samsung Bluetooth soundbar (target: **HW-K450**, 2016) into a connected music player for **Home Assistant**, **Music Assistant** and **Spotify** — without modifying the soundbar and without a phone in the playback path.

The project is a **companion controller** for [Sendspin Bluetooth Bridge](https://github.com/trudenboy/sendspin-bt-bridge) and [Music Assistant](https://github.com/music-assistant/server):

- **Audio** stays A2DP, owned by BlueZ + PipeWire/PulseAudio + Sendspin Bluetooth Bridge.
- **Control** uses the soundbar's Bluetooth Classic **SPP/RFCOMM** protocol (reverse-engineered from the Samsung Audio Remote Android app).
- **Coordination** makes the user's physical remote control win over automation: a manual switch to TV/AUX or a power-off stops playback and prevents automatic reconnection.

```text
Home Assistant Voice / App / Spotify / Music Assistant UI
                    │
                    ▼
             Music Assistant
                    │  Sendspin (LAN)
                    ▼
        Sendspin Bluetooth Bridge ────── A2DP ─────► BlueZ ─► USB dongle ─► Samsung HW-K450
                    ▲                                                            │
              MQTT state/commands                                           RFCOMM/SPP
                    │                                                            │
        Samsung Soundbar Bridge (this project) ───────── SPP ────────► BlueZ ───┘
                    ▲
                  MQTT / MQTT Discovery
                    │
             Home Assistant
```

**Guide de démarrage pas à pas (français, pour HA Container + la barre seule)** : [`docs/GUIDE_DEMARRAGE.md`](docs/GUIDE_DEMARRAGE.md).
**Compatibilité vérifiée au 31/12/2026** : HA Core 2026.12.4, Music Assistant 2.11.3, Sendspin Bluetooth Bridge v3.5.1 — détail dans [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md).


> **Project status: alpha (v0.1.0) — static validation complete, hardware validation pending.**
> The protocol, state machine, discovery payloads and orchestration are covered by automated tests and an in-memory HW-K450 simulator. No physical HW-K450 was available while writing this version: commands marked *hardware pending* in [`docs/COMMANDS.md`](docs/COMMANDS.md) still need bench validation. Unsupported or unproven features are deliberately **not** exposed in Home Assistant.

## Why a companion service?

Sendspin Bluetooth Bridge already solves A2DP, BlueZ pairing/reconnection, Sendspin/Music Assistant plumbing, diagnostics and HA discovery. It has **no RFCOMM/SPP support** (checked in its source at commit `0b7070b`, 2026-12-18). Re-implementing that stack here would duplicate code and create Bluetooth conflicts.

This project therefore focuses on the missing piece: a small, well-tested **Samsung SPP driver + state machine + HA/MQTT control surface** that coordinates with the bridge through its existing MQTT topics. The protocol layer is isolated from Bluetooth and MQTT, so a future contribution of a Samsung control provider to Sendspin Bluetooth Bridge can reuse it directly. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Features

- **Direct source selection** over SPP: `D.IN` (optical), `Bluetooth`/A2DP, `AUX`, `HDMI`, `USB`.
- **Music preparation sequence**: wake/connect SPP → ensure Bluetooth Power → select A2DP source → ask Sendspin bridge to bring the A2DP link up → wait for confirmation before starting playback (avoids losing the first seconds).
- **Return to TV** (`D.IN`): pauses Music Assistant, parks the Sendspin bridge in standby (releases A2DP), selects D.IN over SPP.
- **Manual priority**:
  - external source change on the bar → pause MA, release A2DP, cancel retries, wait for a new explicit music request;
  - power-off notice → standby, no retry;
  - radio loss → controlled retry with backoff and a hard attempt limit only when the disconnect cause is clearly a radio error;
  - unknown disconnect → manual takeover by default (`unknown_disconnect = "manual"`), with an opt-in retry policy.
- **Safe startup**: never connects on startup by default, so a server reboot cannot wake the bar or interrupt TV.
- **Home Assistant MQTT Discovery** with LWT availability, retained discovery/state, non-retained commands, stable entity IDs (`select.soundbar_source`, `binary_sensor.soundbar_bluetooth`, ...).
- **No fake entities**: no absolute-volume `number`, no power-on `switch`, no bass or sound-mode selector — those are not validated on the HW-K450.
- **Docker-ready**: Dockerfile, Compose example, GHCR publish workflow, healthcheck, non-privileged (`NET_RAW` only), host BlueZ over D-Bus, no bluetoothd in the container.
- **Diagnostics**: TX/RX frames at DEBUG, state transitions, reconnect reasons, RSSI from Sendspin state, no token logging.

## What is validated (and what is not)

| Area | Status |
|---|---|
| SPP transport UUID `00001101…`, RFCOMM channels 1→2 fallback | Validated by static analysis; hardware pending |
| Frame format, checksums, command builders, response decoders | Validated by unit tests against research bytes |
| `D.IN` (`FF 0B 02 67 01`), A2DP (`FF 0B 02 67 06`), AUX/HDMI/USB | Validated by static analysis; hardware pending |
| Volume relative, mute toggle + query, BT Power, SYSTEM_INFO | Validated by static analysis; hardware pending |
| Power-off command (`FF 0B 02 20 01`) | Used by the Android app as power-off request; hardware effect pending |
| Absolute volume, bass level, sound modes | **Not supported / not validated** — not exposed |
| A2DP + SPP concurrency on one Linux adapter | Strongly supported by app behaviour; hardware pending |
| Manual source-change detection | Uses unsolicited `SWITCH_SOURCE` response; optional `GET_CURRENT_SOURCE` probe is opt-in (hardware pending) |
| Sendspin MQTT command/state names | Checked against Sendspin BT Bridge source `0b7070b`; broker integration pending |

The full protocol analysis is in [`docs/research/PROTOCOL.md`](docs/research/PROTOCOL.md), [`docs/research/FINDINGS.md`](docs/research/FINDINGS.md) and [`docs/research/commands.json`](docs/research/commands.json).

## Quick start (development)

Requirements: Python ≥ 3.11 (3.13 recommended), no Bluetooth hardware needed for tests.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check src tests
samsung-soundbar-bridge --config examples/config.toml --check-config
samsung-soundbar-bridge --config examples/config.toml --dump-discovery | head -40
```

Run the simulator-backed test suite or build an offline demo with `SimulatedSoundbarTransport` (see `tests/conftest.py`). There is no Home Assistant runtime dependency.

## Quick start (Docker / Home Assistant Container)

1. Pair the soundbar once with the **host** BlueZ (see [`docs/INSTALL.md`](docs/INSTALL.md)):
   ```bash
   bluetoothctl
   power on
   agent on
   default-agent
   scan on
   # [Samsung] Soundbar ... / HW-K450 ...
   pair AA:BB:CC:DD:EE:FF
   trust AA:BB:CC:DD:EE:FF
   ```
2. Copy [`docker-compose.example.yml`](docker-compose.example.yml) to `docker-compose.yml`; replace the GHCR image with your build or `.` for local build.
3. Edit the `environment:` block directly in `docker-compose.yml` — no `.env` and no config file:
   - `SSB_MQTT_HOST` / `SSB_MQTT_USERNAME` / `SSB_MQTT_PASSWORD` (or leave empty for an anonymous local broker);
   - `SSB_MA_URL` / **`SSB_MA_TOKEN`** / **`SSB_MA_PLAYER_ID`** — Music Assistant is mandatory; the token is created in MA UI → Settings → Profile → Security;
   - `SSB_BT_MAC` can stay empty: the MAC is auto-detected from the host's paired BlueZ devices;
   - `SSB_SENDSPIN_PLAYER_ID` can stay empty: it is auto-detected from Sendspin Bluetooth Bridge's retained HA MQTT discovery using the soundbar Bluetooth MAC.
4. Start:
   ```bash
   docker compose up -d --build
   docker compose logs -f samsung-soundbar-bridge
   ```
   If Sendspin BT Bridge is not running, SPP control still works and A2DP readiness confirmation is skipped. Music Assistant is always used for pause/play/resume.
5. In Home Assistant, MQTT Discovery creates a **Soundbar** device with `select.soundbar_source`, `binary_sensor.soundbar_bluetooth`, `sensor.soundbar_state`, buttons, etc. Music Assistant remains the only `media_player` for playback.

See [`docs/INSTALL.md`](docs/INSTALL.md) for host preparation, permissions, BlueZ vs container boundaries and troubleshooting.

## Home Assistant usage

Entity IDs are stable and independent of the display name: `select.soundbar_source`, `button.soundbar_prepare_bluetooth`, `button.soundbar_return_to_tv`, `button.soundbar_start_music`, `binary_sensor.soundbar_bluetooth`, `binary_sensor.soundbar_streaming`, `sensor.soundbar_state`, `sensor.soundbar_stop_reason`, `sensor.soundbar_rssi`, `sensor.soundbar_volume`, `switch.soundbar_mute`, etc.

Recommended flow:

```yaml
# Prepare A2DP, then start Spotify / radio / library playback in Music Assistant
- action: script.soundbar_prepare_music
- action: media_player.play_media
  target: { entity_id: media_player.soundbar }
  data: { media_content_id: "spotify:playlist:...", media_content_type: music }

# Return to TV
- action: media_player.media_pause
  target: { entity_id: media_player.soundbar }
- action: button.press
  target: { entity_id: button.soundbar_return_to_tv }
```

Examples are provided in [`examples/homeassistant/`](examples/homeassistant/):

- [`scripts.yaml`](examples/homeassistant/scripts.yaml) — prepare/play/resume/return-to-TV/power-off scripts;
- [`automations.yaml`](examples/homeassistant/automations.yaml) — defense-in-depth pause and failure notification;
- [`dashboard.yaml`](examples/homeassistant/dashboard.yaml) — Lovelace card with Music Assistant player, source, volume, state and buttons.

Voice control uses native Home Assistant Assist media intents against the Music Assistant `media_player` plus the scripts above (e.g. “turn off the soundbar”, “put the TV back on”). No custom voice stack is included. Details: [`docs/HOME_ASSISTANT.md`](docs/HOME_ASSISTANT.md).

## Configuration summary

TOML file, see [`examples/config.toml`](examples/config.toml) for all keys and comments.

| Section | Key points |
|---|---|
| `[app]` | `node_id` (stable ID), `name`, `model`, `log_level` (`DEBUG` logs TX/RX frames) |
| `[mqtt]` | `host`, `port`, `username`, TLS, `discovery_prefix`, `topic_prefix`, `client_id` |
| `[bluetooth]` | optional `mac` (auto-detected if empty), `auto_detect` (default true), `name_hint`, informational `adapter`, `spp_channels` |
| `[soundbar]` | validated `sources`, timeouts, `ensure_bt_power_on_music`, optional `probe_source_on_stream_stop` |
| `[sendspin]` | `enabled` (true), `auto_detect` (true), optional `player_id` override, optional topics, `wake_timeout`, `discovery_timeout` |
| `[music_assistant]` | **required** (enabled by default): `url`, `player_id` (`SSB_MA_PLAYER_ID`), `token` (`SSB_MA_TOKEN`) |
| `[reconnect]` | `max_attempts`, `backoff_seconds`, `unknown_disconnect` (`manual` default / `reconnect`) |
| `[automation]` | `auto_connect_on_start` (**false**), pause/release policies |

Docker configuration is done **entirely through environment variables set directly in `docker-compose.yml`** (no `.env`, no config file). The same variables can also be set in the shell for development; a TOML file remains supported for non-Docker use.

Required in Compose:

- `SSB_MA_TOKEN` and `SSB_MA_PLAYER_ID` (Music Assistant is mandatory; startup fails with a clear error if either is missing).

Optional overrides:

- `SSB_MQTT_HOST` (default `127.0.0.1`), `SSB_MQTT_PORT`, `SSB_MQTT_USERNAME`, `SSB_MQTT_PASSWORD`, `SSB_MQTT_TLS`, `SSB_DISCOVERY_PREFIX` (default `homeassistant`), `SSB_TOPIC_PREFIX`, `SSB_MQTT_CLIENT_ID`;
- `SSB_BT_MAC` (empty = auto-detect), `SSB_SENDSPIN_PLAYER_ID` (empty = auto-detect via MQTT discovery), `SSB_MA_URL` (default `http://127.0.0.1:8095`), `SSB_MA_ENABLED` (default `true`);
- `SSB_APP_NODE_ID` (default `soundbar`), `SSB_APP_NAME`, `SSB_APP_MODEL`, `SSB_LOG_LEVEL`, `SSB_CONFIG`.

About the “player ID”: Sendspin Bluetooth Bridge (a separate service) names its MQTT topics using its own player ID, e.g. `sendspin/<player_id>/state`. You do not need to know it: the bridge reads Sendspin's retained Home Assistant discovery message for the soundbar Bluetooth MAC and extracts `state_topic = sendspin/<player_id>/state` automatically. The Music Assistant player ID (`SSB_MA_PLAYER_ID`) is the MA player entity ID used for `players/cmd/pause|play`.

## MQTT topics

With `topic_prefix = "samsung_soundbar/soundbar"`:

| Topic | Retained | Direction | Purpose |
|---|---|---|---|
| `samsung_soundbar/soundbar/availability` | yes (LWT) | bridge → HA | `online` / `offline` |
| `samsung_soundbar/soundbar/state` | yes | bridge → HA | consolidated JSON state (never commands) |
| `samsung_soundbar/soundbar/cmd/<action>` | **no** | HA → bridge | `source`, `power_off`, `prepare_music`, `music_play`, `return_to_tv`, `reconnect`, `refresh`, `disconnect`, `volume_up`, `volume_down`, `mute`, `play_pause`, `stop`, `next`, `previous`, `repeat` |
| `sendspin/<player_id>/state` | yes | Sendspin bridge → here | Bluetooth/A2DP/standby/reconnecting/RSSI telemetry |
| `sendspin/<player_id>/cmd/<command>` | **no** | here → Sendspin bridge | `set_standby`, `reconnect`, `claim_audio`, `set_enabled` |

Discovery configs are retained; command messages are published non-retained. User commands are never stored in retained topics.

## Repository layout

```text
src/samsung_soundbar_bridge/
  protocol.py       pure SPP framing, command builders, response decoders
  transport.py      Linux RFCOMM socket transport (BlueZ on host)
  driver.py         async TX/RX loop, request/response correlation
  state.py          explicit state machine + snapshot (manual-priority rules)
  coordinator.py    orchestration: source/TV/power/reconnect/MA/Sendspin side effects
  integrations/     Sendspin MQTT adapter, Music Assistant HTTP client
  mqtt.py           HA MQTT Discovery, LWT, command dispatch, state publishing
  simulator.py      in-memory HW-K450 for tests and offline demos
  service.py        wiring and lifecycle
  __main__.py       CLI (run, --check-config, --dump-discovery, --healthcheck)
tests/              75+ unit/async tests (protocol, state machine, driver, coordinator, MQTT, config)
docs/               architecture, install, HA, commands, validation plan, research archive
examples/           config, Docker Compose, Home Assistant scripts/automations/dashboard
```

## Limitations and safety

- No physical HW-K450 validation yet: see [`docs/TESTING.md`](docs/TESTING.md) for the bench checklist.
- `POWER` is a **power-off request** only; there is no validated power-on command. Wake-up relies on Bluetooth Power + ACL/A2DP reconnection, triggered only by explicit user action.
- No absolute SPP volume. A2DP volume is controlled by the Music Assistant player; SPP `volume_up/down` buttons act on the bar and are most useful for D.IN/AUX/HDMI/USB. Reported `sensor.soundbar_volume` is the raw level/max returned by the bar.
- Bass/woofer, sound modes, night mode and EQ commands exist in the research catalogue but are used only by the Android app's GIGA/SAT remote and are **not exposed**.
- A manual source change must be reported by the bar over SPP (as in the Android app). If your firmware does not send unsolicited `SWITCH_SOURCE` frames, enable and validate `probe_source_on_stream_stop` (sends `GET_CURRENT_SOURCE` over the live SPP link after audio stops).
- Unknown SPP/ACL disconnects default to **manual takeover** (no automatic reconnect), as required for user priority. Set `unknown_disconnect = "reconnect"` only after understanding the trade-off.
- Do not run multiple instances against the same adapter/soundbar. No `bluetoothd` is started and no adapter reset is performed by this project.

## License

MIT — see [`LICENSE`](LICENSE). Compatible with the MIT-licensed Sendspin Bluetooth Bridge and Music Assistant integration approach. Protocol findings are an independent interoperability analysis; Samsung and HW-K450 are trademarks of Samsung Electronics.
