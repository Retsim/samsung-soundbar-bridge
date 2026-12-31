"""Home Assistant MQTT discovery and command transport.

The bridge owns one MQTT connection.  It publishes retained discovery/state
and LWT availability, subscribes to its own command topics (non-retained user
commands) and optionally mirrors the Sendspin BT Bridge state/commands.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import ssl
from collections.abc import Awaitable, Callable
from typing import Any

from . import __version__
from .config import Config
from .coordinator import Coordinator
from .integrations.sendspin import SendspinLink, SendspinState
from .protocol import DEFAULT_SOURCE_IDS, Source, label_to_source, source_display_label

logger = logging.getLogger(__name__)

COMMAND_ACTIONS = {
    "source",
    "power_off",
    "prepare_music",
    "music_play",
    "return_to_tv",
    "reconnect",
    "refresh",
    "disconnect",
    "volume_up",
    "volume_down",
    "mute",
    "play_pause",
    "stop",
    "next",
    "previous",
    "repeat",
}


def _command_topic(config: Config, action: str) -> str:
    return f"{config.mqtt.topic_prefix}/cmd/{action}"


def _discovery_topic(config: Config, component: str, object_id: str) -> str:
    return f"{config.mqtt.discovery_prefix}/{component}/samsung_soundbar_{config.app.node_id}/{object_id}/config"


def build_device(config: Config) -> dict[str, Any]:
    device: dict[str, Any] = {
        "identifiers": [f"samsung_soundbar_{config.app.node_id}"],
        "name": config.app.name,
        "manufacturer": "Samsung",
        "model": config.app.model,
    }
    if config.bluetooth.mac:
        device["connections"] = [["bluetooth", config.bluetooth.mac]]
    return device


def build_discovery_payloads(config: Config, sendspin: SendspinLink | None = None) -> list[tuple[str, dict[str, Any]]]:
    """Return all retained MQTT discovery payloads for the enabled entities."""

    base = config.mqtt.topic_prefix
    state_topic = f"{base}/state"
    availability = f"{base}/availability"
    device = build_device(config)
    allowed: tuple[Source, ...] = config.soundbar.sources or DEFAULT_SOURCE_IDS
    payloads: list[tuple[str, dict[str, Any]]] = []

    def add(component: str, object_id: str, payload: dict[str, Any]) -> None:
        full: dict[str, Any] = {
            "unique_id": f"samsung_soundbar_{config.app.node_id}_{object_id}",
            # HA 2025+/2026: default_entity_id (full "<domain>.<id>") is the
            # supported way to suggest an entity_id.  With the default node_id
            # "soundbar" this yields select.soundbar_source, etc.
            "default_entity_id": f"{component}.{config.app.node_id}_{object_id}",
            "device": device,
            "availability_topic": availability,
            "payload_available": "online",
            "payload_not_available": "offline",
            "origin": {"name": "samsung-soundbar-bridge", "sw_version": __version__},
        }
        full.update(payload)
        payloads.append((_discovery_topic(config, component, object_id), full))

    options = [source_display_label(src, allowed) for src in allowed]

    add(
        "select",
        "source",
        {
            "name": "Source",
            "command_topic": _command_topic(config, "source"),
            "state_topic": state_topic,
            # Send "none" when the source is unknown/unconfirmed so HA clears
            # the option without logging "Invalid option ... 'unknown'".
            "value_template": (
                "{% set v = value_json.source_label %}"
                f"{{{{ v if v in {json.dumps(options)} else 'none' }}}}"
            ),
            "options": options,
            "icon": "mdi:import",
        },
    )
    add(
        "switch",
        "mute",
        {
            "name": "Mute",
            "command_topic": _command_topic(config, "mute"),
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.muted == true else 'OFF' }}",
            "payload_on": "ON",
            "payload_off": "OFF",
            "state_on": "ON",
            "state_off": "OFF",
            "icon": "mdi:volume-mute",
        },
    )
    add(
        "button",
        "power_off",
        {
            "name": "Power off",
            "command_topic": _command_topic(config, "power_off"),
            "payload_press": "PRESS",
            "icon": "mdi:power",
        },
    )
    add(
        "button",
        "prepare_music",
        {
            "name": "Prepare Bluetooth",
            "command_topic": _command_topic(config, "prepare_music"),
            "payload_press": "PRESS",
            "icon": "mdi:bluetooth-connect",
        },
    )
    if config.music_assistant.enabled:
        add(
            "button",
            "music_play",
            {
                "name": "Start music",
                "command_topic": _command_topic(config, "music_play"),
                "payload_press": "PRESS",
                "icon": "mdi:play",
            },
        )
    add(
        "button",
        "return_to_tv",
        {
            "name": "Return to TV",
            "command_topic": _command_topic(config, "return_to_tv"),
            "payload_press": "PRESS",
            "icon": "mdi:television",
        },
    )
    add(
        "button",
        "reconnect",
        {
            "name": "Reconnect",
            "command_topic": _command_topic(config, "reconnect"),
            "payload_press": "PRESS",
            "icon": "mdi:bluetooth-refresh",
        },
    )
    add(
        "button",
        "refresh",
        {
            "name": "Refresh state",
            "command_topic": _command_topic(config, "refresh"),
            "payload_press": "PRESS",
            "icon": "mdi:refresh",
        },
    )
    add(
        "button",
        "volume_up",
        {
            "name": "Volume up",
            "command_topic": _command_topic(config, "volume_up"),
            "payload_press": "PRESS",
            "icon": "mdi:volume-plus",
        },
    )
    add(
        "button",
        "volume_down",
        {
            "name": "Volume down",
            "command_topic": _command_topic(config, "volume_down"),
            "payload_press": "PRESS",
            "icon": "mdi:volume-minus",
        },
    )
    add(
        "button",
        "play_pause",
        {
            "name": "Play/Pause (bar)",
            "command_topic": _command_topic(config, "play_pause"),
            "payload_press": "PRESS",
            "icon": "mdi:play-pause",
        },
    )
    add(
        "button",
        "stop",
        {
            "name": "Stop (bar)",
            "command_topic": _command_topic(config, "stop"),
            "payload_press": "PRESS",
            "icon": "mdi:stop",
        },
    )
    add(
        "button",
        "next",
        {
            "name": "Next (bar)",
            "command_topic": _command_topic(config, "next"),
            "payload_press": "PRESS",
            "icon": "mdi:skip-next",
        },
    )
    add(
        "button",
        "previous",
        {
            "name": "Previous (bar)",
            "command_topic": _command_topic(config, "previous"),
            "payload_press": "PRESS",
            "icon": "mdi:skip-previous",
        },
    )
    add(
        "button",
        "repeat",
        {
            "name": "Repeat (bar)",
            "command_topic": _command_topic(config, "repeat"),
            "payload_press": "PRESS",
            "icon": "mdi:repeat",
        },
    )

    # Sensors
    add(
        "sensor",
        "status",
        {
            "name": "State",
            "state_topic": state_topic,
            "value_template": "{{ value_json.state }}",
            "json_attributes_topic": state_topic,
            "icon": "mdi:state-machine",
        },
    )
    add(
        "sensor",
        "source_active",
        {
            "name": "Active source",
            "state_topic": state_topic,
            "value_template": "{{ value_json.source_label }}",
            "icon": "mdi:import",
        },
    )
    add(
        "sensor",
        "volume",
        {
            "name": "Volume (bar)",
            "state_topic": state_topic,
            "value_template": "{{ value_json.volume }}",
            "icon": "mdi:volume-high",
        },
    )
    add(
        "sensor",
        "disconnect_reason",
        {
            "name": "Stop reason",
            "state_topic": state_topic,
            "value_template": "{{ value_json.stop_reason }}",
            "icon": "mdi:information-outline",
            "entity_category": "diagnostic",
        },
    )
    add(
        "sensor",
        "power",
        {
            "name": "Power (estimated)",
            "state_topic": state_topic,
            "value_template": "{{ value_json.power }}",
            "icon": "mdi:power-plug",
            "entity_category": "diagnostic",
        },
    )
    add(
        "sensor",
        "model",
        {
            "name": "Model",
            "state_topic": state_topic,
            "value_template": "{{ value_json.model }}",
            "icon": "mdi:speaker",
            "entity_category": "diagnostic",
        },
    )
    add(
        "sensor",
        "rssi",
        {
            "name": "RSSI",
            "state_topic": state_topic,
            "value_template": "{{ value_json.rssi }}",
            "unit_of_measurement": "dBm",
            "device_class": "signal_strength",
            "state_class": "measurement",
            "icon": "mdi:wifi",
            "entity_category": "diagnostic",
        },
    )
    add(
        "binary_sensor",
        "bluetooth",
        {
            "name": "Bluetooth",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.spp_connected else 'OFF' }}",
            "device_class": "connectivity",
        },
    )
    add(
        "binary_sensor",
        "streaming",
        {
            "name": "Audio streaming",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.streaming else 'OFF' }}",
            "device_class": "running",
        },
    )
    add(
        "binary_sensor",
        "reconnecting",
        {
            "name": "Reconnecting",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.state in ['reconnecting', 'connecting'] else 'OFF' }}",
            "device_class": "running",
            "entity_category": "diagnostic",
        },
    )
    add(
        "binary_sensor",
        "external_source",
        {
            "name": "External source",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.state == 'external_source' else 'OFF' }}",
            "icon": "mdi:television",
        },
    )
    return payloads


def _parse_payload(payload: bytes | bytearray | str) -> str:
    text = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    text = text.strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, str):
                return parsed
        except ValueError:
            pass
    return text


class MqttService:
    """Reconnecting MQTT client for HA discovery and bridge coordination."""

    def __init__(
        self,
        config: Config,
        coordinator: Coordinator,
        sendspin: SendspinLink,
        *,
        on_sendspin_state: Callable[[SendspinState], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.coordinator = coordinator
        self.sendspin = sendspin
        self._on_sendspin_state = on_sendspin_state or coordinator.on_sendspin_state
        self._client: Any = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._state_lock = asyncio.Lock()
        self._latest_state: dict[str, Any] = coordinator.snapshot.as_dict(config.soundbar.sources)
        self._command_tasks: set[asyncio.Task[Any]] = set()
        self._connected = False
        self._sendspin_state_subscribed: str | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def state_topic(self) -> str:
        return f"{self.config.mqtt.topic_prefix}/state"

    @property
    def availability_topic(self) -> str:
        return f"{self.config.mqtt.topic_prefix}/availability"

    def start(self) -> asyncio.Task[None]:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run_forever(), name="mqtt-service")
        return self._task

    async def stop(self) -> None:
        self._stopping = True
        # A clean MQTT disconnect does not trigger the broker-side LWT, so
        # publish the retained offline availability explicitly.
        client = self._client
        if client is not None and self._connected:
            with contextlib.suppress(Exception):
                await client.publish(self.availability_topic, payload="offline", qos=1, retain=True)
        tasks, self._command_tasks = list(self._command_tasks), set()
        for task in tasks:
            task.cancel()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        self._client = None
        self._connected = False
        self._sendspin_state_subscribed = None

    # -- state publishing --------------------------------------------------

    async def publish_state(self, snapshot: Any | None = None) -> None:
        """Store the latest state and publish it retained if MQTT is connected."""

        if snapshot is not None:
            self._latest_state = snapshot.as_dict(self.config.soundbar.sources)
        async with self._state_lock:
            client = self._client
            if client is None or not self._connected:
                return
            payload = json.dumps(self._latest_state, separators=(",", ":"), ensure_ascii=False)
            with contextlib.suppress(Exception):
                await client.publish(self.state_topic, payload=payload, qos=1, retain=True)

    async def publish_bridge_commands(self, commands: list[tuple[str, str]]) -> None:
        client = self._client
        if not commands:
            return
        if client is None or not self._connected:
            logger.warning("Sendspin commands not sent: MQTT is not connected")
            return
        for command, payload in commands:
            topic = self.sendspin.command_topic(command)
            try:
                # User/bridge commands are never retained.
                await client.publish(topic, payload=payload, qos=1, retain=False)
                logger.info("Sendspin command published: %s=%s", topic, payload)
            except Exception as exc:
                logger.warning("Failed to publish Sendspin command %s: %s", command, exc)

    # -- connection loop ---------------------------------------------------

    def _build_client(self) -> Any:
        from aiomqtt import Client, Will

        cfg = self.config.mqtt
        kwargs: dict[str, Any] = {
            "hostname": cfg.host,
            "port": cfg.port,
            "identifier": cfg.client_id,
            "keepalive": cfg.keepalive,
            "will": Will(self.availability_topic, payload=b"offline", qos=1, retain=True),
        }
        if cfg.username:
            kwargs["username"] = cfg.username
            kwargs["password"] = cfg.password or None
        if cfg.tls:
            kwargs["tls_context"] = ssl.create_default_context()
        return Client(**kwargs)

    async def _run_forever(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                async with self._build_client() as client:
                    self._client = client
                    self._connected = True
                    backoff = 1.0
                    logger.info("MQTT connected to %s:%s", self.config.mqtt.host, self.config.mqtt.port)
                    await self._on_connect(client)
                    async for message in client.messages:
                        if self._stopping:
                            break
                        await self._handle_message(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("MQTT connection error: %s", exc)
            finally:
                self._connected = False
                self._client = None
                # Subscriptions belong to the closed client; resubscribe on reconnect.
                self._sendspin_state_subscribed = None
            if self._stopping:
                break
            logger.info("MQTT reconnecting in %.1fs", backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)

    async def _on_connect(self, client: Any) -> None:
        cfg = self.config
        await client.publish(self.availability_topic, payload="online", qos=1, retain=True)
        discovery = build_discovery_payloads(cfg, self.sendspin)
        for topic, payload in discovery:
            await client.publish(
                topic,
                payload=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                qos=1,
                retain=True,
            )
        logger.info("Published %d Home Assistant discovery payloads", len(discovery))
        await self.publish_state()
        await client.subscribe(f"{cfg.mqtt.topic_prefix}/cmd/+", qos=1)
        await self._ensure_sendspin_subscription(client)
        if not self.sendspin.bound and self.sendspin.config.enabled and self.sendspin.config.auto_detect:
            # Sendspin Bluetooth Bridge publishes retained HA discovery configs
            # containing state_topic=sendspin/<player_id>/state and the device's
            # Bluetooth MAC.  Watch them once to bind the player automatically.
            pattern = f"{cfg.mqtt.discovery_prefix}/+/+/config"
            await client.subscribe(pattern, qos=1)
            logger.info("Waiting for Sendspin Bluetooth Bridge discovery on %s", pattern)

    async def _ensure_sendspin_subscription(self, client: Any) -> None:
        if not (self.sendspin.config.enabled and self.sendspin.bound):
            return
        if self._sendspin_state_subscribed == self.sendspin.state_topic:
            return
        previous = self._sendspin_state_subscribed
        await client.subscribe(self.sendspin.state_topic, qos=1)
        self._sendspin_state_subscribed = self.sendspin.state_topic
        if previous and previous != self.sendspin.state_topic:
            with contextlib.suppress(Exception):
                await client.unsubscribe(previous)
        logger.info("Subscribed to Sendspin bridge state %s", self.sendspin.state_topic)

    def _is_sendspin_discovery_topic(self, topic: str) -> bool:
        prefix = f"{self.config.mqtt.discovery_prefix}/"
        return topic.startswith(prefix) and topic.endswith("/config") and "/sendspin_" in topic

    async def _handle_sendspin_discovery(self, payload: bytes | str) -> None:
        try:
            raw = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        device = data.get("device") if isinstance(data.get("device"), dict) else {}
        connections = device.get("connections") if isinstance(device.get("connections"), list) else []
        mac = self.config.bluetooth.mac.upper()
        if not mac:
            return
        matches = False
        for connection in connections:
            if (
                isinstance(connection, (list, tuple))
                and len(connection) == 2
                and str(connection[0]).lower() == "bluetooth"
                and str(connection[1]).upper() == mac
            ):
                matches = True
                break
        if not matches:
            return
        parsed = SendspinLink.parse_discovery(data)
        if parsed is None:
            return
        player_id, state_topic, command_prefix = parsed
        if self.sendspin.bind(player_id, state_topic, command_prefix):
            logger.info("Auto-detected Sendspin player %r for soundbar %s", player_id, mac)
        client = self._client
        if client is not None and self._connected:
            await self._ensure_sendspin_subscription(client)

    async def _handle_message(self, message: Any) -> None:
        topic = str(message.topic)
        cmd_prefix = f"{self.config.mqtt.topic_prefix}/cmd/"
        if topic.startswith(cmd_prefix):
            action = topic[len(cmd_prefix) :]
            payload = _parse_payload(message.payload)
            self._spawn_command(action, payload)
            return
        if self._is_sendspin_discovery_topic(topic):
            await self._handle_sendspin_discovery(message.payload)
            return
        if self.sendspin.enabled and topic == self.sendspin.state_topic:
            state = self.sendspin.handle_state_payload(message.payload)
            try:
                await self._on_sendspin_state(state)
            except Exception:
                logger.exception("Failed to process Sendspin state")
            return

    def _spawn_command(self, action: str, payload: str) -> None:
        if action not in COMMAND_ACTIONS:
            logger.warning("Ignoring unknown MQTT command action %r", action)
            return
        task = asyncio.create_task(self._dispatch_command(action, payload), name=f"mqtt-cmd-{action}")
        self._command_tasks.add(task)
        task.add_done_callback(self._command_tasks.discard)

    async def _dispatch_command(self, action: str, payload: str) -> None:
        logger.info("MQTT command: %s (%r)", action, payload)
        try:
            if action == "source":
                source = label_to_source(payload, self.config.soundbar.sources)
                if source is None:
                    logger.warning("Unknown source label %r", payload)
                    return
                await self.coordinator.select_source(source)
            elif action == "power_off":
                await self.coordinator.power_off()
            elif action == "prepare_music":
                await self.coordinator.prepare_music()
            elif action == "music_play":
                await self.coordinator.request_music()
            elif action == "return_to_tv":
                await self.coordinator.return_to_tv()
            elif action == "reconnect":
                await self.coordinator.connect_explicit()
            elif action == "refresh":
                await self.coordinator.refresh()
            elif action == "disconnect":
                await self.coordinator.disconnect_explicit()
            elif action == "volume_up":
                await self.coordinator.volume_up()
            elif action == "volume_down":
                await self.coordinator.volume_down()
            elif action == "mute":
                wanted = payload.strip().lower() in {"on", "1", "true", "yes"}
                await self.coordinator.set_mute(wanted)
            elif action == "play_pause":
                await self.coordinator.play_pause()
            elif action == "stop":
                await self.coordinator.stop_playback()
            elif action == "next":
                await self.coordinator.next_track()
            elif action == "previous":
                await self.coordinator.previous_track()
            elif action == "repeat":
                await self.coordinator.repeat_toggle()
        except Exception as exc:
            logger.warning("MQTT command %s failed: %s", action, exc)


__all__ = ["COMMAND_ACTIONS", "MqttService", "build_device", "build_discovery_payloads"]
