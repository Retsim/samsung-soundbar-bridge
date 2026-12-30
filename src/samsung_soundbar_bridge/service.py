"""Application wiring and long-running service entry point."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from dataclasses import replace
from pathlib import Path

from .config import Config
from .coordinator import Coordinator
from .discovery import DiscoveryError, detect_soundbar_mac
from .driver import SoundbarDriver
from .integrations.music_assistant import MusicAssistantClient
from .integrations.sendspin import SendspinLink
from .mqtt import MqttService
from .transport import LinuxRFCOMMTransport

logger = logging.getLogger(__name__)


def build_runtime(
    config: Config, *, transport: object | None = None
) -> tuple[Coordinator, MqttService, asyncio.Task[None]]:
    """Construct all runtime objects; exposed for tests and embedding."""

    if transport is None:
        transport = LinuxRFCOMMTransport(
            config.bluetooth.mac,
            config.bluetooth.spp_channels,
            connect_timeout=config.bluetooth.connect_timeout,
        )
    driver = SoundbarDriver(
        transport,  # type: ignore[arg-type]
        command_timeout=config.soundbar.command_timeout,
        query_timeout=config.soundbar.query_timeout,
    )
    sendspin = SendspinLink(config.sendspin)
    music_assistant = MusicAssistantClient(config.music_assistant)
    holder: dict[str, MqttService] = {}

    async def on_state(snapshot: object) -> None:
        mqtt = holder.get("mqtt")
        if mqtt is not None:
            await mqtt.publish_state(snapshot)  # type: ignore[arg-type]

    async def publish_bridge_commands(commands: list[tuple[str, str]]) -> None:
        mqtt = holder.get("mqtt")
        if mqtt is not None:
            await mqtt._publish_bridge_commands(commands)

    coordinator = Coordinator(
        config,
        driver,
        sendspin,
        music_assistant,
        on_state=on_state,
        publish_sendspin_commands=publish_bridge_commands,
    )
    driver.on_event = coordinator.on_driver_event
    driver.on_disconnect = coordinator.on_driver_disconnect
    mqtt = MqttService(
        config,
        coordinator,
        sendspin,
        on_sendspin_state=coordinator.on_sendspin_state,
        on_sendspin_unavailable=coordinator.on_sendspin_unavailable,
    )
    holder["mqtt"] = mqtt
    heartbeat = asyncio.create_task(_heartbeat_loop(config), name="heartbeat")
    return coordinator, mqtt, heartbeat


async def _heartbeat_loop(config: Config) -> None:
    path = Path(config.app.healthcheck_file)
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            path.write_text(str(int(time.time())), encoding="ascii")
        except OSError as exc:
            logger.debug("Could not write heartbeat file %s: %s", path, exc)
        await asyncio.sleep(5.0)


def log_config_summary(config: Config) -> None:
    logger.info("Starting Samsung Soundbar Bridge %s", __import__("samsung_soundbar_bridge").__version__)
    logger.info(
        "Soundbar %s (%s) at %s; RFCOMM channels=%s; adapter=%s (managed by host BlueZ)",
        config.app.name,
        config.app.model,
        config.bluetooth.mac,
        list(config.bluetooth.spp_channels),
        config.bluetooth.adapter,
    )
    logger.info(
        "MQTT %s:%s topic_prefix=%s discovery_prefix=%s tls=%s",
        config.mqtt.host,
        config.mqtt.port,
        config.mqtt.topic_prefix,
        config.mqtt.discovery_prefix,
        config.mqtt.tls,
    )
    logger.info(
        "Sendspin enabled=%s player_id=%s (auto=%s); Music Assistant enabled=%s pause_on_takeover=%s",
        config.sendspin.enabled,
        config.sendspin.player_id or "auto",
        config.sendspin.auto_detect,
        config.music_assistant.enabled,
        config.automation.pause_ma_on_external_source,
    )
    logger.info(
        "Startup policy: auto_connect_on_start=%s; unknown_disconnect=%s; reconnect attempts=%s backoff=%s",
        config.automation.auto_connect_on_start,
        config.reconnect.unknown_disconnect,
        config.reconnect.max_attempts,
        list(config.reconnect.backoff_seconds),
    )


async def run_service(config: Config) -> None:
    """Run until SIGINT/SIGTERM, then close cleanly."""

    try:
        mac = await detect_soundbar_mac(config)
    except DiscoveryError as exc:
        logger.error("Bluetooth soundbar discovery failed: %s", exc)
        raise SystemExit(1) from exc
    if mac != config.bluetooth.mac:
        logger.info("Using auto-detected soundbar MAC %s", mac)
        config = replace(config, bluetooth=replace(config.bluetooth, mac=mac))
    coordinator, mqtt, heartbeat = build_runtime(config)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop(signame: str) -> None:
        logger.info("Received %s, shutting down", signame)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, _request_stop, sig.name)

    log_config_summary(config)
    mqtt.start()
    try:
        await coordinator.start()
        await stop_event.wait()
    finally:
        logger.info("Stopping services")
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.remove_signal_handler(sig)
        await mqtt.stop()
        await coordinator.close()
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
        logger.info("Stopped")


__all__ = ["build_runtime", "log_config_summary", "run_service"]
