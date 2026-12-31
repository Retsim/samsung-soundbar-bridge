from __future__ import annotations

from samsung_soundbar_bridge.protocol import Source
from samsung_soundbar_bridge.state import (
    ConnectRequested,
    DisconnectReason,
    ExplicitDisconnect,
    PlaybackIntent,
    PowerOffEvent,
    PowerState,
    ReconnectExhausted,
    ReconnectScheduled,
    Snapshot,
    SoundbarStateMachine,
    SourceEvent,
    SppConnected,
    SppDisconnected,
    Startup,
    StreamingEvent,
    SystemState,
)


def machine() -> SoundbarStateMachine:
    sm = SoundbarStateMachine()
    sm.apply(Startup())
    return sm


def music_playing() -> SoundbarStateMachine:
    sm = machine()
    sm.apply(ConnectRequested(reason="music"))
    sm.apply(SppConnected())
    sm.apply(SourceEvent(source=Source.MOBILE))
    sm.apply(StreamingEvent(active=True))
    return sm


def test_startup_is_safe_and_does_not_request_connection():
    sm = machine()
    s = sm.snapshot
    assert s.state == SystemState.DISCONNECTED
    assert s.manual_override is True
    assert s.playback_intent == PlaybackIntent.IDLE
    assert s.power == PowerState.UNKNOWN
    assert s.stop_reason == DisconnectReason.STARTUP.value
    assert s.spp_connected is False


def test_music_preparation_and_playback_transitions():
    sm = machine()
    sm.apply(ConnectRequested(reason="music"))
    assert sm.snapshot.state == SystemState.CONNECTING
    assert sm.snapshot.manual_override is False
    sm.apply(SppConnected())
    assert sm.snapshot.state == SystemState.CONNECTED
    assert sm.snapshot.power == PowerState.ON and sm.snapshot.power_estimated is False
    sm.apply(SourceEvent(source=Source.MOBILE))
    assert sm.snapshot.state == SystemState.CONNECTED
    sm.apply(StreamingEvent(active=True))
    assert sm.snapshot.state == SystemState.PLAYING
    assert sm.snapshot.streaming is True
    sm.apply(StreamingEvent(active=False))
    assert sm.snapshot.state == SystemState.PAUSED
    assert sm.snapshot.playback_intent == PlaybackIntent.MUSIC


def test_external_source_takes_priority_and_clears_intent():
    sm = music_playing()
    sm.apply(SourceEvent(source=Source.DIN, external=True))
    s = sm.snapshot
    assert s.state == SystemState.EXTERNAL_SOURCE
    assert s.streaming is False
    assert s.playback_intent == PlaybackIntent.IDLE
    assert s.manual_override is True
    assert s.stop_reason == DisconnectReason.MANUAL_SOURCE_CHANGE.value
    assert s.source == Source.DIN and s.source_confirmed is True
    # A stray streaming event must not put us back into PLAYING without intent.
    sm.apply(StreamingEvent(active=True))
    assert sm.snapshot.state == SystemState.EXTERNAL_SOURCE
    assert sm.snapshot.streaming is True


def test_new_music_request_explicitly_clears_manual_override():
    sm = music_playing()
    sm.apply(SourceEvent(source=Source.AUX, external=True))
    assert sm.snapshot.manual_override is True
    sm.apply(ConnectRequested(reason="music"))
    assert sm.snapshot.manual_override is False
    assert sm.snapshot.playback_intent == PlaybackIntent.MUSIC
    assert sm.snapshot.state == SystemState.CONNECTED


def test_power_off_parks_in_standby_and_disconnect_never_retries():
    sm = music_playing()
    sm.apply(PowerOffEvent())
    s = sm.snapshot
    assert s.state == SystemState.STANDBY
    assert s.power == PowerState.STANDBY and s.power_estimated is True
    assert s.playback_intent == PlaybackIntent.IDLE
    assert s.manual_override is True
    assert s.stop_reason == DisconnectReason.MANUAL_POWER_OFF.value
    assert s.source is None
    sm.apply(SppDisconnected(cause="unknown", allow_reconnect=True))
    assert sm.snapshot.state == SystemState.STANDBY
    assert sm.snapshot.manual_override is True
    assert sm.snapshot.reconnect_attempt == 0


def test_disconnect_unknown_defaults_to_manual_takeover():
    sm = music_playing()
    sm.apply(SppDisconnected(cause="unknown", allow_reconnect=False))
    s = sm.snapshot
    assert s.state == SystemState.DISCONNECTED
    assert s.playback_intent == PlaybackIntent.IDLE
    assert s.manual_override is True
    assert s.stop_reason == DisconnectReason.INDETERMINATE_DISCONNECT.value
    assert s.streaming is False
    assert s.source_confirmed is False


def test_disconnect_manual_cause():
    sm = music_playing()
    sm.apply(SppDisconnected(cause="manual", allow_reconnect=False))
    assert sm.snapshot.stop_reason == DisconnectReason.MANUAL_INTERVENTION.value
    assert sm.snapshot.manual_override is True


def test_accidental_disconnect_with_permission_enters_reconnect_then_error():
    sm = music_playing()
    sm.apply(SppDisconnected(cause="radio", allow_reconnect=True))
    s = sm.snapshot
    assert s.state == SystemState.RECONNECTING
    assert s.stop_reason == DisconnectReason.RADIO_LOSS_RETRY.value
    assert s.power == PowerState.ON and s.power_estimated is True
    assert s.playback_intent == PlaybackIntent.MUSIC
    sm.apply(ReconnectScheduled(attempt=1, reason=DisconnectReason.RADIO_LOSS_RETRY.value))
    assert sm.snapshot.reconnect_attempt == 1
    assert sm.snapshot.state == SystemState.RECONNECTING
    sm.apply(SppConnected())
    assert sm.snapshot.state == SystemState.CONNECTED
    assert sm.snapshot.reconnect_attempt == 0
    assert sm.snapshot.spp_connected is True

    sm2 = music_playing()
    sm2.apply(SppDisconnected(cause="radio", allow_reconnect=True))
    sm2.apply(ReconnectScheduled(attempt=1))
    sm2.apply(ReconnectScheduled(attempt=2))
    sm2.apply(ReconnectExhausted("boom"))
    s2 = sm2.snapshot
    assert s2.state == SystemState.ERROR
    assert s2.stop_reason == DisconnectReason.RECONNECT_FAILED.value
    assert s2.manual_override is True
    assert s2.playback_intent == PlaybackIntent.IDLE
    assert s2.last_error == "boom"


def test_external_source_while_spp_stays_connected():
    sm = music_playing()
    sm.apply(SourceEvent(source=Source.HDMI, external=True))
    assert sm.snapshot.state == SystemState.EXTERNAL_SOURCE
    assert sm.snapshot.spp_connected is True
    # SPP drop on an external source keeps the external state, no retry.
    sm.apply(SppDisconnected(cause="radio", allow_reconnect=True))
    assert sm.snapshot.state == SystemState.EXTERNAL_SOURCE
    assert sm.snapshot.manual_override is True
    assert sm.snapshot.stop_reason == DisconnectReason.MANUAL_SOURCE_CHANGE.value


def test_bridge_reconnecting_only_while_music_intended():
    sm = music_playing()
    sm.update_bridge_state(bluetooth_connected=False, streaming=False, reconnecting=True)
    assert sm.snapshot.state == SystemState.RECONNECTING
    assert sm.snapshot.stop_reason == DisconnectReason.AUDIO_LINK_RECONNECTING.value
    assert sm.snapshot.playback_intent == PlaybackIntent.MUSIC
    sm.update_bridge_state(bluetooth_connected=True, streaming=False, reconnecting=False)
    assert sm.snapshot.state == SystemState.CONNECTED
    sm.update_bridge_state(bluetooth_connected=True, streaming=True, reconnecting=False)
    assert sm.snapshot.state == SystemState.PLAYING

    # External source / idle intent is not moved by bridge telemetry.
    sm.apply(SourceEvent(source=Source.DIN, external=True))
    sm.update_bridge_state(bluetooth_connected=True, streaming=True, reconnecting=False)
    assert sm.snapshot.state == SystemState.EXTERNAL_SOURCE
    assert sm.snapshot.streaming is True


def test_bridge_reconnecting_does_not_clobber_spp_retry_state():
    sm = music_playing()
    sm.apply(SppDisconnected(cause="radio", allow_reconnect=True))
    assert sm.snapshot.state == SystemState.RECONNECTING
    sm.update_bridge_state(bluetooth_connected=False, streaming=False, reconnecting=False, standby=False)
    assert sm.snapshot.state == SystemState.RECONNECTING


def test_telemetry_updates_and_snapshot_dict():
    sm = machine()
    sm.update_volume(120, 50)
    assert sm.snapshot.volume == 50 and sm.snapshot.volume_max == 50
    sm.update_volume(12, 50)
    sm.update_mute(True)
    sm.update_bt_power(True)
    sm.update_system_info(product=1, model="HW-K450")
    sm.update_bridge_state(rssi=-67, health="healthy", bluetooth_connected=True)
    data = sm.snapshot.as_dict()
    assert data["volume"] == 12 and data["muted"] is True and data["model"] == "HW-K450"
    assert data["rssi"] == -67 and data["source_label"] == "unknown"
    assert data["state"] == "disconnected"
    sm.update_bridge_state(rssi=-70)
    assert sm.snapshot.rssi == -70
    sm.update_source_estimate(Source.DIN)
    assert sm.snapshot.source == Source.DIN and sm.snapshot.source_confirmed is False


def test_explicit_disconnect_and_shutdown():
    sm = music_playing()
    sm.apply(ExplicitDisconnect("explicit_disconnect"))
    s = sm.snapshot
    assert s.state == SystemState.DISCONNECTED
    assert s.manual_override is True and s.playback_intent == PlaybackIntent.IDLE
    assert s.stop_reason == "explicit_disconnect"
    assert isinstance(s, Snapshot)
