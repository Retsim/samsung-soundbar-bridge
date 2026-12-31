# Samsung Soundbar Bridge

**Important: this is not a standalone music system.** It is a small, specific extension for an existing Home Assistant + Music Assistant + Sendspin Bluetooth Bridge setup. Our Docker image only adds Samsung SPP control and the user-priority logic; it handles no audio, no streaming, no playlist, no Bluetooth pairing and no playback by itself. The soundbar still plays through Sendspin and Music Assistant.

That said, it gives an old Bluetooth-only Samsung soundbar a second life as a real Home Assistant / Music Assistant / Spotify player — no proprietary app, no cloud account for the bar, no phone in the middle, just Bluetooth the way the speaker was designed.

It has been built and tested with a **Samsung HW-K450 (2016)**. The soundbar stays untouched: it still works as a normal TV/AUX/Bluetooth speaker with its remote.

## What has to be running already

Before adding this container, you already need these images/services on the host (they are not bundled here):

| Existing service | Docker image (example) | Why this project depends on it |
|---|---|---|
| Home Assistant + MQTT integration | `ghcr.io/home-assistant/home-assistant:stable` | Dashboard, MQTT Discovery entities, Assist/voice, automations |
| MQTT broker | `eclipse-mosquitto` | Carries discovery, state and commands between HA, Music Assistant, Sendspin and this bridge |
| Music Assistant | `ghcr.io/music-assistant/server:latest` | Music library/streaming (Spotify provider optional) and the `media_player` used for playback |
| Sendspin Bluetooth Bridge | `ghcr.io/trudenboy/sendspin-bt-bridge:latest` | BlueZ pairing, A2DP audio link, Sendspin daemon, Music Assistant playback, standby/wake |
| **Samsung Soundbar Bridge (this repo)** | `ghcr.io/retsim/samsung-soundbar-bridge:latest` | Adds the missing Samsung SPP/RFCOMM control channel and coordinates it with Sendspin via MQTT |

If you do not already run Home Assistant, Music Assistant and Sendspin Bluetooth Bridge, this project is not the right starting point — set those up first, then add this small companion.

## The old Samsung app did the hard part

Samsung's old **Audio Remote** Android app (`com.samsung.samsungband`) controlled these soundbars over Bluetooth **SPP/RFCOMM** — a plain Bluetooth serial channel. That is how it changed sources, volume, mute, power and so on without Wi-Fi or an account.

We reverse-engineered the useful parts of that old app's Bluetooth protocol and put them in a small companion service. You do **not** need to install or run the Samsung app: we simply speak the same Bluetooth dialect it used to talk to the bar. The bar itself only needs to be paired over Bluetooth.

Meanwhile, Sendspin Bluetooth Bridge handles the normal audio side (A2DP) and Music Assistant handles playback. Our service coordinates the two over MQTT. If someone switches the bar to TV or AUX with the remote, the music pauses and the bar stays where the human put it. An explicit Play brings Bluetooth back.

## How it fits together

```text
Spotify / Music Assistant / Home Assistant
                     |
                     v
             Music Assistant
                     | Sendspin
                     v
        Sendspin Bluetooth Bridge
                     | A2DP (sound)
                     v
            Old Samsung soundbar
                     ^
                     | SPP (control, old Samsung app protocol)
                     |
        Samsung Soundbar Bridge <--- MQTT ---> Sendspin
                     ^
                     | MQTT Discovery
             Home Assistant
```

The audio path and the control path are deliberately separate:

```text
AUDIO    Music Assistant -> Sendspin -> A2DP -> soundbar
CONTROL  Home Assistant -> bridge -> SPP -> soundbar

Someone changes source on the bar
  -> pause music, release A2DP, stay on that source

Explicit Play again
  -> switch back to Bluetooth and resume
```

## Which soundbars?

The old Samsung Audio Remote app lists these families:

- **HW-J, HW-K, HW-M, HW-N, HW-R** — 2, 3, 4, 5 and 6 series (2015–2019 models, e.g. HW-K450, HW-K550, HW-K650, HW-J450, HW-J550, HW-M450, HW-N450, HW-R450…)
- **HW-J6000(R)**
- **HW-Q6\*R** series

Only the **HW-K450** is tested end to end here. The other families above share the same old app and protocol family, so basic controls are likely to work, but each model exposes its own source list and features. Start with basic controls and check what your model actually answers before relying on it. Samsung GIGA systems used the same app but are not the target of this project.

## What it does

It gives you a source selector (D.IN/TV, Bluetooth, AUX, HDMI, USB), volume up/down, mute, prepare-Bluetooth, start-music, return-to-TV and power-off buttons in Home Assistant, plus status entities for source, Bluetooth, streaming, RSSI and stop reason. Playback controls stay on the Music Assistant `media_player`, so you do not get duplicate players.

The priority rules are the point of the project. A source change on the bar itself pauses Music Assistant and releases A2DP without grabbing the bar back. Power-off puts it in standby and stays there: no automation turns the bar back on. When your USB dongle / Bluetooth adapter disappears (for example a VirtualHere hiccup), that is treated as a local transport outage instead of a user power-off, so the bridge wakes Sendspin and resumes playback automatically when the adapter comes back. Nothing connects or wakes the bar when the container starts. And there are no invented entities for things that were never validated on the bar (absolute volume, bass, sound modes).

## Quick start

You need a Linux host with BlueZ and a Bluetooth adapter, Home Assistant (Container is the tested setup) with MQTT, a Mosquitto broker, Music Assistant with the Sendspin player provider and a music source, and Sendspin Bluetooth Bridge running on the same host with the soundbar configured as a Bluetooth A2DP player.

Pair the soundbar once with the host:

```bash
bluetoothctl
power on
agent on
default-agent
scan on
# pick "[AV] Samsung Soundbar K450 K-Series" or similar
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
```

The prebuilt multi-arch image (`linux/amd64`, `linux/arm64`) is on GHCR, so no local build is needed: `docker pull ghcr.io/retsim/samsung-soundbar-bridge:latest`.

Copy `docker-compose.example.yml` to `docker-compose.yml`, then edit the `environment:` block directly. There is no `.env` and no config file inside Docker: every setting lives right there. Set the MQTT broker values, then the two required Music Assistant values: `SSB_MA_TOKEN` (create a long-lived token in Music Assistant) and `SSB_MA_PLAYER_ID` (the player ID from Music Assistant's player settings, usually `pl…`). Leave `SSB_BT_MAC` and `SSB_SENDSPIN_PLAYER_ID` empty and they are found automatically from host BlueZ and Sendspin's Home Assistant MQTT discovery. `SSB_BT_ADAPTER` defaults to `hci0` and is only used for the read-only dongle-outage check.

```yaml
services:
  samsung-soundbar-bridge:
    image: ghcr.io/retsim/samsung-soundbar-bridge:latest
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
      SSB_APP_NAME: "Living room soundbar"
      SSB_APP_MODEL: "HW-K450"
      SSB_LOG_LEVEL: "INFO"
      SSB_MQTT_HOST: "127.0.0.1"
      SSB_MQTT_PORT: "1883"
      SSB_MQTT_USERNAME: ""
      SSB_MQTT_PASSWORD: ""
      SSB_DISCOVERY_PREFIX: "homeassistant"
      SSB_BT_MAC: ""
      SSB_BT_ADAPTER: "hci0"
      SSB_SENDSPIN_PLAYER_ID: ""
      SSB_MA_URL: "http://127.0.0.1:8095"
      SSB_MA_TOKEN: "REPLACE_WITH_MA_LONG_LIVED_TOKEN"
      SSB_MA_PLAYER_ID: "REPLACE_WITH_MA_PLAYER_ID"
    healthcheck:
      test: ["CMD", "samsung-soundbar-bridge", "--healthcheck"]
```

If you prefer building locally, use `build: .` and `image: samsung-soundbar-bridge:local`.

Start it and watch the logs:

```bash
docker compose up -d
docker compose logs -f samsung-soundbar-bridge
```

You should see the MQTT connection, 26 Home Assistant discovery payloads, and a line saying it auto-detected the Sendspin player for the soundbar. Home Assistant then shows a **Soundbar** device with the source selector, buttons, sensors and controls. A ready-made dashboard card, scripts and automations are in `examples/homeassistant/`.

## Under the hood

The service is a small Python companion: an SPP frame parser/driver, an explicit state machine for the manual-priority rules, a coordinator that talks to Sendspin and Music Assistant, and an MQTT interface that publishes Home Assistant discovery. It never starts `bluetoothd`, never resets or configures the adapter, and only needs host BlueZ's D-Bus socket plus the `NET_RAW` capability for opening the RFCOMM socket. It reads `/sys/class/bluetooth` read-only to tell a dongle outage from a user power-off. State and commands to Sendspin use its existing public MQTT topics; no image or code of Sendspin or Music Assistant is modified.

A deeper description lives in `docs/ARCHITECTURE.md`, with install details in `docs/INSTALL.md`, the Home Assistant side in `docs/HOME_ASSISTANT.md`, and the command catalogue plus bench status in `docs/COMMANDS.md` and `docs/TESTING.md`. Reverse-engineering notes are kept in `docs/research/`.

## Development

Python 3.11+ is enough; the test suite does not need Bluetooth hardware.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check src tests
samsung-soundbar-bridge --config examples/config.toml --check-config
samsung-soundbar-bridge --config examples/config.toml --dump-discovery | head -40
```

## Honest notes

The bar is used purely over Bluetooth: A2DP for sound, SPP for control. There is no Wi-Fi or Samsung cloud path for the bar. Opening SPP while A2DP is streaming can disturb the audio link on some HW-K450/BlueZ combinations, so the bridge avoids opening SPP during active playback when it does not know the source, and only reconnects SPP on an explicit button press. Bluetooth range and latency depend on your host adapter and placement; a USB dongle near the bar or a local host is much nicer than a long remote USB link. Commands that were only used by Samsung's other remotes (bass, sound modes, absolute volume) are left out until they are actually validated.

## License

MIT. Samsung and HW-K450 are trademarks of Samsung Electronics. The protocol notes are an independent interoperability study; no Samsung app or APK code is included in this repository.
