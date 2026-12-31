# Compatibility notes (verified 2026-12-31)

This project was re-checked against the current upstream releases and documentation on **31 December 2026**, not from memory.

| Upstream | Version verified | What was checked | Result |
|---|---|---|---|
| Home Assistant Core | **2026.12.4** (released 2026-12-28) | MQTT Discovery fields, entity ID generation, templates, script/automation action syntax | **One fix applied**: discovery now uses `default_entity_id` (full `<domain>.<id>`) instead of the legacy `object_id` config key |
| Music Assistant server | **2.11.3** (released 2026-12-27) | `POST /api` JSON command envelope, Bearer auth, `players/cmd/pause`, `players/cmd/play`, `players/cmd/stop`; official HA integration; player ID location | **Compatible**; no code change needed. Player ID docs corrected: it is the ID at the top of the individual player settings, not the HA entity ID |
| Sendspin Bluetooth Bridge | **v3.5.1** (released 2026-12-18, tag commit `ce482d5`) | MQTT state keys, command names and payloads, HA discovery topic/device connections, player ID format, state/command topics | **Compatible**; no code change needed. Auto-detection uses `state_topic` from retained discovery and matches the soundbar MAC |
| Python dependencies | `aiomqtt 2.5.1`, `aiohttp 3.14.5`, `dbus-fast 2.46.4`, `pytest 9.2.0`, `ruff 0.17.8` | API signatures (`aiomqtt.Client(identifier=..., will=...)`, `client.messages`, `aiohttp` session, `dbus-fast` system bus) | **Compatible** |
| Docker base | `python:3.13-slim-bookworm` | Build + entrypoint + `setpriv` ambient `CAP_NET_RAW` | **Build and entrypoint verified locally**; Bluetooth/D-Bus hardware paths still need the real host |

## Home Assistant 2026.12 specifics

- **Entity IDs**: HA now documents `default_entity_id` as the way to control an entity ID. The legacy `object_id` payload field is no longer the supported mechanism. `build_discovery_payloads()` now emits e.g. `"default_entity_id": "select.soundbar_source"`.
- **MQTT Discovery topic** remains `<discovery_prefix>/<component>/[<node_id>/]<object_id>/config`; we use `homeassistant/<component>/samsung_soundbar_<node_id>/<object_id>/config`, which is valid.
- Discovery payloads include the required `origin` object, `device` (with `identifiers` and Bluetooth `connections`), `availability_topic`, `unique_id`; discovery, state and availability are retained; commands are non-retained.
- Templates use standard `value_template` / `json_attributes_topic`; `binary_sensor` classes `connectivity` and `running`, `sensor` class `signal_strength` with `dBm`, and MQTT `button` `payload_press` are supported.
- Example scripts/dashboard use the current `action:` / `perform-action` syntax (`button.press`, `media_player.play_media`, `media_player.media_pause`).
- The official **Music Assistant integration** is part of HA Core (no HACS required) and creates the `media_player` entities; our project deliberately does not create a second `media_player`.

## Music Assistant 2.11.3 specifics

- HTTP API: `POST http://<ma>:8095/api` with `Authorization: Bearer <long-lived token>`, JSON body `{"message_id": "...", "command": "players/cmd/pause", "args": {"player_id": "<MA player id>"}}`. `pause`, `play`, `stop` are registered API commands in `music_assistant/controllers/players/playback.py`.
- Token creation: **Settings → Profile → Security → long-lived access tokens**. There is no environment variable in Home Assistant Container that automatically injects this token into a third-party container.
- Player ID: shown at the top of the individual player settings (often a UUID/opaque string). It is required for our `SSB_MA_PLAYER_ID`; it is **not** guaranteed to equal the HA `media_player` entity ID.
- Docker installation: `ghcr.io/music-assistant/server`, `/data` volume, `network_mode: host` (MA relies on mDNS/uPnP and port 8097 for players).

## Sendspin Bluetooth Bridge v3.5.1 specifics

Verified against `v3.5.1` tag `ce482d5` (our working clone `0b7070b` differs from that tag only in HA add-on docs/changelogs and a variant generation script, not in the bridge/protocol code):

- State topic: `sendspin/<player_id>/state`, retained JSON. Fields used: `enabled`, `bluetooth_connected`, `audio_streaming`, `standby`, `reconnecting`, `rssi_dbm`, `health_state`, `last_error`.
- Command topics: `sendspin/<player_id>/cmd/<command>`; commands used: `set_standby` (`ON`/`OFF`), `reconnect` (`PRESS`), `claim_audio` (`PRESS`), `set_enabled` (`ON`).
- Player ID: UUID5 derived from the Bluetooth MAC. Our companion does not require the user to know it: it watches Sendspin's retained HA discovery (`homeassistant/+/sendspin_+/+/config`), matches `device.connections` Bluetooth MAC, and extracts `state_topic`/`command_topic`.
- Audio path remains fully owned by Sendspin BT Bridge (`A2DP`); our project never opens an A2DP profile.
- Sendspin BT Bridge runs in its own container with host networking, D-Bus, PulseAudio/PipeWire sockets, USB access and `NET_ADMIN`/`NET_RAW` as documented by upstream; our Compose does not start or contain it.

## Not verified in this development environment

- Hardware validation on a real HW-K450 (2026-12-31): SPP source switching (D.IN ↔ Bluetooth), volume, mute, playback controls, MQTT Discovery and Music Assistant/Spotify playback were verified. Absolute volume, bass and sound modes remain unexposed/unvalidated.
- Prebuilt multi-arch images (`linux/amd64`, `linux/arm64`) are published to GHCR (`ghcr.io/retsim/samsung-soundbar-bridge:latest`) by GitHub Actions on `main` pushes and `v*` tags.
