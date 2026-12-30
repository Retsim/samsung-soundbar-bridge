"""Sendspin Bluetooth Bridge MQTT adapter.

Sendspin BT Bridge publishes retained per-player JSON state under
``sendspin/<player_id>/state`` and accepts non-retained commands under
``sendspin/<player_id>/cmd/<command>``.  We only use the generic Bluetooth
lifecycle commands (standby/wake, reconnect, optional claim); playback and
volume of the A2DP path remain owned by Music Assistant and the bridge.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from ..config import SendspinConfig

logger = logging.getLogger(__name__)


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"on", "true", "1", "yes", "playing", "connected", "ok", "healthy"}:
            return True
        if text in {"off", "false", "0", "no", "idle", "disconnected", "unavailable"}:
            return False
    return default


@dataclass(frozen=True, slots=True)
class SendspinState:
    available: bool = False
    enabled: bool = True
    bluetooth_connected: bool = False
    audio_streaming: bool = False
    standby: bool = False
    reconnecting: bool = False
    rssi_dbm: int | None = None
    health: str = ""
    last_error: str | None = None
    raw: dict[str, Any] | None = None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> SendspinState:
        rssi_raw = payload.get("rssi_dbm")
        rssi: int | None
        try:
            rssi = int(rssi_raw) if rssi_raw is not None and rssi_raw != "" else None
        except (TypeError, ValueError):
            rssi = None
        health_raw = payload.get("health_state") or payload.get("health") or ""
        error_raw = payload.get("last_error")
        return cls(
            available=True,
            enabled=_as_bool(payload.get("enabled"), True),
            bluetooth_connected=_as_bool(payload.get("bluetooth_connected"), False),
            audio_streaming=_as_bool(payload.get("audio_streaming"), False),
            standby=_as_bool(payload.get("standby") or payload.get("bt_standby"), False),
            reconnecting=_as_bool(payload.get("reconnecting"), False),
            rssi_dbm=rssi,
            health=str(health_raw),
            last_error=str(error_raw) if error_raw else None,
            raw=dict(payload),
        )

    @property
    def ready_for_audio(self) -> bool:
        """Output is considered ready once the ACL is connected and not parked."""

        return (
            self.available and self.enabled and self.bluetooth_connected and not self.standby and not self.reconnecting
        )


class SendspinLink:
    """Pure MQTT topic/state adapter, easy to test without a broker.

    The player ID can be configured explicitly or auto-detected from the
    Sendspin bridge's retained Home Assistant discovery payload (the payload
    carries ``state_topic = sendspin/<player_id>/state`` and the device's
    Bluetooth MAC in ``device.connections``).
    """

    def __init__(self, config: SendspinConfig) -> None:
        self.config = config
        self.state = SendspinState(available=False)
        self._changed = asyncio.Event()
        self._bound_event = asyncio.Event()
        self._player_id = config.player_id
        self._state_topic = ""
        self._command_prefix = ""
        if config.player_id or config.state_topic:
            self._state_topic = config.resolved_state_topic()
            self._command_prefix = config.resolved_command_prefix()
        if self._state_topic and self._command_prefix:
            self._bound_event.set()

    @property
    def enabled(self) -> bool:
        return self.config.enabled and bool(self._state_topic and self._command_prefix)

    @property
    def bound(self) -> bool:
        return bool(self._state_topic and self._command_prefix)

    @property
    def player_id(self) -> str:
        return self._player_id

    @property
    def state_topic(self) -> str:
        return self._state_topic

    @property
    def command_prefix(self) -> str:
        return self._command_prefix

    def command_topic(self, command: str) -> str:
        return f"{self.command_prefix}/{command}"

    def bind(self, player_id: str, state_topic: str = "", command_prefix: str = "") -> bool:
        """Bind to a Sendspin player.

        Returns ``True`` when the binding changed (so MQTT can (re)subscribe).
        """

        player_id = player_id.strip().strip("/")
        if not player_id:
            return False
        state = (state_topic or f"sendspin/{player_id}/state").strip()
        prefix = (command_prefix or f"sendspin/{player_id}/cmd").strip().rstrip("/")
        if not state.startswith("sendspin/") or not prefix:
            return False
        changed = state != self._state_topic or prefix != self._command_prefix or player_id != self._player_id
        self._player_id = player_id
        self._state_topic = state
        self._command_prefix = prefix
        self._bound_event.set()
        if changed:
            # A previous player's state no longer applies.
            self.state = SendspinState(available=False)
            self._changed.set()
            logger.info("Sendspin link bound to player %s (%s)", player_id, state)
        return changed

    @staticmethod
    def parse_discovery(payload: dict[str, Any]) -> tuple[str, str, str] | None:
        """Extract (player_id, state_topic, command_prefix) from a Sendspin HA discovery payload."""

        state_topic = payload.get("state_topic")
        if not isinstance(state_topic, str):
            return None
        prefix = "sendspin/"
        suffix = "/state"
        if not (state_topic.startswith(prefix) and state_topic.endswith(suffix)):
            return None
        player_id = state_topic[len(prefix) : -len(suffix)]
        if not player_id or "/" in player_id:
            return None
        command_prefix = f"sendspin/{player_id}/cmd"
        command_topic = payload.get("command_topic")
        if isinstance(command_topic, str) and command_topic.startswith(f"{command_prefix}/"):
            command_prefix = command_topic.rsplit("/", 1)[0]
        return player_id, state_topic, command_prefix

    async def wait_bound(self, timeout: float) -> bool:
        """Wait briefly for MQTT discovery to bind a player ID."""

        if self.bound:
            return True
        try:
            async with asyncio.timeout(timeout):
                await self._bound_event.wait()
        except TimeoutError:
            pass
        return self.bound

    def handle_state_payload(self, payload: bytes | str) -> SendspinState:
        try:
            raw = json.loads(payload.decode() if isinstance(payload, (bytes, bytearray)) else str(payload))
        except (ValueError, TypeError, UnicodeDecodeError):
            logger.warning("Ignoring malformed Sendspin state payload")
            return self.state
        if not isinstance(raw, dict):
            logger.warning("Ignoring non-object Sendspin state payload")
            return self.state
        self.state = SendspinState.from_payload(raw)
        self._changed.set()
        return self.state

    def mark_unavailable(self, *, error: str | None = None) -> None:
        previous = self.state
        self.state = SendspinState(
            available=False,
            enabled=previous.enabled,
            bluetooth_connected=False,
            audio_streaming=False,
            standby=previous.standby,
            rssi_dbm=previous.rssi_dbm,
            last_error=error or "sendspin state unavailable",
        )
        self._changed.set()

    async def wait_for(self, predicate: Any, timeout: float) -> bool:
        """Wait until ``predicate(state)`` is true or timeout expires."""

        async def _loop() -> bool:
            while True:
                if predicate(self.state):
                    return True
                self._changed.clear()
                # Re-check to close the race between predicate and clear.
                if predicate(self.state):
                    return True
                await self._changed.wait()

        try:
            async with asyncio.timeout(timeout):
                return await _loop()
        except TimeoutError:
            return predicate(self.state)

    # -- commands (command name, payload) ---------------------------------

    def release_commands(self) -> list[tuple[str, str]]:
        """Park the bridge in standby, releasing A2DP/ACL without stopping MA."""

        if not self.enabled:
            return []
        if self.state.standby and not self.state.bluetooth_connected:
            return []
        return [("set_standby", "ON")]

    def prepare_commands(self) -> list[tuple[str, str]]:
        """Bring the A2DP link up before Music Assistant starts a track."""

        if not self.enabled:
            return []
        if self.state.standby:
            return [("set_standby", "OFF")]
        if not self.state.bluetooth_connected:
            return [("reconnect", "PRESS")]
        if not self.state.enabled:
            return [("set_enabled", "ON")]
        return []

    def explicit_reconnect_commands(self) -> list[tuple[str, str]]:
        if not self.enabled:
            return []
        if self.state.standby:
            return [("set_standby", "OFF")]
        return [("reconnect", "PRESS")]

    def claim_audio_commands(self) -> list[tuple[str, str]]:
        if not self.enabled or not self.state.bluetooth_connected:
            return []
        return [("claim_audio", "PRESS")]


__all__ = ["SendspinLink", "SendspinState"]
