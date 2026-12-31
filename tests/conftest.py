from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest_asyncio

from samsung_soundbar_bridge.config import (
    AppConfig,
    AutomationConfig,
    BluetoothConfig,
    Config,
    MqttConfig,
    MusicAssistantConfig,
    ReconnectConfig,
    SendspinConfig,
    SoundbarConfig,
)
from samsung_soundbar_bridge.coordinator import Coordinator
from samsung_soundbar_bridge.driver import SoundbarDriver
from samsung_soundbar_bridge.integrations.sendspin import SendspinLink
from samsung_soundbar_bridge.simulator import SimulatedSoundbarTransport


class FakeAdapterProbe:
    def __init__(self, *, available: bool = True) -> None:
        self.available_now = available
        self.calls = 0

    async def available(self) -> bool:
        self.calls += 1
        return self.available_now


class FakeMusicAssistant:
    def __init__(self, *, enabled: bool = False) -> None:
        self.enabled = enabled
        self.paused = 0
        self.played = 0
        self.stopped = 0
        self.closed = 0

    async def pause(self) -> bool:
        self.paused += 1
        return self.enabled

    async def play(self) -> bool:
        self.played += 1
        return self.enabled

    async def stop(self) -> bool:
        self.stopped += 1
        return self.enabled

    async def close(self) -> None:
        self.closed += 1


def make_config(
    tmp_path: Path,
    *,
    ma_enabled: bool = False,
    sendspin_enabled: bool = True,
    reconnect: ReconnectConfig | None = None,
    auto_connect: bool = False,
    unknown_disconnect: str = "manual",
) -> Config:
    cfg = Config(
        app=AppConfig(
            node_id="soundbar",
            name="Soundbar Salon",
            model="HW-K450",
            healthcheck_file=str(tmp_path / "heartbeat"),
        ),
        mqtt=MqttConfig(
            host="127.0.0.1",
            port=1883,
            topic_prefix="samsung_soundbar/soundbar",
            discovery_prefix="homeassistant",
            client_id="ssb-test",
        ),
        bluetooth=BluetoothConfig(mac="AA:BB:CC:DD:EE:FF", spp_channels=(1, 2)),
        soundbar=SoundbarConfig(
            command_timeout=0.5,
            query_timeout=0.4,
            ensure_bt_power_on_music=True,
            probe_on_connect=True,
        ),
        sendspin=SendspinConfig(enabled=sendspin_enabled, player_id="soundbar", wake_timeout=0.3),
        music_assistant=MusicAssistantConfig(
            enabled=ma_enabled,
            url="http://ma.local:8095",
            player_id="soundbar-player",
            token="test-token" if ma_enabled else "",
        ),
        reconnect=reconnect
        or ReconnectConfig(max_attempts=2, backoff_seconds=(0.01, 0.01), unknown_disconnect=unknown_disconnect),
        automation=AutomationConfig(
            auto_connect_on_start=auto_connect,
            release_audio_on_external_source=True,
            pause_ma_on_external_source=True,
            pause_ma_on_power_off=True,
            switch_source_to_a2dp_on_music=True,
        ),
    )
    cfg.validate()
    return cfg


@dataclass
class Runtime:
    config: Config
    transport: SimulatedSoundbarTransport
    driver: SoundbarDriver
    sendspin: SendspinLink
    coordinator: Coordinator
    ma: FakeMusicAssistant
    adapter: FakeAdapterProbe
    bridge_commands: list[tuple[str, str]] = field(default_factory=list)
    states: list[Any] = field(default_factory=list)
    tasks: list[asyncio.Task[Any]] = field(default_factory=list)

    async def close(self) -> None:
        await self.coordinator.close()
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


def build_runtime(
    config: Config,
    *,
    transport: SimulatedSoundbarTransport | None = None,
    ma: FakeMusicAssistant | None = None,
    publish_commands: Any | None = None,
) -> Runtime:
    transport = transport or SimulatedSoundbarTransport()
    driver = SoundbarDriver(transport, command_timeout=0.5, query_timeout=0.4)
    sendspin = SendspinLink(config.sendspin)
    ma = ma or FakeMusicAssistant(enabled=config.music_assistant.enabled)
    adapter = FakeAdapterProbe()
    bridge_commands: list[tuple[str, str]] = []
    states: list[Any] = []
    holder: dict[str, Coordinator] = {}

    async def on_state(snapshot: Any) -> None:
        states.append(snapshot)

    async def publish(commands: list[tuple[str, str]]) -> None:
        bridge_commands.extend(commands)
        if publish_commands is not None:
            await publish_commands(commands)
            return
        for command, payload in commands:
            if command == "set_standby" and payload == "OFF":
                sendspin.handle_state_payload(
                    json.dumps({"bluetooth_connected": True, "audio_streaming": False, "standby": False})
                )
            elif command == "set_standby" and payload == "ON":
                sendspin.handle_state_payload(
                    json.dumps({"bluetooth_connected": False, "audio_streaming": False, "standby": True})
                )
            elif command == "reconnect":
                sendspin.handle_state_payload(
                    json.dumps({"bluetooth_connected": True, "audio_streaming": False, "standby": False})
                )
            if command in {"set_standby", "reconnect"} and "coordinator" in holder:
                await holder["coordinator"].on_sendspin_state(sendspin.state)

    coordinator = Coordinator(
        config,
        driver,
        sendspin,
        ma,  # type: ignore[arg-type]
        on_state=on_state,
        publish_sendspin_commands=publish,
        adapter_probe=adapter,
        outage_recovery_initial_delay=0.01,
        outage_recovery_max_delay=0.02,
    )
    holder["coordinator"] = coordinator
    driver.on_event = coordinator.on_driver_event
    driver.on_disconnect = coordinator.on_driver_disconnect
    return Runtime(
        config=config,
        transport=transport,
        driver=driver,
        sendspin=sendspin,
        coordinator=coordinator,
        ma=ma,
        adapter=adapter,
        bridge_commands=bridge_commands,
        states=states,
    )


async def wait_until(predicate: Any, timeout: float = 1.5, interval: float = 0.005) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


@pytest_asyncio.fixture
async def runtime_factory(tmp_path: Path):
    runtimes: list[Runtime] = []

    def factory(config: Config | None = None, **kwargs: Any) -> Runtime:
        rt = build_runtime(config or make_config(tmp_path), **kwargs)
        runtimes.append(rt)
        return rt

    yield factory
    for rt in runtimes:
        await rt.close()


@pytest_asyncio.fixture
async def runtime(tmp_path: Path, runtime_factory: Any) -> Runtime:
    rt = runtime_factory(make_config(tmp_path))
    await rt.coordinator.start()
    return rt
