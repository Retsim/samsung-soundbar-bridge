# Changelog

## 0.1.0 — 2026-12-30

Initial alpha release, based on static reverse engineering of Samsung Audio Remote 1.3.7 / 1.5.16.

### Added

- Pure SPP protocol module: frame encoder/parser, validated command builders, response decoders, source mapping.
- Linux RFCOMM transport with channel fallback (`[1, 2]`) and error classification (`radio` / `unknown`).
- Async driver with TX lock, response waiters, timeouts and unexpected-disconnect callback.
- Explicit state machine (`standby`, `connecting`, `connected`, `playing`, `paused`, `external_source`, `reconnecting`, `disconnected`, `error`) with separate power/source/link/intent fields.
- Coordinator implementing:
  - safe startup (no connection);
  - music preparation sequence (SPP → BT Power → Mobile source → Sendspin A2DP readiness);
  - return to TV (pause MA, release A2DP, D.IN);
  - power-off and standby;
  - manual source takeover, cancellation of retries and explicit-request requirement;
  - radio-loss retry with backoff/limit, manual takeover for unknown causes;
  - optional `GET_CURRENT_SOURCE` probe after stream stop (`probe_source_on_stream_stop`, default off).
- Sendspin Bluetooth Bridge MQTT integration (retained state consumption, non-retained lifecycle commands).
- Music Assistant HTTP client for `players/cmd/pause|play|stop` using `SSB_MA_TOKEN`.
- Home Assistant MQTT Discovery: source select, mute switch, buttons, binaries and diagnostic sensors; stable IDs; LWT; retained discovery/state; non-retained commands.
- In-memory HW-K450 simulator and automated test suite (protocol, config, state machine, driver, coordinator, MQTT, MA client, CLI).
- Dockerfile (non-root, `NET_RAW` only, healthcheck), Docker Compose example, GHCR publish workflow, CI workflow.
- Documentation: README, architecture, install, Home Assistant usage, commands/features, validation plan, reverse-engineering research archive.
- Examples: TOML config, Home Assistant scripts, automations and Lovelace dashboard.

### Known limitations

- No physical HW-K450 validation yet (hardware checklist in `docs/TESTING.md`).
- No absolute volume, no power-on command, no exposed bass/sound-mode entities.
- Manual source detection depends on unsolicited `SWITCH_SOURCE` frames, or the opt-in `GET_CURRENT_SOURCE` probe.
- Docker image is built/published by the repository workflow; no prebuilt image is published from this workspace.
