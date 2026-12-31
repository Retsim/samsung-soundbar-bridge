from __future__ import annotations

from pathlib import Path

import pytest

from samsung_soundbar_bridge.config import ConfigError, load_config
from samsung_soundbar_bridge.protocol import Source

TOML = """
[app]
node_id = "salon"
name = "Soundbar Salon"
model = "HW-K450"

[mqtt]
host = "mqtt.local"
port = 1883
username = "ssb"
discovery_prefix = "homeassistant"
topic_prefix = "samsung_soundbar/salon"

[bluetooth]
mac = "aa:bb:cc:dd:ee:ff"
adapter = "hci1"
spp_channels = [1, 2]
connect_timeout = 7

[soundbar]
sources = ["din", "a2dp", "aux", "hdmi", "usb"]
command_timeout = 2.5
ensure_bt_power_on_music = true

[sendspin]
enabled = true
player_id = "salon-soundbar"
wake_timeout = 9

[music_assistant]
enabled = true
url = "http://ma.local:8095/"
player_id = "ma-salon"
timeout = 4

[reconnect]
max_attempts = 4
backoff_seconds = [1, 3, 7, 15]
unknown_disconnect = "manual"

[automation]
auto_connect_on_start = false
pause_ma_on_external_source = true
"""


def test_load_config_and_env_secrets(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(TOML, encoding="utf-8")
    cfg = load_config(path, env={"SSB_MQTT_PASSWORD": "secret-mqtt", "SSB_MA_TOKEN": "secret-ma"})
    assert cfg.app.node_id == "salon"
    assert cfg.mqtt.host == "mqtt.local"
    assert cfg.mqtt.password == "secret-mqtt"
    assert "secret" not in repr(cfg.mqtt)
    assert cfg.bluetooth.mac == "AA:BB:CC:DD:EE:FF"
    assert cfg.bluetooth.adapter == "hci1"
    assert cfg.bluetooth.spp_channels == (1, 2)
    assert cfg.soundbar.sources == (Source.DIN, Source.MOBILE, Source.AUX, Source.HDMI, Source.USB)
    assert cfg.sendspin.resolved_state_topic() == "sendspin/salon-soundbar/state"
    assert cfg.sendspin.resolved_command_prefix() == "sendspin/salon-soundbar/cmd"
    assert cfg.music_assistant.resolved_api_url() == "http://ma.local:8095/api"
    assert cfg.music_assistant.token == "secret-ma"
    assert "secret" not in repr(cfg.music_assistant)
    assert cfg.reconnect.backoff_seconds == (1.0, 3.0, 7.0, 15.0)


def test_env_overrides_mqtt_and_bt(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(TOML, encoding="utf-8")
    cfg = load_config(
        path,
        env={
            "SSB_MQTT_HOST": "broker",
            "SSB_MQTT_PORT": "1884",
            "SSB_MQTT_USERNAME": "user2",
            "SSB_BT_MAC": "11:22:33:44:55:66",
            "SSB_BT_ADAPTER": "hci2",
            "SSB_LOG_LEVEL": "debug",
            "SSB_MA_TOKEN": "secret-ma",
        },
    )
    assert cfg.mqtt.host == "broker" and cfg.mqtt.port == 1884 and cfg.mqtt.username == "user2"
    assert cfg.bluetooth.mac == "11:22:33:44:55:66"
    assert cfg.bluetooth.adapter == "hci2"
    assert cfg.app.log_level == "DEBUG"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_minimal_config(tmp_path: Path):
    path = _write(
        tmp_path,
        """
[app]
node_id = "soundbar"
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[sendspin]
enabled = false
[music_assistant]
enabled = false
""",
    )
    cfg = load_config(path, env={})
    assert cfg.soundbar.sources == (Source.DIN, Source.MOBILE, Source.AUX, Source.HDMI, Source.USB)
    assert cfg.automation.auto_connect_on_start is False
    assert cfg.reconnect.unknown_disconnect == "manual"
    assert cfg.music_assistant.enabled is False
    assert cfg.mqtt.topic_prefix == "samsung_soundbar/soundbar"


@pytest.mark.parametrize(
    "patch, message",
    [
        ('mac = "not-a-mac"', "invalid bluetooth.mac"),
        ("spp_channels = []", "spp_channels"),
        ("spp_channels = [0, 31]", "invalid RFCOMM channel"),
        ('sources = ["din", "tuner"]', "not part of the validated"),
        ("sources = []", "non-empty list"),
    ],
)
def test_bluetooth_and_source_validation(tmp_path: Path, patch: str, message: str):
    text = """
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
spp_channels = [1, 2]
[soundbar]
sources = ["din", "a2dp"]
[sendspin]
enabled = false
"""
    if patch.startswith("mac"):
        text = text.replace('mac = "AA:BB:CC:DD:EE:FF"', patch)
    elif patch.startswith("spp_channels"):
        text = text.replace("spp_channels = [1, 2]", patch)
    else:
        text = text.replace('sources = ["din", "a2dp"]', patch)
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, text), env={})


def test_empty_mac_is_valid_with_auto_detect_and_sendspin_auto(tmp_path: Path):
    path = _write(
        tmp_path,
        """
[app]
node_id = "soundbar"
[bluetooth]
mac = ""
[sendspin]
enabled = true
[music_assistant]
enabled = false
""",
    )
    cfg = load_config(path, env={})
    assert cfg.bluetooth.mac == "" and cfg.bluetooth.auto_detect is True
    assert cfg.sendspin.enabled is True and cfg.sendspin.player_id == "" and cfg.sendspin.auto_detect is True
    assert cfg.mqtt.host == "127.0.0.1"
    assert cfg.music_assistant.enabled is False


def test_empty_mac_rejected_only_when_auto_detect_disabled(tmp_path: Path):
    path = _write(
        tmp_path,
        """
[bluetooth]
mac = ""
auto_detect = false
[sendspin]
enabled = false
""",
    )
    with pytest.raises(ConfigError, match="bluetooth.mac is required"):
        load_config(path, env={})


def test_env_only_runtime_without_config_file(tmp_path: Path):
    env = {
        "SSB_MQTT_USERNAME": "mqtt-user",
        "SSB_MQTT_PASSWORD": "mqtt-pass",
        "SSB_MA_TOKEN": "ma-token",
        "SSB_MA_PLAYER_ID": "ma-player",
    }
    cfg = load_config(tmp_path / "missing.toml", env=env, allow_missing=True)
    assert cfg.app.node_id == "soundbar"
    assert cfg.bluetooth.auto_detect is True
    assert cfg.sendspin.auto_detect is True
    assert cfg.music_assistant.enabled is True
    assert cfg.music_assistant.token == "ma-token"
    assert cfg.music_assistant.player_id == "ma-player"
    with pytest.raises(ConfigError, match="music_assistant.player_id"):
        load_config(tmp_path / "missing.toml", env={}, allow_missing=True)
    with pytest.raises(ConfigError, match="music_assistant.token"):
        load_config(tmp_path / "missing.toml", env={"SSB_MA_PLAYER_ID": "p"}, allow_missing=True)


def test_music_assistant_required_by_default(tmp_path: Path):
    path = _write(
        tmp_path,
        """
[app]
node_id = "soundbar"
""",
    )
    with pytest.raises(ConfigError, match="music_assistant.player_id"):
        load_config(path, env={})
    with pytest.raises(ConfigError, match="music_assistant.token"):
        load_config(path, env={"SSB_MA_PLAYER_ID": "player-1"})


def test_sendspin_auto_detect_disabled_requires_topics(tmp_path: Path):
    path = _write(
        tmp_path,
        """
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[sendspin]
enabled = true
auto_detect = false
""",
    )
    with pytest.raises(ConfigError, match="sendspin.auto_detect=false"):
        load_config(path, env={})


def test_validation_errors(tmp_path: Path):
    bad_node = _write(
        tmp_path,
        """
[app]
node_id = "bad id!"
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[sendspin]
enabled = false
""",
    )
    with pytest.raises(ConfigError, match="node_id"):
        load_config(bad_node, env={})
    bad_topic = _write(
        tmp_path,
        """
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[mqtt]
topic_prefix = "foo/+/bar"
[sendspin]
enabled = false
""",
    )
    with pytest.raises(ConfigError, match="topic_prefix"):
        load_config(bad_topic, env={})
    bad_policy = _write(
        tmp_path,
        """
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[sendspin]
enabled = false
[music_assistant]
enabled = false
[reconnect]
unknown_disconnect = "always"
""",
    )
    with pytest.raises(ConfigError, match="unknown_disconnect"):
        load_config(bad_policy, env={})
    bad_ma = _write(
        tmp_path,
        """
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[sendspin]
enabled = false
[music_assistant]
enabled = true
""",
    )
    with pytest.raises(ConfigError, match="music_assistant.player_id"):
        load_config(bad_ma, env={})


def test_missing_or_invalid_toml(tmp_path: Path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.toml", env={})
    bad = _write(tmp_path, "not = [toml")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(bad, env={})
