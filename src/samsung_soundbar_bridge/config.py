"""Persistent TOML configuration with environment overrides for secrets."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .protocol import DEFAULT_SOURCE_IDS, Source, parse_source

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")


class ConfigError(ValueError):
    """Invalid or missing configuration."""


@dataclass(frozen=True, slots=True)
class AppConfig:
    node_id: str = "soundbar"
    name: str = "Samsung Soundbar"
    model: str = "HW-K450"
    log_level: str = "INFO"
    healthcheck_file: str = "/tmp/samsung-soundbar-bridge.heartbeat"


@dataclass(frozen=True, slots=True)
class MqttConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    username: str = ""
    password: str = field(default="", repr=False)
    tls: bool = False
    discovery_prefix: str = "homeassistant"
    topic_prefix: str = "samsung_soundbar/soundbar"
    client_id: str = ""
    keepalive: int = 30


@dataclass(frozen=True, slots=True)
class BluetoothConfig:
    mac: str = ""  # optional: auto-detected from paired BlueZ devices when empty
    auto_detect: bool = True
    name_hint: str = "Soundbar"
    adapter: str = "hci0"
    spp_channels: tuple[int, ...] = (1, 2)
    connect_timeout: float = 10.0


@dataclass(frozen=True, slots=True)
class SoundbarConfig:
    sources: tuple[Source, ...] = DEFAULT_SOURCE_IDS
    command_timeout: float = 4.0
    query_timeout: float = 3.0
    ensure_bt_power_on_music: bool = True
    probe_on_connect: bool = True
    # Optional experimental source read after an audio stop while SPP stays up.
    # GET_CURRENT_SOURCE exists in the protocol table but was not called by the
    # Android UI; keep disabled until validated on the real HW-K450.
    probe_source_on_stream_stop: bool = False


@dataclass(frozen=True, slots=True)
class SendspinConfig:
    enabled: bool = True
    player_id: str = ""  # optional: auto-detected from MQTT discovery using the soundbar MAC
    auto_detect: bool = True
    state_topic: str = ""
    command_topic_prefix: str = ""
    wake_timeout: float = 12.0
    discovery_timeout: float = 2.0

    def resolved_state_topic(self) -> str:
        if self.state_topic:
            return self.state_topic
        return f"sendspin/{self.player_id}/state"

    def resolved_command_prefix(self) -> str:
        if self.command_topic_prefix:
            return self.command_topic_prefix.rstrip("/")
        return f"sendspin/{self.player_id}/cmd"


@dataclass(frozen=True, slots=True)
class MusicAssistantConfig:
    enabled: bool = True
    url: str = "http://127.0.0.1:8095"
    player_id: str = ""
    token: str = field(default="", repr=False)
    timeout: float = 5.0

    def resolved_api_url(self) -> str:
        base = self.url.rstrip("/")
        return base if base.endswith("/api") else base + "/api"


@dataclass(frozen=True, slots=True)
class ReconnectConfig:
    max_attempts: int = 3
    backoff_seconds: tuple[float, ...] = (2.0, 5.0, 10.0)
    unknown_disconnect: str = "manual"  # "manual" (default) or "reconnect"


@dataclass(frozen=True, slots=True)
class AutomationConfig:
    auto_connect_on_start: bool = False
    release_audio_on_external_source: bool = True
    pause_ma_on_external_source: bool = True
    pause_ma_on_power_off: bool = True
    switch_source_to_a2dp_on_music: bool = True


@dataclass(frozen=True, slots=True)
class Config:
    app: AppConfig = field(default_factory=AppConfig)
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    bluetooth: BluetoothConfig = field(default_factory=BluetoothConfig)
    soundbar: SoundbarConfig = field(default_factory=SoundbarConfig)
    sendspin: SendspinConfig = field(default_factory=SendspinConfig)
    music_assistant: MusicAssistantConfig = field(default_factory=MusicAssistantConfig)
    reconnect: ReconnectConfig = field(default_factory=ReconnectConfig)
    automation: AutomationConfig = field(default_factory=AutomationConfig)

    def validate(self) -> None:
        if not self.app.node_id or not re.match(r"^[A-Za-z0-9_-]+$", self.app.node_id):
            raise ConfigError("app.node_id must match [A-Za-z0-9_-]+")
        if not self.bluetooth.mac and not self.bluetooth.auto_detect:
            raise ConfigError("bluetooth.mac is required when bluetooth.auto_detect=false")
        if self.bluetooth.mac and not MAC_RE.match(self.bluetooth.mac):
            raise ConfigError(f"invalid bluetooth.mac: {self.bluetooth.mac!r}")
        if not self.bluetooth.spp_channels:
            raise ConfigError("bluetooth.spp_channels must not be empty")
        for channel in self.bluetooth.spp_channels:
            if not 1 <= int(channel) <= 30:
                raise ConfigError(f"invalid RFCOMM channel: {channel!r}")
        if not self.mqtt.topic_prefix or any(c in self.mqtt.topic_prefix for c in "#+"):
            raise ConfigError("mqtt.topic_prefix must be a literal topic, without wildcards")
        if not self.soundbar.sources:
            raise ConfigError("soundbar.sources must not be empty")
        if self.sendspin.enabled and not self.sendspin.auto_detect:
            if not (self.sendspin.player_id or self.sendspin.state_topic):
                raise ConfigError(
                    "sendspin.player_id or sendspin.state_topic is required when sendspin.auto_detect=false"
                )
            if not (self.sendspin.player_id or self.sendspin.command_topic_prefix):
                raise ConfigError("sendspin.player_id is required to derive the command topic prefix")
        if self.music_assistant.enabled:
            if not self.music_assistant.player_id:
                raise ConfigError(
                    "music_assistant.player_id is required (set SSB_MA_PLAYER_ID in Compose or [music_assistant] player_id)"
                )
            if not self.music_assistant.token:
                raise ConfigError(
                    "music_assistant.token is required (set SSB_MA_TOKEN in Compose or [music_assistant] token)"
                )
        if self.reconnect.max_attempts < 0:
            raise ConfigError("reconnect.max_attempts must be >= 0")
        if not self.reconnect.backoff_seconds:
            raise ConfigError("reconnect.backoff_seconds must not be empty")
        if any(float(v) < 0 for v in self.reconnect.backoff_seconds):
            raise ConfigError("reconnect.backoff_seconds values must be >= 0")
        if self.reconnect.unknown_disconnect not in {"manual", "reconnect"}:
            raise ConfigError("reconnect.unknown_disconnect must be 'manual' or 'reconnect'")


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"config section [{key}] must be a table")
    return value


def _bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.lower() in {"1", "true", "yes", "on"}:
            return True
        if value.lower() in {"0", "false", "no", "off"}:
            return False
    raise ConfigError(f"{name} must be a boolean")


def _float(value: Any, name: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number") from exc


def _int(value: Any, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def _sources(raw: Any) -> tuple[Source, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("soundbar.sources must be a non-empty list")
    result: list[Source] = []
    for item in raw:
        try:
            source = parse_source(item)
        except ValueError as exc:
            raise ConfigError(f"invalid source in soundbar.sources: {item!r}") from exc
        if source not in DEFAULT_SOURCE_IDS:
            raise ConfigError(
                f"source {item!r} is not part of the validated HW-K450 source set "
                f"{[s.name for s in DEFAULT_SOURCE_IDS]}"
            )
        if source not in result:
            result.append(source)
    return tuple(result)


def load_config(
    path: str | os.PathLike[str], *, env: dict[str, str] | None = None, allow_missing: bool = False
) -> Config:
    """Load and validate a TOML configuration file.

    Secrets are read from the environment (``SSB_MQTT_PASSWORD``,
    ``SSB_MA_TOKEN``); they are never required in the TOML file.
    """

    environ = dict(os.environ if env is None else env)
    cfg_path = Path(path)
    try:
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if not allow_missing:
            raise ConfigError(f"configuration file not found: {cfg_path}") from exc
        raw = {}
    except OSError as exc:
        raise ConfigError(f"cannot read configuration file {cfg_path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {cfg_path}: {exc}") from exc

    app = _section(raw, "app")
    mqtt = _section(raw, "mqtt")
    bt = _section(raw, "bluetooth")
    sb = _section(raw, "soundbar")
    ss = _section(raw, "sendspin")
    ma = _section(raw, "music_assistant")
    rc = _section(raw, "reconnect")
    auto = _section(raw, "automation")

    node_id = str(environ.get("SSB_APP_NODE_ID", app.get("node_id", "soundbar")))
    topic_prefix = str(environ.get("SSB_TOPIC_PREFIX", mqtt.get("topic_prefix", f"samsung_soundbar/{node_id}")))

    app_cfg = AppConfig(
        node_id=node_id,
        name=str(environ.get("SSB_APP_NAME", app.get("name", "Samsung Soundbar"))),
        model=str(environ.get("SSB_APP_MODEL", app.get("model", "HW-K450"))),
        log_level=str(environ.get("SSB_LOG_LEVEL", app.get("log_level", "INFO"))).upper(),
        healthcheck_file=str(app.get("healthcheck_file", "/tmp/samsung-soundbar-bridge.heartbeat")),
    )

    password = environ.get("SSB_MQTT_PASSWORD", str(mqtt.get("password", "")))
    mqtt_cfg = MqttConfig(
        host=str(environ.get("SSB_MQTT_HOST", mqtt.get("host", "127.0.0.1"))),
        port=_int(environ.get("SSB_MQTT_PORT", mqtt.get("port", 1883)), "mqtt.port"),
        username=str(environ.get("SSB_MQTT_USERNAME", mqtt.get("username", ""))),
        password=password,
        tls=_bool(environ.get("SSB_MQTT_TLS", mqtt.get("tls", False)), "mqtt.tls"),
        discovery_prefix=str(environ.get("SSB_DISCOVERY_PREFIX", mqtt.get("discovery_prefix", "homeassistant"))),
        topic_prefix=topic_prefix,
        client_id=str(environ.get("SSB_MQTT_CLIENT_ID", mqtt.get("client_id") or f"samsung-soundbar-bridge-{node_id}")),
        keepalive=_int(mqtt.get("keepalive", 30), "mqtt.keepalive"),
    )

    channels_raw = bt.get("spp_channels", [1, 2])
    if not isinstance(channels_raw, list):
        raise ConfigError("bluetooth.spp_channels must be a list of RFCOMM channels")
    bt_cfg = BluetoothConfig(
        mac=str(environ.get("SSB_BT_MAC", bt.get("mac", ""))).upper(),
        auto_detect=_bool(bt.get("auto_detect", True), "bluetooth.auto_detect"),
        name_hint=str(bt.get("name_hint", "Soundbar")),
        adapter=str(environ.get("SSB_BT_ADAPTER", bt.get("adapter", "hci0"))),
        spp_channels=tuple(_int(c, "bluetooth.spp_channels") for c in channels_raw),
        connect_timeout=_float(bt.get("connect_timeout", 10.0), "bluetooth.connect_timeout"),
    )

    sb_cfg = SoundbarConfig(
        sources=_sources(sb.get("sources", [s.name.lower() for s in DEFAULT_SOURCE_IDS])),
        command_timeout=_float(sb.get("command_timeout", 4.0), "soundbar.command_timeout"),
        query_timeout=_float(sb.get("query_timeout", 3.0), "soundbar.query_timeout"),
        ensure_bt_power_on_music=_bool(sb.get("ensure_bt_power_on_music", True), "soundbar.ensure_bt_power_on_music"),
        probe_on_connect=_bool(sb.get("probe_on_connect", True), "soundbar.probe_on_connect"),
        probe_source_on_stream_stop=_bool(
            sb.get("probe_source_on_stream_stop", False), "soundbar.probe_source_on_stream_stop"
        ),
    )

    player_id = str(environ.get("SSB_SENDSPIN_PLAYER_ID", ss.get("player_id", "")))
    ss_cfg = SendspinConfig(
        enabled=_bool(ss.get("enabled", True), "sendspin.enabled"),
        player_id=player_id,
        auto_detect=_bool(ss.get("auto_detect", True), "sendspin.auto_detect"),
        state_topic=str(ss.get("state_topic", "")),
        command_topic_prefix=str(ss.get("command_topic_prefix", "")),
        wake_timeout=_float(ss.get("wake_timeout", 12.0), "sendspin.wake_timeout"),
        discovery_timeout=_float(ss.get("discovery_timeout", 2.0), "sendspin.discovery_timeout"),
    )

    token_env = str(ma.get("token_env", "SSB_MA_TOKEN"))
    ma_cfg = MusicAssistantConfig(
        enabled=_bool(environ.get("SSB_MA_ENABLED", ma.get("enabled", True)), "music_assistant.enabled"),
        url=str(environ.get("SSB_MA_URL", ma.get("url", "http://127.0.0.1:8095"))),
        player_id=str(environ.get("SSB_MA_PLAYER_ID", ma.get("player_id", player_id if ss_cfg.enabled else ""))),
        token=str(environ.get("SSB_MA_TOKEN", environ.get(token_env, str(ma.get("token", ""))))),
        timeout=_float(ma.get("timeout", 5.0), "music_assistant.timeout"),
    )

    backoff_raw = rc.get("backoff_seconds", [2, 5, 10])
    if not isinstance(backoff_raw, list):
        raise ConfigError("reconnect.backoff_seconds must be a list")
    rc_cfg = ReconnectConfig(
        max_attempts=_int(rc.get("max_attempts", 3), "reconnect.max_attempts"),
        backoff_seconds=tuple(_float(v, "reconnect.backoff_seconds") for v in backoff_raw),
        unknown_disconnect=str(rc.get("unknown_disconnect", "manual")).lower(),
    )

    auto_cfg = AutomationConfig(
        auto_connect_on_start=_bool(auto.get("auto_connect_on_start", False), "automation.auto_connect_on_start"),
        release_audio_on_external_source=_bool(
            auto.get("release_audio_on_external_source", True), "automation.release_audio_on_external_source"
        ),
        pause_ma_on_external_source=_bool(
            auto.get("pause_ma_on_external_source", True), "automation.pause_ma_on_external_source"
        ),
        pause_ma_on_power_off=_bool(auto.get("pause_ma_on_power_off", True), "automation.pause_ma_on_power_off"),
        switch_source_to_a2dp_on_music=_bool(
            auto.get("switch_source_to_a2dp_on_music", True), "automation.switch_source_to_a2dp_on_music"
        ),
    )

    cfg = Config(
        app=app_cfg,
        mqtt=mqtt_cfg,
        bluetooth=bt_cfg,
        soundbar=sb_cfg,
        sendspin=ss_cfg,
        music_assistant=ma_cfg,
        reconnect=rc_cfg,
        automation=auto_cfg,
    )
    cfg.validate()
    return cfg
