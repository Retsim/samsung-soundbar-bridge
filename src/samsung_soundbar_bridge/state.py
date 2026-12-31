"""Explicit state machine and snapshot for the soundbar bridge.

The state machine is deliberately pure: it receives events and produces a new
immutable :class:`Snapshot`.  Side effects (pausing Music Assistant, releasing
A2DP, scheduling reconnects) are owned by the coordinator.  This separation
keeps the manual-override rules easy to test without Bluetooth or MQTT.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from .protocol import DEFAULT_SOURCE_IDS, Source, source_display_label


class SystemState(StrEnum):
    STANDBY = "standby"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    PLAYING = "playing"
    PAUSED = "paused"
    EXTERNAL_SOURCE = "external_source"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    ERROR = "error"


class PlaybackIntent(StrEnum):
    IDLE = "idle"
    MUSIC = "music"


class PowerState(StrEnum):
    UNKNOWN = "unknown"
    ON = "on"
    STANDBY = "standby"


class DisconnectReason(StrEnum):
    NONE = "none"
    STARTUP = "startup"
    MANUAL_SOURCE_CHANGE = "manual_source_change"
    MANUAL_POWER_OFF = "manual_power_off"
    MANUAL_INTERVENTION = "manual_intervention"
    SOURCE_SELECTED = "source_selected"
    RADIO_LOSS = "radio_loss"
    RADIO_LOSS_RETRY = "radio_loss_retry"
    BLUETOOTH_TRANSPORT_LOST = "bluetooth_transport_lost"
    INDETERMINATE_DISCONNECT = "indeterminate_disconnect"
    INDETERMINATE_RETRY = "indeterminate_retry"
    RECONNECT_FAILED = "reconnect_failed"
    AUDIO_LINK_RECONNECTING = "audio_link_reconnecting"
    EXPLICIT_DISCONNECT = "explicit_disconnect"
    SHUTDOWN = "shutdown"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Startup:
    pass


@dataclass(frozen=True, slots=True)
class ConnectRequested:
    reason: str = "explicit"  # "music", "explicit", "startup", "reconnect_attempt"


@dataclass(frozen=True, slots=True)
class SppConnected:
    source_id: int | None = None


@dataclass(frozen=True, slots=True)
class SppDisconnected:
    cause: str = "unknown"  # "radio" | "manual" | "unknown"
    allow_reconnect: bool = False


@dataclass(frozen=True, slots=True)
class TransportOutage:
    """The local Bluetooth adapter/dongle vanished or is powered off.

    This is infrastructure, not a user action on the soundbar: keep the
    intent to play and let the bridge recover automatically when the adapter
    returns.
    """

    pass


@dataclass(frozen=True, slots=True)
class SourceEvent:
    source: int
    external: bool = False  # True when the bar changed source on its own (remote key)


@dataclass(frozen=True, slots=True)
class PowerOffEvent:
    pass


@dataclass(frozen=True, slots=True)
class StreamingEvent:
    active: bool


@dataclass(frozen=True, slots=True)
class ReconnectScheduled:
    attempt: int
    reason: str = DisconnectReason.RADIO_LOSS.value


@dataclass(frozen=True, slots=True)
class ReconnectExhausted:
    error: str = "reconnect attempts exhausted"


@dataclass(frozen=True, slots=True)
class ExplicitDisconnect:
    reason: str = DisconnectReason.EXPLICIT_DISCONNECT.value


@dataclass(frozen=True, slots=True)
class ShutdownEvent:
    pass


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    message: str


@dataclass(frozen=True, slots=True)
class IntentCancelled:
    """An explicit music preparation failed before intent could be fulfilled."""

    reason: str = DisconnectReason.RECONNECT_FAILED.value


Event = (
    Startup
    | ConnectRequested
    | SppConnected
    | SppDisconnected
    | TransportOutage
    | SourceEvent
    | PowerOffEvent
    | StreamingEvent
    | ReconnectScheduled
    | ReconnectExhausted
    | ExplicitDisconnect
    | ShutdownEvent
    | ErrorEvent
    | IntentCancelled
)


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Snapshot:
    state: SystemState = SystemState.DISCONNECTED
    power: PowerState = PowerState.UNKNOWN
    power_estimated: bool = True
    source: int | None = None
    source_confirmed: bool = False
    spp_connected: bool = False
    bluetooth_connected: bool = False
    streaming: bool = False
    playback_intent: PlaybackIntent = PlaybackIntent.IDLE
    stop_reason: str = DisconnectReason.STARTUP.value
    manual_override: bool = True
    reconnect_attempt: int = 0
    volume: int | None = None
    volume_max: int | None = None
    muted: bool | None = None
    bt_power: bool | None = None
    model: str = ""
    product: int | None = None
    rssi: int | None = None
    bridge_standby: bool = False
    bridge_reconnecting: bool = False
    bridge_health: str = ""
    last_error: str | None = None

    def as_dict(self, allowed_sources: tuple[Source, ...] = DEFAULT_SOURCE_IDS) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "power": self.power.value,
            "power_estimated": self.power_estimated,
            "source": self.source,
            "source_label": source_display_label(self.source, allowed_sources),
            "source_confirmed": self.source_confirmed,
            "spp_connected": self.spp_connected,
            "bluetooth_connected": self.bluetooth_connected,
            "streaming": self.streaming,
            "playback_intent": self.playback_intent.value,
            "stop_reason": self.stop_reason,
            "manual_override": self.manual_override,
            "reconnect_attempt": self.reconnect_attempt,
            "volume": self.volume,
            "volume_max": self.volume_max,
            "muted": self.muted,
            "bt_power": self.bt_power,
            "model": self.model or None,
            "product": self.product,
            "rssi": self.rssi,
            "bridge_standby": self.bridge_standby,
            "bridge_reconnecting": self.bridge_reconnecting,
            "bridge_health": self.bridge_health or None,
            "last_error": self.last_error,
        }


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------


class SoundbarStateMachine:
    """Apply events while enforcing the manual-takeover rules.

    Rules implemented here (see project brief § 7):

    * startup never starts a connection and starts in manual-override mode;
    * an external non-Bluetooth source cancels intent, stops retries and
      requires a new explicit music request before Bluetooth is selected again;
    * a power-off notice parks the bridge in standby without retries;
    * an accidental disconnect while music was requested may enter a controlled
      reconnect only when the coordinator explicitly allows it;
    * anything indeterminate falls back to manual takeover (no retry).
    """

    def __init__(self) -> None:
        self._snapshot = Snapshot()

    @property
    def snapshot(self) -> Snapshot:
        return self._snapshot

    def _set(self, **changes: Any) -> Snapshot:
        self._snapshot = replace(self._snapshot, **changes)
        return self._snapshot

    def apply(self, event: Event) -> Snapshot:
        s = self._snapshot
        if isinstance(event, Startup):
            return self._set(
                state=SystemState.DISCONNECTED,
                power=PowerState.UNKNOWN,
                power_estimated=True,
                source=None,
                source_confirmed=False,
                spp_connected=False,
                bluetooth_connected=False,
                streaming=False,
                playback_intent=PlaybackIntent.IDLE,
                stop_reason=DisconnectReason.STARTUP.value,
                manual_override=True,
                reconnect_attempt=0,
                last_error=None,
            )

        if isinstance(event, ConnectRequested):
            if event.reason == "music":
                return self._set(
                    playback_intent=PlaybackIntent.MUSIC,
                    manual_override=False,
                    reconnect_attempt=0,
                    stop_reason=DisconnectReason.NONE.value,
                    last_error=None,
                    state=SystemState.CONNECTED if s.spp_connected else SystemState.CONNECTING,
                )
            if event.reason == "reconnect_attempt":
                return self._set(
                    manual_override=False,
                    state=SystemState.RECONNECTING,
                )
            # Explicit user reconnect (or configured startup connect).
            return self._set(
                manual_override=False,
                reconnect_attempt=0,
                last_error=None,
                state=SystemState.CONNECTED if s.spp_connected else SystemState.CONNECTING,
            )

        if isinstance(event, SppConnected):
            changes: dict[str, Any] = {
                "spp_connected": True,
                "power": PowerState.ON,
                "power_estimated": False,
                "last_error": None,
            }
            if event.source_id is not None:
                changes["source"] = int(event.source_id)
                changes["source_confirmed"] = True
            if s.state in {
                SystemState.CONNECTING,
                SystemState.RECONNECTING,
                SystemState.DISCONNECTED,
                SystemState.STANDBY,
            }:
                if s.playback_intent == PlaybackIntent.MUSIC and s.streaming:
                    changes["state"] = SystemState.PLAYING
                else:
                    changes["state"] = SystemState.CONNECTED
                if s.state == SystemState.RECONNECTING:
                    changes["reconnect_attempt"] = 0
            # If the bar is on an external source, stay there until a source report says otherwise.
            return self._set(**changes)

        if isinstance(event, SourceEvent):
            src = int(event.source)
            if src == int(Source.MOBILE):
                if s.playback_intent == PlaybackIntent.MUSIC:
                    state = SystemState.PLAYING if s.streaming else SystemState.CONNECTED
                    stop_reason = DisconnectReason.NONE.value if not event.external else s.stop_reason
                else:
                    state = SystemState.CONNECTED if s.spp_connected else SystemState.PAUSED
                    stop_reason = s.stop_reason if s.stop_reason not in {DisconnectReason.NONE.value} else s.stop_reason
                return self._set(
                    source=src,
                    source_confirmed=True,
                    state=state,
                    stop_reason=stop_reason,
                    manual_override=s.manual_override or event.external,
                    reconnect_attempt=0 if state == SystemState.PLAYING else s.reconnect_attempt,
                )
            # Any other source means the bar is no longer using our A2DP stream.
            return self._set(
                source=src,
                source_confirmed=True,
                state=SystemState.EXTERNAL_SOURCE,
                streaming=False,
                playback_intent=PlaybackIntent.IDLE,
                stop_reason=(
                    DisconnectReason.MANUAL_SOURCE_CHANGE.value
                    if event.external
                    else DisconnectReason.SOURCE_SELECTED.value
                ),
                manual_override=True,
                reconnect_attempt=0,
                last_error=None,
            )

        if isinstance(event, PowerOffEvent):
            return self._set(
                state=SystemState.STANDBY,
                power=PowerState.STANDBY,
                power_estimated=True,
                source=None,
                source_confirmed=False,
                streaming=False,
                playback_intent=PlaybackIntent.IDLE,
                stop_reason=DisconnectReason.MANUAL_POWER_OFF.value,
                manual_override=True,
                reconnect_attempt=0,
            )

        if isinstance(event, StreamingEvent):
            if event.active:
                if s.playback_intent == PlaybackIntent.MUSIC and (
                    s.source in (None, int(Source.MOBILE)) or not s.source_confirmed
                ):
                    return self._set(
                        streaming=True,
                        bluetooth_connected=True,
                        state=SystemState.PLAYING,
                        stop_reason=DisconnectReason.NONE.value,
                        reconnect_attempt=0,
                        last_error=None,
                    )
                return self._set(streaming=True, bluetooth_connected=True)
            if not event.active:
                changes = {"streaming": False}
                if s.state == SystemState.PLAYING:
                    changes["state"] = (
                        SystemState.PAUSED if s.playback_intent == PlaybackIntent.MUSIC else SystemState.CONNECTED
                    )
                return self._set(**changes)

        if isinstance(event, SppDisconnected):
            changes = {
                "spp_connected": False,
                "bluetooth_connected": False,
                "streaming": False,
                "source_confirmed": False,
            }
            if s.state == SystemState.STANDBY or s.stop_reason == DisconnectReason.MANUAL_POWER_OFF.value:
                return self._set(
                    **changes,
                    state=SystemState.STANDBY,
                    power=PowerState.STANDBY,
                    power_estimated=True,
                    manual_override=True,
                    reconnect_attempt=0,
                )
            if s.state == SystemState.EXTERNAL_SOURCE and s.playback_intent != PlaybackIntent.MUSIC:
                # The bar was already on another source; losing SPP changes nothing.
                return self._set(
                    **changes,
                    state=SystemState.EXTERNAL_SOURCE,
                    playback_intent=PlaybackIntent.IDLE,
                    manual_override=True,
                    reconnect_attempt=0,
                )
            if event.allow_reconnect and s.playback_intent == PlaybackIntent.MUSIC and not s.manual_override:
                reason = (
                    DisconnectReason.RADIO_LOSS_RETRY.value
                    if event.cause == "radio"
                    else DisconnectReason.INDETERMINATE_RETRY.value
                )
                return self._set(
                    **changes,
                    state=SystemState.RECONNECTING,
                    power=PowerState.ON,
                    power_estimated=True,
                    stop_reason=reason,
                )
            # Manual takeover: stop everything and require a new explicit request.
            if event.cause == "manual":
                reason = DisconnectReason.MANUAL_INTERVENTION.value
            elif event.cause == "radio":
                reason = DisconnectReason.RADIO_LOSS.value
            else:
                reason = DisconnectReason.INDETERMINATE_DISCONNECT.value
            return self._set(
                **changes,
                state=(
                    SystemState.EXTERNAL_SOURCE if s.state == SystemState.EXTERNAL_SOURCE else SystemState.DISCONNECTED
                ),
                playback_intent=PlaybackIntent.IDLE,
                stop_reason=reason,
                manual_override=True,
                reconnect_attempt=0,
            )

        if isinstance(event, TransportOutage):
            return self._set(
                state=(
                    SystemState.RECONNECTING
                    if s.playback_intent == PlaybackIntent.MUSIC
                    else SystemState.DISCONNECTED
                ),
                spp_connected=False,
                bluetooth_connected=False,
                streaming=False,
                source_confirmed=False,
                stop_reason=DisconnectReason.BLUETOOTH_TRANSPORT_LOST.value,
                manual_override=False,
                reconnect_attempt=0,
            )

        if isinstance(event, ReconnectScheduled):
            return self._set(
                state=SystemState.RECONNECTING,
                reconnect_attempt=event.attempt,
                manual_override=False,
                stop_reason=event.reason,
            )

        if isinstance(event, ReconnectExhausted):
            return self._set(
                state=SystemState.ERROR,
                playback_intent=PlaybackIntent.IDLE,
                stop_reason=DisconnectReason.RECONNECT_FAILED.value,
                manual_override=True,
                last_error=event.error,
            )

        if isinstance(event, ExplicitDisconnect):
            return self._set(
                state=SystemState.DISCONNECTED,
                playback_intent=PlaybackIntent.IDLE,
                stop_reason=event.reason,
                manual_override=True,
                reconnect_attempt=0,
                streaming=False,
            )

        if isinstance(event, ShutdownEvent):
            return self._set(
                state=SystemState.DISCONNECTED,
                spp_connected=False,
                bluetooth_connected=False,
                streaming=False,
                stop_reason=DisconnectReason.SHUTDOWN.value,
                manual_override=True,
            )

        if isinstance(event, IntentCancelled):
            changes: dict[str, Any] = {
                "playback_intent": PlaybackIntent.IDLE,
                "manual_override": True,
                "stop_reason": event.reason,
                "reconnect_attempt": 0,
                "streaming": False,
            }
            if s.state not in {SystemState.EXTERNAL_SOURCE, SystemState.STANDBY, SystemState.DISCONNECTED}:
                # SPP may still be up; report a safe connected/idle state, not a lie about the link.
                changes["state"] = SystemState.CONNECTED if s.spp_connected else SystemState.DISCONNECTED
            return self._set(**changes)

        if isinstance(event, ErrorEvent):
            return self._set(last_error=event.message)

        raise TypeError(f"Unsupported event: {event!r}")

    # -- field updates that do not change the main state -------------------

    def update_volume(self, current: int, maximum: int) -> Snapshot:
        maximum = max(maximum, 0)
        current = max(0, min(int(current), maximum)) if maximum else max(int(current), 0)
        return self._set(volume=current, volume_max=maximum)

    def update_mute(self, muted: bool) -> Snapshot:
        return self._set(muted=bool(muted))

    def update_bt_power(self, on: bool) -> Snapshot:
        return self._set(bt_power=bool(on))

    def update_system_info(self, *, product: int | None = None, model: str | None = None) -> Snapshot:
        changes: dict[str, Any] = {}
        if product is not None:
            changes["product"] = int(product)
        if model is not None:
            changes["model"] = model
        return self._set(**changes)

    def update_bridge_state(
        self,
        *,
        bluetooth_connected: bool | None = None,
        streaming: bool | None = None,
        standby: bool | None = None,
        reconnecting: bool | None = None,
        rssi: int | None = None,
        health: str | None = None,
    ) -> Snapshot:
        """Merge Sendspin BT Bridge telemetry into the snapshot.

        The bridge owns A2DP/ACL reconnects.  Its reconnecting flag maps to our
        ``reconnecting`` state only while music is wanted; it never triggers a
        Samsung SPP retry.
        """

        s = self._snapshot
        changes: dict[str, Any] = {}
        if bluetooth_connected is not None:
            changes["bluetooth_connected"] = bluetooth_connected
        if streaming is not None:
            changes["streaming"] = streaming
        if standby is not None:
            changes["bridge_standby"] = standby
        if reconnecting is not None:
            changes["bridge_reconnecting"] = reconnecting
        if rssi is not None:
            changes["rssi"] = rssi
        if health is not None:
            changes["bridge_health"] = health

        if (
            standby is True
            and s.playback_intent == PlaybackIntent.IDLE
            and s.state
            in {
                SystemState.CONNECTED,
                SystemState.PAUSED,
                SystemState.PLAYING,
            }
        ):
            # A2DP released cleanly; SPP may still be connected on an external source.
            changes["streaming"] = False

        if s.playback_intent == PlaybackIntent.MUSIC:
            if reconnecting:
                changes["state"] = SystemState.RECONNECTING
                changes["stop_reason"] = DisconnectReason.AUDIO_LINK_RECONNECTING.value
                changes["streaming"] = False
            elif streaming is True and bluetooth_connected is not False and s.source in (None, int(Source.MOBILE)):
                changes["state"] = SystemState.PLAYING
                changes["stop_reason"] = DisconnectReason.NONE.value
                changes["reconnect_attempt"] = 0
            elif streaming is False and s.state == SystemState.PLAYING:
                changes["state"] = SystemState.PAUSED
            elif reconnecting is False and s.bridge_reconnecting and s.state == SystemState.RECONNECTING:
                # The bridge stopped its own reconnect loop; wait for streaming for PLAYING.
                connected_now = s.bluetooth_connected if bluetooth_connected is None else bluetooth_connected
                changes["state"] = SystemState.CONNECTED if connected_now else SystemState.PAUSED
        return self._set(**changes)

    def update_source_estimate(self, source: int) -> Snapshot:
        """Record a desired source when no SPP link is available to confirm it."""

        return self._set(source=int(source), source_confirmed=False)


__all__ = [
    "ConnectRequested",
    "DisconnectReason",
    "ErrorEvent",
    "Event",
    "ExplicitDisconnect",
    "IntentCancelled",
    "PlaybackIntent",
    "PowerOffEvent",
    "PowerState",
    "ReconnectExhausted",
    "ReconnectScheduled",
    "ShutdownEvent",
    "Snapshot",
    "SoundbarStateMachine",
    "SourceEvent",
    "SppConnected",
    "SppDisconnected",
    "Startup",
    "StreamingEvent",
    "SystemState",
    "TransportOutage",
]
