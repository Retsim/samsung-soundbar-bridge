from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import FakeMusicAssistant, make_config, wait_until

from samsung_soundbar_bridge.config import ReconnectConfig
from samsung_soundbar_bridge.integrations.sendspin import SendspinState
from samsung_soundbar_bridge.protocol import Source
from samsung_soundbar_bridge.state import DisconnectReason, PlaybackIntent, SystemState


async def _prepare_playing(rt) -> None:
    await rt.coordinator.start()
    assert await rt.coordinator.prepare_music() is True
    assert rt.coordinator.snapshot.source == Source.MOBILE
    rt.sendspin.handle_state_payload(
        json.dumps({"bluetooth_connected": True, "audio_streaming": True, "standby": False})
    )
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    assert rt.coordinator.snapshot.state == SystemState.PLAYING


@pytest.mark.asyncio
async def test_startup_never_connects_by_default(runtime_factory):
    rt = runtime_factory()
    await rt.coordinator.start()
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.DISCONNECTED
    assert snap.manual_override is True
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.stop_reason == DisconnectReason.STARTUP.value
    assert rt.transport.connect_calls == 0
    assert rt.driver.connected is False
    # Refresh must not connect just to read state.
    await rt.coordinator.refresh()
    assert rt.transport.connect_calls == 0


@pytest.mark.asyncio
async def test_prepare_music_connects_selects_a2dp_and_waits_for_bridge(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    assert await rt.coordinator.prepare_music() is True
    snap = rt.coordinator.snapshot
    assert rt.transport.connected and rt.driver.connected
    assert rt.transport.connect_calls == 1
    assert rt.transport.source == Source.MOBILE
    assert snap.source == Source.MOBILE and snap.source_confirmed is True
    assert snap.playback_intent == PlaybackIntent.MUSIC
    assert snap.manual_override is False
    assert snap.model == "HW-K450"
    assert snap.state == SystemState.CONNECTED
    assert rt.transport.bt_power is True
    assert ("reconnect", "PRESS") in rt.bridge_commands
    assert rt.ma.played == 0  # preparation never starts playback
    # No tested absolute volume entity/command was sent.
    assert not any(frame.opcode == 0x7F and frame.data[:1] != b"\x00" for frame in rt.transport.frames())


@pytest.mark.asyncio
async def test_request_music_resumes_music_assistant_when_enabled(runtime_factory, tmp_path: Path):
    ma = FakeMusicAssistant(enabled=True)
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True), ma=ma)
    await rt.coordinator.start()
    assert await rt.coordinator.request_music() is True
    assert ma.played == 1
    assert rt.coordinator.snapshot.source == Source.MOBILE


@pytest.mark.asyncio
async def test_prepare_music_can_wake_via_bridge_if_first_spp_fails(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    rt.transport.fail_connect_until = 1
    await rt.coordinator.start()
    assert await rt.coordinator.prepare_music() is True
    assert rt.transport.connect_calls == 2
    assert ("reconnect", "PRESS") in rt.bridge_commands
    assert rt.coordinator.snapshot.source == Source.MOBILE
    assert rt.coordinator.snapshot.state == SystemState.CONNECTED


@pytest.mark.asyncio
async def test_prepare_music_wakes_a2dp_before_connecting_spp(runtime_factory, tmp_path: Path):
    """Cold start must wake A2DP before SPP: SPP-first can prevent the
    BlueZ/WirePlumber A2DP sink from ever registering on the HW-K450."""
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    bridge_commands_at_first_spp: list[int] = []
    original_connect = rt.transport.connect

    async def recording_connect(*args, **kwargs):
        bridge_commands_at_first_spp.append(len(rt.bridge_commands))
        return await original_connect(*args, **kwargs)

    rt.transport.connect = recording_connect  # type: ignore[method-assign]
    assert await rt.coordinator.prepare_music() is True
    assert bridge_commands_at_first_spp, "SPP connect was never attempted"
    assert bridge_commands_at_first_spp[0] >= 1, "A2DP wake must be published before the first SPP connect"


@pytest.mark.asyncio
async def test_prepare_music_fails_cleanly_when_bar_unreachable(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    rt.transport.fail_connect_until = 10
    await rt.coordinator.start()
    assert await rt.coordinator.prepare_music() is False
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.DISCONNECTED
    assert snap.manual_override is True
    assert snap.last_error is not None
    assert rt.transport.connect_calls == 2  # initial + one wake retry, no loop


@pytest.mark.asyncio
async def test_external_source_pauses_ma_releases_audio_and_cancels_music(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    rt.transport.emit_source_external(Source.DIN)
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.EXTERNAL_SOURCE
            and rt.coordinator.snapshot.source == Source.DIN
            and rt.ma.paused >= 1
            and ("set_standby", "ON") in rt.bridge_commands
        )
    )
    snap = rt.coordinator.snapshot
    assert snap.source_confirmed is True
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.manual_override is True
    assert snap.stop_reason == DisconnectReason.MANUAL_SOURCE_CHANGE.value
    assert snap.streaming is False
    # No auto return to Bluetooth and no retry.
    await asyncio.sleep(0.12)
    assert rt.transport.source == Source.DIN
    assert rt.transport.connect_calls == 1
    assert rt.driver.connected is True
    assert rt.coordinator.snapshot.state == SystemState.EXTERNAL_SOURCE


@pytest.mark.asyncio
async def test_return_to_tv_sequence(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    assert await rt.coordinator.return_to_tv() is True
    snap = rt.coordinator.snapshot
    assert rt.transport.source == Source.DIN
    assert snap.state == SystemState.EXTERNAL_SOURCE
    assert snap.source == Source.DIN and snap.source_confirmed is True
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.manual_override is True
    assert snap.stop_reason == DisconnectReason.SOURCE_SELECTED.value
    assert rt.ma.paused == 1
    assert ("set_standby", "ON") in rt.bridge_commands
    # Bar remains reachable over SPP.
    assert rt.driver.connected is True
    assert snap.spp_connected is True


@pytest.mark.asyncio
async def test_return_to_tv_from_disconnected_connects_and_switches(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await rt.coordinator.start()
    assert await rt.coordinator.return_to_tv() is True
    snap = rt.coordinator.snapshot
    assert rt.transport.connect_calls == 1
    assert snap.state == SystemState.EXTERNAL_SOURCE
    assert rt.transport.source == Source.DIN
    assert snap.source == Source.DIN
    assert snap.stop_reason == DisconnectReason.SOURCE_SELECTED.value
    assert rt.ma.paused == 1


@pytest.mark.asyncio
async def test_new_stream_while_remote_source_switches_bar_to_bluetooth(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    assert await rt.coordinator.return_to_tv() is True
    assert rt.transport.source == Source.DIN
    # Explicit play in MA/HA starts a stream while the bar is on D.IN.
    rt.sendspin.handle_state_payload(
        json.dumps({"bluetooth_connected": True, "audio_streaming": True, "standby": False})
    )
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    assert await wait_until(lambda: rt.transport.source == Source.MOBILE)
    snap = rt.coordinator.snapshot
    assert snap.source == Source.MOBILE
    assert snap.playback_intent == PlaybackIntent.MUSIC


@pytest.mark.asyncio
async def test_power_off_sends_command_enters_standby_and_never_retries(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    assert await rt.coordinator.power_off() is True
    # Simulator sends 08/01/00 and drops SPP ~50 ms later.
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.STANDBY
            and not rt.driver.connected
            and rt.ma.paused >= 2
            and ("set_standby", "ON") in rt.bridge_commands
        )
    )
    await asyncio.sleep(0.12)
    snap = rt.coordinator.snapshot
    assert rt.transport.power_on is False
    assert snap.state == SystemState.STANDBY
    assert snap.power.value == "standby" and snap.power_estimated is True
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.manual_override is True
    assert snap.stop_reason == DisconnectReason.MANUAL_POWER_OFF.value
    assert rt.transport.connect_calls == 1  # no reconnect


@pytest.mark.asyncio
async def test_power_off_notice_without_disconnect(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    rt.transport.emit_power_off_notice()
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.STANDBY
            and rt.ma.paused >= 1
            and ("set_standby", "ON") in rt.bridge_commands
        )
    )
    snap = rt.coordinator.snapshot
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.manual_override is True
    assert snap.stop_reason == DisconnectReason.MANUAL_POWER_OFF.value


@pytest.mark.asyncio
async def test_radio_disconnect_does_controlled_retry_and_recovers(runtime_factory, tmp_path: Path):
    cfg = make_config(tmp_path, reconnect=ReconnectConfig(max_attempts=2, backoff_seconds=(0.01, 0.01)))
    rt = runtime_factory(cfg)
    await _prepare_playing(rt)
    rt.transport.fail_connect_until = 1  # first retry fails, second succeeds
    rt.transport.drop(cause="radio")
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.CONNECTED
            and rt.coordinator.snapshot.spp_connected is True
            and rt.coordinator.snapshot.source == Source.MOBILE
            and rt.transport.connect_calls == 3
        ),
        timeout=2.0,
    )
    snap = rt.coordinator.snapshot
    assert snap.reconnect_attempt == 0
    assert snap.playback_intent == PlaybackIntent.MUSIC
    assert snap.manual_override is False
    assert rt.ma.paused == 0
    assert rt.transport.source == Source.MOBILE
    assert rt.driver.connected is True


@pytest.mark.asyncio
async def test_radio_disconnect_exhausts_retries_and_reports_error(runtime_factory, tmp_path: Path):
    cfg = make_config(tmp_path, reconnect=ReconnectConfig(max_attempts=2, backoff_seconds=(0.01, 0.01)))
    rt = runtime_factory(cfg)
    await _prepare_playing(rt)
    rt.transport.fail_connect_until = 10
    rt.transport.drop(cause="radio")
    assert await wait_until(lambda: rt.coordinator.snapshot.state == SystemState.ERROR, timeout=2.0)
    snap = rt.coordinator.snapshot
    assert snap.stop_reason == DisconnectReason.RECONNECT_FAILED.value
    assert snap.manual_override is True
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.last_error
    assert rt.transport.connect_calls == 3  # initial + 2 attempts
    assert rt.ma.paused >= 1  # give up cleanly
    await asyncio.sleep(0.1)
    assert rt.transport.connect_calls == 3


@pytest.mark.asyncio
async def test_unknown_disconnect_defaults_to_manual_takeover(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    rt.transport.drop(cause="unknown")
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.DISCONNECTED
            and rt.ma.paused >= 1
            and ("set_standby", "ON") in rt.bridge_commands
        )
    )
    snap = rt.coordinator.snapshot
    assert snap.stop_reason == DisconnectReason.INDETERMINATE_DISCONNECT.value
    assert snap.playback_intent == PlaybackIntent.IDLE
    assert snap.manual_override is True
    await asyncio.sleep(0.1)
    assert rt.transport.connect_calls == 1  # no retry
    assert rt.driver.connected is False


@pytest.mark.asyncio
async def test_unknown_disconnect_can_be_configured_to_retry(runtime_factory, tmp_path: Path):
    cfg = make_config(
        tmp_path,
        reconnect=ReconnectConfig(max_attempts=1, backoff_seconds=(0.01,), unknown_disconnect="reconnect"),
    )
    rt = runtime_factory(cfg)
    await _prepare_playing(rt)
    rt.transport.drop(cause="unknown")
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.CONNECTED
            and rt.coordinator.snapshot.spp_connected is True
            and rt.transport.connect_calls == 2
        ),
        timeout=2.0,
    )
    assert rt.coordinator.snapshot.playback_intent == PlaybackIntent.MUSIC


@pytest.mark.asyncio
async def test_manual_disconnect_cause_never_retries(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await _prepare_playing(rt)
    rt.transport.drop(cause="manual")
    assert await wait_until(lambda: rt.coordinator.snapshot.state == SystemState.DISCONNECTED)
    assert rt.coordinator.snapshot.stop_reason == DisconnectReason.MANUAL_INTERVENTION.value
    await asyncio.sleep(0.05)
    assert rt.transport.connect_calls == 1


@pytest.mark.asyncio
async def test_connect_and_disconnect_explicit(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    assert await rt.coordinator.connect_explicit() is True
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.CONNECTED
    assert snap.manual_override is False
    assert snap.spp_connected is True
    assert rt.transport.source == Source.DIN  # explicit reconnect does not change source
    assert ("reconnect", "PRESS") in rt.bridge_commands
    await rt.coordinator.disconnect_explicit()
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.DISCONNECTED
    assert snap.manual_override is True
    assert snap.stop_reason == DisconnectReason.EXPLICIT_DISCONNECT.value
    assert rt.driver.connected is False


@pytest.mark.asyncio
async def test_mute_is_toggle_plus_state_refresh(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    assert await rt.coordinator.prepare_music() is True
    assert rt.coordinator.snapshot.muted is False
    assert await rt.coordinator.set_mute(True) is True
    assert await wait_until(lambda: rt.coordinator.snapshot.muted is True)
    assert rt.transport.muted is True
    # Asking for the same state is a no-op (no second toggle).
    assert await rt.coordinator.set_mute(True) is True
    await asyncio.sleep(0.05)
    assert rt.transport.muted is True
    assert await rt.coordinator.set_mute(False) is True
    assert await wait_until(lambda: rt.coordinator.snapshot.muted is False)
    await rt.coordinator.toggle_mute()
    assert await wait_until(lambda: rt.coordinator.snapshot.muted is True)


@pytest.mark.asyncio
async def test_volume_button_reconnects_spp_on_demand(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    assert rt.driver.connected is False
    await rt.coordinator.volume_up()
    assert rt.driver.connected is True
    assert rt.transport.connect_calls == 1


@pytest.mark.asyncio
async def test_volume_buttons_use_relative_spp_commands(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    assert await rt.coordinator.prepare_music() is True
    await rt.coordinator.volume_up()
    await rt.coordinator.volume_up()
    await rt.coordinator.volume_down()
    assert rt.transport.volume == 21
    assert rt.coordinator.snapshot.volume == 20  # only refresh updates reported state
    await rt.coordinator.refresh()
    assert rt.coordinator.snapshot.volume == 21


@pytest.mark.asyncio
async def test_sendspin_telemetry_updates_and_unavailable(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path))
    await _prepare_playing(rt)
    assert rt.coordinator.snapshot.state == SystemState.PLAYING
    await rt.coordinator.on_sendspin_unavailable(error="bridge offline")
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.PAUSED
    assert snap.bridge_health == "" and snap.streaming is False
    assert rt.sendspin.state.available is False
    await rt.coordinator.on_sendspin_state(
        SendspinState.from_payload({"bluetooth_connected": True, "audio_streaming": True, "rssi_dbm": -61})
    )
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.PLAYING
    assert snap.rssi == -61


@pytest.mark.asyncio
async def test_a2dp_loss_while_streaming_does_manual_takeover_and_releases(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    # User switches the bar to D.IN: its A2DP link drops while MA is streaming.
    rt.sendspin.handle_state_payload(json.dumps({"bluetooth_connected": False, "audio_streaming": False}))
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.manual_override is True
            and rt.coordinator.snapshot.playback_intent == PlaybackIntent.IDLE
            and rt.ma.paused >= 1
            and ("set_standby", "ON") in rt.bridge_commands
        )
    )
    snap = rt.coordinator.snapshot
    assert snap.state == SystemState.DISCONNECTED
    assert snap.stop_reason == DisconnectReason.MANUAL_INTERVENTION.value
    assert snap.streaming is False


@pytest.mark.asyncio
async def test_a2dp_loss_while_idle_releases_without_pausing(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await rt.coordinator.start()
    await rt.coordinator.on_sendspin_state(
        SendspinState.from_payload({"bluetooth_connected": True, "audio_streaming": False})
    )
    # User powers the bar off while it is connected but idle.
    await rt.coordinator.on_sendspin_state(
        SendspinState.from_payload({"bluetooth_connected": False, "audio_streaming": False})
    )
    assert await wait_until(lambda: ("set_standby", "ON") in rt.bridge_commands)
    snap = rt.coordinator.snapshot
    assert snap.manual_override is True
    assert snap.bluetooth_connected is False
    assert rt.ma.paused == 0


@pytest.mark.asyncio
async def test_adapter_outage_is_not_manual_takeover_and_recovers(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    rt.adapter.available_now = False
    # VirtualHere/dongle vanished: A2DP drops while the bar itself is still on.
    rt.sendspin.handle_state_payload(json.dumps({"bluetooth_connected": False, "audio_streaming": False}))
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    snap = rt.coordinator.snapshot
    assert snap.stop_reason == DisconnectReason.BLUETOOTH_TRANSPORT_LOST.value
    assert snap.manual_override is False
    assert snap.playback_intent == PlaybackIntent.MUSIC
    assert snap.state == SystemState.RECONNECTING
    await asyncio.sleep(0.05)
    assert ("set_standby", "ON") not in rt.bridge_commands
    assert rt.ma.paused == 0
    # Sendspin auto_disconnect parks the player on its null sink during the outage.
    rt.sendspin.handle_state_payload(
        json.dumps({"bluetooth_connected": False, "audio_streaming": False, "standby": True})
    )
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    # Dongle comes back: bridge wakes Sendspin and resumes the interrupted music.
    rt.adapter.available_now = True
    assert await wait_until(
        lambda: (
            ("set_standby", "OFF") in rt.bridge_commands
            and rt.ma.played >= 1
            and rt.coordinator.snapshot.stop_reason == DisconnectReason.BLUETOOTH_TRANSPORT_LOST.value
        )
    )


@pytest.mark.asyncio
async def test_driver_disconnect_during_adapter_outage_does_not_pause_or_release(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    rt.adapter.available_now = False
    await rt.coordinator.on_driver_disconnect("unknown", "EOF")
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.stop_reason == DisconnectReason.BLUETOOTH_TRANSPORT_LOST.value
            and rt.coordinator.snapshot.manual_override is False
        )
    )
    await asyncio.sleep(0.05)
    assert rt.ma.paused == 0
    assert ("set_standby", "ON") not in rt.bridge_commands


@pytest.mark.asyncio
async def test_new_music_stream_after_manual_takeover_clears_override(runtime_factory, tmp_path: Path):
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await _prepare_playing(rt)
    rt.sendspin.handle_state_payload(json.dumps({"bluetooth_connected": False, "audio_streaming": False}))
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.manual_override is True
            and rt.coordinator.snapshot.playback_intent == PlaybackIntent.IDLE
        )
    )
    # User explicitly starts playback again from Spotify/MA/HA.
    rt.sendspin.handle_state_payload(
        json.dumps({"bluetooth_connected": True, "audio_streaming": True, "standby": False})
    )
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    snap = rt.coordinator.snapshot
    assert snap.manual_override is False
    assert snap.playback_intent == PlaybackIntent.MUSIC
    assert snap.state == SystemState.PLAYING
    assert snap.stop_reason == DisconnectReason.NONE.value


@pytest.mark.asyncio
async def test_stream_start_while_standby_publishes_wake(runtime_factory, tmp_path: Path):
    """Direct MA play while Sendspin is parked on standby (no BT link) must
    make the bridge publish the wake itself, not rely on Sendspin play
    detection which can miss the transition."""
    rt = runtime_factory(make_config(tmp_path, ma_enabled=True))
    await rt.coordinator.start()
    rt.sendspin.handle_state_payload(
        json.dumps({"bluetooth_connected": False, "audio_streaming": False, "standby": True})
    )
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    rt.sendspin.handle_state_payload(
        json.dumps({"bluetooth_connected": False, "audio_streaming": True, "standby": True})
    )
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    assert await wait_until(lambda: ("set_standby", "OFF") in rt.bridge_commands)


@pytest.mark.asyncio
async def test_optional_source_probe_after_stream_stop_detects_external_source(runtime_factory, tmp_path: Path):
    from dataclasses import replace

    cfg = make_config(tmp_path, ma_enabled=True)
    cfg = replace(cfg, soundbar=replace(cfg.soundbar, probe_source_on_stream_stop=True))
    rt = runtime_factory(cfg)
    await _prepare_playing(rt)
    # The bar switches to D.IN silently (no SPP source notification) and its
    # A2DP stream stops; the optional GET_CURRENT_SOURCE probe identifies it.
    rt.transport.source = Source.DIN
    rt.sendspin.handle_state_payload(json.dumps({"bluetooth_connected": True, "audio_streaming": False}))
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    assert await wait_until(
        lambda: (
            rt.coordinator.snapshot.state == SystemState.EXTERNAL_SOURCE
            and rt.coordinator.snapshot.source == Source.DIN
            and rt.ma.paused >= 1
            and ("set_standby", "ON") in rt.bridge_commands
        )
    )
    snap = rt.coordinator.snapshot
    assert snap.manual_override is True and snap.playback_intent == PlaybackIntent.IDLE
    assert snap.stop_reason == DisconnectReason.MANUAL_SOURCE_CHANGE.value


@pytest.mark.asyncio
async def test_optional_source_probe_keeps_music_if_source_still_mobile(runtime_factory, tmp_path: Path):
    from dataclasses import replace

    cfg = make_config(tmp_path, ma_enabled=True)
    cfg = replace(cfg, soundbar=replace(cfg.soundbar, probe_source_on_stream_stop=True))
    rt = runtime_factory(cfg)
    await _prepare_playing(rt)
    rt.sendspin.handle_state_payload(json.dumps({"bluetooth_connected": True, "audio_streaming": False}))
    await rt.coordinator.on_sendspin_state(rt.sendspin.state)
    await asyncio.sleep(0.08)
    snap = rt.coordinator.snapshot
    assert snap.source == Source.MOBILE
    assert snap.state == SystemState.PAUSED
    assert snap.playback_intent == PlaybackIntent.MUSIC
    assert rt.ma.paused == 0
    assert ("set_standby", "ON") not in rt.bridge_commands
