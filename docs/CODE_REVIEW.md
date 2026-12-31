# Code review — 2026-12-31

Full pass over `src/`, `tests/`, Compose/Docker and docs, with upstream compatibility re-checked (see `COMPATIBILITY.md`).

## Fixed during review

1. **Home Assistant 2026.12 MQTT Discovery**: replaced the legacy `object_id` payload key with `default_entity_id` (full `<domain>.<entity_id>`). HA 2026 documentation confirms `object_id` is no longer the supported way to control entity IDs.
2. **MQTT reconnect subscription bug** (`mqtt.py`): `_sendspin_state_subscribed` survived a broker disconnect, so after reconnect `_ensure_sendspin_subscription()` could skip re-subscribing to `sendspin/<player>/state`. Reset on disconnect.
3. **MA player ID documentation**: `SSB_MA_PLAYER_ID` is the MA player ID shown at the top of the player settings (opaque UUID/string), not assumed to be the HA `media_player` entity ID.
4. **Music Assistant mandatory**: validation now refuses to start when `SSB_MA_TOKEN` or `SSB_MA_PLAYER_ID` is empty; default enabled state matches Compose.
5. **Docker D-Bus access**: entrypoint adds the mounted socket's GID to `appuser` automatically, so no `group_add`/`.env` is needed.
6. **MA token from TOML**: token fallback now reads `[music_assistant] token` before defaulting to empty (previous code only read env).
7. **Prep failure safety**: failed music preparation clears `playback_intent`, sets `manual_override`, and cannot leave the service in `connecting`/music-intent with a later auto-retry.
8. **Subscribe before connect edge**: driver closes RFCOMM in read-loop `finally`, so retries always open a fresh socket.

## Simplified

- Removed unused `DriverTimeout`, `transport.poll_interval`, `transport.open_transport`, `MAX_FRAME_DATA`, dead length check, `coordinator._last_local_source`, `coordinator._classify_exception`, `state.update_audio()` generic setter, and the unused `MqttService.on_sendspin_unavailable` parameter.
- Renamed `MqttService._publish_bridge_commands()` to public `publish_bridge_commands()`.
- `state.update_source_estimate(source)` replaces the generic field-update helper for the one no-SPP source case.
- MQTT client ID defaults to `samsung-soundbar-bridge-<node_id>` (avoids collisions with multiple instances).
- Added pure BlueZ object selection (`discovery.select_soundbar_from_objects`) and Sendspin discovery parsing (`SendspinLink.parse_discovery`), both unit-tested without hardware.

## Remaining intentional complexity

- Explicit state machine and separate snapshot fields are kept: they are required to distinguish manual source change, power-off, radio loss, indeterminate disconnect, A2DP state and SPP state.
- `SimulatedSoundbarTransport` remains test-only; it is not used at runtime.
- Research-only command builders (woofer/sound modes/night) remain in `protocol.py` for traceability but are not wired to HA or exposed.

## Verification run

- `ruff check src tests`: pass
- `pytest -q`: **85 passed**
- `samsung-soundbar-bridge --config examples/config.toml --check-config`: pass
- `docker compose -f docker-compose.example.yml config`: pass
- `docker build`: pass; entrypoint verified (`uid=1000`, `CapEff=0000000000002000`), env-only `--check-config`/`--dump-discovery` verified in container
- No live HW-K450, Bluetooth, MQTT, HA or MA runtime available here.
