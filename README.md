# Samsung Soundbar Bridge

**Bring an old Bluetooth-only Samsung soundbar back to life** — as a real Home Assistant / Music Assistant / Spotify player, with **no proprietary app, no cloud account for the bar, and no phone in the playback path**.

Tested with a **Samsung HW-K450 (2016)**, pure Bluetooth Classic (A2DP audio + SPP/RFCOMM remote-control protocol). The soundbar itself is never modified: it still works as a normal TV/AUX/Bluetooth speaker with its remote.

> 🇫🇷 Guide pas à pas en français (Home Assistant Container + barre seule) : [`docs/GUIDE_DEMARRAGE.md`](docs/GUIDE_DEMARRAGE.md)

## The principle in one picture

An old Bluetooth-only bar has **two Bluetooth jobs**:

1. **Audio** — A2DP, a normal Bluetooth speaker link.
2. **Control** — SPP/RFCOMM, the proprietary channel used by Samsung's old phone app for source, volume, mute, power, etc.

[Sendspin Bluetooth Bridge](https://github.com/trudenboy/sendspin-bt-bridge) already owns A2DP + BlueZ + Music Assistant. This project is the missing **control + priority companion**: it speaks Samsung SPP and coordinates with Sendspin over MQTT.

```mermaid
flowchart LR
    subgraph sources["Where music comes from"]
        SP["Spotify app / Spotify Connect"]
        MAUI["Music Assistant app / web"]
        HAU["Home Assistant / Assist voice"]
    end

    subgraph server["Home server"]
        MQ["Mosquitto (MQTT)"]
        MA["Music Assistant"]
        SS["Sendspin BT Bridge"]
        SB["Samsung Soundbar Bridge<br/>(this project)"]
    end

    BAR["Old Samsung soundbar<br/>(Bluetooth only)"]

    SP --> MA
    MAUI --> MA
    HAU --> MA
    MA -->|"Sendspin stream"| SS
    SS -->|"A2DP audio"| BAR
    SB -->|"SPP/RFCOMM control"| BAR
    MQ --- SS
    MQ --- SB
    MQ --- MA
    HAU -->|"MQTT Discovery"| SB
```

### Audio and control are separate — on purpose

```mermaid
flowchart TB
    A["Audio path<br/>Music Assistant → Sendspin → A2DP → soundbar"] --> B["Keep it simple:<br/>normal Bluetooth A2DP"]
    C["Control path<br/>HA/Assist/dashboard → this bridge → SPP → soundbar"] --> D["Original Bluetooth remote protocol<br/>no proprietary phone app needed"]
    E["Priority rules<br/>manual remote/button always wins"] --> F["D.IN/AUX/TV selected → pause MA + release A2DP<br/>explicit Play → switch back to Bluetooth"]
```

### Why a companion? (and why it is “Bluetooth only, no fuss”)

- The soundbar does **not** need Wi-Fi, an app, an account, or a firmware hack: it is used exactly as a Bluetooth speaker.
- Sendspin Bluetooth Bridge already provides BlueZ pairing, A2DP sink profile, Sendspin/Music Assistant plumbing, reconnects and HA discovery.
- It has no Samsung RFCOMM/SPP support. This project adds a small, tested **Samsung SPP driver + state machine + MQTT/HA control surface**, and talks to Sendspin only through its public MQTT contract.
- If a human uses the soundbar remote or switches to **D.IN** (TV), Home Assistant stops Music Assistant, releases A2DP and **does not steal the bar back**. A new explicit Play/music request is required.

## Features

- **Source control** over SPP: `D.IN` (optical/TV), `Bluetooth` (A2DP), `AUX`, `HDMI`, `USB`.
- **Music preparation**: connect SPP → enable Bluetooth Power → wake A2DP via Sendspin → confirm audio output is ready → play.
- **Manual priority**:
  - source change on the bar itself → pause Music Assistant + release A2DP;
  - power-off notice → standby, no retry;
  - radio loss → controlled retry with backoff;
  - unknown disconnect → manual takeover by default.
- **Explicit, non-intrusive startup**: no SPP/A2DP connection at container start (never wakes the bar or interrupts TV on reboot).
- **Home Assistant MQTT Discovery**: stable entities (`select.soundbar_source`, `switch.soundbar_mute`, `button.soundbar_prepare_music`, `button.soundbar_music_play`, `button.soundbar_return_to_tv`, `button.soundbar_power_off`, volume buttons, sensors/binary sensors) and a Music Assistant `media_player` for playback.
- **Controls work on demand**: explicit SPP buttons reconnect SPP automatically if the bar dropped the control channel.
- **No fake entities**: no unvalidated absolute-volume number, no power-on switch, no bass/sound-mode selector.
- **Docker-ready**: non-root runtime with only `CAP_NET_RAW`, host BlueZ over D-Bus, healthcheck, no `.env`, no config file in Docker (all values directly in `environment:`).

## Quick start (Home Assistant Container)

### What you need

- A Linux host with **BlueZ** and a Bluetooth adapter (onboard or USB dongle) that can pair the soundbar.
- **Home Assistant** (Container is the tested setup) with the **MQTT** integration.
- **Mosquitto** MQTT broker reachable from the containers.
- **Music Assistant** (mandatory) with a music source (e.g. Spotify) and the **Sendspin** player provider.
- **Sendspin Bluetooth Bridge** running on the same host, with the soundbar configured as a Bluetooth A2DP player.
- The soundbar paired once on the host:

```bash
bluetoothctl
power on
agent on
default-agent
scan on
# wait for "[AV] Samsung Soundbar K450 K-Series" (or similar)
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
```

### 1. Create the compose file

Copy [`docker-compose.example.yml`](docker-compose.example.yml) to `docker-compose.yml` and edit the `environment:` block directly (no `.env`, no config file inside Docker):

```yaml
services:
  samsung-soundbar-bridge:
    image: ghcr.io/Retsim/samsung-soundbar-bridge:latest
    container_name: samsung-soundbar-bridge
    init: true
    network_mode: host
    restart: unless-stopped
    security_opt: [no-new-privileges:true]
    read_only: true
    tmpfs: [/tmp]
    volumes:
      - /run/dbus/system_bus_socket:/run/dbus/system_bus_socket
    environment:
      SSB_APP_NODE_ID: "soundbar"
      SSB_APP_NAME: "Soundbar Salon"
      SSB_APP_MODEL: "HW-K450"
      SSB_LOG_LEVEL: "INFO"

      # Existing MQTT broker (same user as the rest of your stack)
      SSB_MQTT_HOST: "127.0.0.1"
      SSB_MQTT_PORT: "1883"
      SSB_MQTT_USERNAME: ""
      SSB_MQTT_PASSWORD: ""
      SSB_DISCOVERY_PREFIX: "homeassistant"

      # Leave empty for auto-detection on the host BlueZ / Sendspin MQTT discovery
      SSB_BT_MAC: ""
      SSB_SENDSPIN_PLAYER_ID: ""

      # Music Assistant (required)
      SSB_MA_URL: "http://127.0.0.1:8095"
      SSB_MA_TOKEN: "REPLACE_WITH_MA_LONG_LIVED_TOKEN"
      SSB_MA_PLAYER_ID: "REPLACE_WITH_MA_PLAYER_ID"
    healthcheck:
      test: ["CMD", "samsung-soundbar-bridge", "--healthcheck"]
```

> If you build locally instead of GHCR, use `build: .` and `image: samsung-soundbar-bridge:local`.

Where to find the two Music Assistant values:

- `SSB_MA_TOKEN`: Music Assistant → profile/security → create a long-lived token.
- `SSB_MA_PLAYER_ID`: Music Assistant player settings for the soundbar (the **player ID**, e.g. `pl…`, not the HA entity ID).

The soundbar MAC (`SSB_BT_MAC`) and Sendspin MQTT player ID (`SSB_SENDSPIN_PLAYER_ID`) can stay empty: they are auto-detected.

### 2. Start

```bash
docker compose up -d --build
docker compose logs -f samsung-soundbar-bridge
```

Expected logs: MQTT connected, `Published 26 Home Assistant discovery payloads`, then after Sendspin discovery:
`Auto-detected Sendspin player '…' for soundbar AA:BB:CC:DD:EE:FF`.

### 3. Use it in Home Assistant

MQTT Discovery creates a **Soundbar Salon** device with:

- `media_player.<ma-player>` (from Music Assistant, not duplicated here): play/pause/volume/browse;
- `select.soundbar_source` — `D.IN`, `Bluetooth`, `AUX`, `HDMI`, `USB`;
- `switch.soundbar_mute`, volume buttons, `button.soundbar_prepare_music`, `button.soundbar_music_play`, `button.soundbar_power_off`, `button.soundbar_return_to_tv`;
- status sensors/binary sensors (state, source, Bluetooth, streaming, RSSI, stop reason, etc.).

A simple dashboard view and scripts/automations are in [`examples/homeassistant/`](examples/homeassistant/).

## Validated on real HW-K450 (2026-12-31)

| Feature | Status |
|---|---|
| SPP connect/probe, source switching (`D.IN` ↔ `Bluetooth`), volume +/−, mute, play/pause buttons | ✅ tested on hardware |
| A2DP audio through Sendspin + Music Assistant (Spotify) | ✅ tested |
| MQTT Discovery + HA dashboard/entities | ✅ tested |
| Manual source priority (D.IN pauses MA and releases A2DP) | ✅ tested |
| Bluetooth Power On / wake behavior | ✅ when enabled on the bar; depends on bar standby state |
| Absolute volume, bass/sound modes | ❌ intentionally not exposed (not validated) |

See [`docs/TESTING.md`](docs/TESTING.md), [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md), and [`docs/SYSTEME_DEPLOYE.md`](docs/SYSTEME_DEPLOYE.md) for the full bench/field feedback and deployment notes.

## Documentation

| Document | Contents |
|---|---|
| [`docs/GUIDE_DEMARRAGE.md`](docs/GUIDE_DEMARRAGE.md) | Débutant, pas à pas en français (HA Container + barre) |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Design, state machine, MQTT/Sendspin integration, extension points |
| [`docs/INSTALL.md`](docs/INSTALL.md) | Host/BlueZ preparation, permissions, Docker, troubleshooting |
| [`docs/HOME_ASSISTANT.md`](docs/HOME_ASSISTANT.md) | Entities, scripts/automations, dashboard, voice/Assist usage |
| [`docs/SYSTEME_DEPLOYE.md`](docs/SYSTEME_DEPLOYE.md) | Exemple de déploiement complet (MA + Sendspin + Spotify + voix locale) |
| [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md) | Verified versions and constraint notes (HA/MA/Sendspin) |
| [`docs/COMMANDS.md`](docs/COMMANDS.md) | SPP command catalogue and hardware validation status |
| [`docs/research/`](docs/research/) | Reverse-engineering notes, protocol analysis, original findings |

## Development

Python ≥ 3.11 (3.13 recommended); no Bluetooth hardware needed for the test suite.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check src tests
samsung-soundbar-bridge --config examples/config.toml --check-config
samsung-soundbar-bridge --config examples/config.toml --dump-discovery | head -40
```

The test suite covers SPP framing/commands, state machine/manual priority, async driver, coordinator, MQTT discovery/commands, and an in-memory HW-K450 simulator.

## Limitations / honest notes

- The soundbar is used **only over Bluetooth** (A2DP + SPP). There is no Wi-Fi/app/cloud integration for the bar itself.
- Opening SPP while A2DP is streaming can disturb the A2DP transport on some HW-K450/BlueZ setups; the bridge avoids unnecessary SPP opens during active playback and reconnects SPP only for explicit controls.
- Bluetooth range/latency depends on your adapter/placement; a USB dongle near the bar or wired host link is recommended over long/remote USB links.
- Some SPP commands from Samsung's Android app (bass, sound modes, absolute volume) are not exposed because they are unvalidated on the bar.
- Voice/Assist/TTS/STT is not part of this container: use your existing Home Assistant Assist pipeline (Speech-to-Phrase/Whisper + Piper, or an LLM agent) against the Music Assistant `media_player`.

## License

MIT — see [`LICENSE`](LICENSE). Samsung and HW-K450 are trademarks of Samsung Electronics. Protocol findings are an independent interoperability analysis; no Samsung code or APK is distributed here.
