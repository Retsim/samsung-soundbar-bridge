from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import make_config

from samsung_soundbar_bridge.config import MusicAssistantConfig, SendspinConfig
from samsung_soundbar_bridge.integrations.music_assistant import MusicAssistantClient
from samsung_soundbar_bridge.integrations.sendspin import SendspinLink, SendspinState
from samsung_soundbar_bridge.mqtt import MqttService, _parse_payload, build_discovery_payloads
from samsung_soundbar_bridge.protocol import Source
from samsung_soundbar_bridge.state import Snapshot


def test_sendspin_state_parsing():
    state = SendspinState.from_payload(
        {
            "enabled": "ON",
            "bluetooth_connected": True,
            "audio_streaming": False,
            "standby": "OFF",
            "reconnecting": False,
            "rssi_dbm": "-64",
            "health_state": "healthy",
            "last_error": None,
        }
    )
    assert state.available and state.enabled and state.bluetooth_connected
    assert state.ready_for_audio is True
    assert state.rssi_dbm == -64 and state.health == "healthy"
    unavailable = SendspinState.from_payload({"bluetooth_connected": False, "standby": True})
    assert unavailable.ready_for_audio is False
    bad = SendspinState.from_payload({"rssi_dbm": "n/a", "bluetooth_connected": "false"})
    assert bad.rssi_dbm is None and bad.bluetooth_connected is False


def test_sendspin_commands_and_topics():
    link = SendspinLink(SendspinConfig(enabled=True, player_id="salon"))
    assert link.state_topic == "sendspin/salon/state"
    assert link.command_topic("reconnect") == "sendspin/salon/cmd/reconnect"
    assert link.enabled is True
    # Unknown state: reconnect is requested before playback.
    assert link.prepare_commands() == [("reconnect", "PRESS")]
    link.handle_state_payload(json.dumps({"bluetooth_connected": True, "audio_streaming": False}))
    assert link.prepare_commands() == []
    assert link.release_commands() == [("set_standby", "ON")]
    assert link.claim_audio_commands() == [("claim_audio", "PRESS")]
    link.handle_state_payload(json.dumps({"standby": True, "bluetooth_connected": False}))
    assert link.prepare_commands() == [("set_standby", "OFF")]
    assert link.explicit_reconnect_commands() == [("set_standby", "OFF")]
    assert link.release_commands() == []
    # Disabled bridge has no commands.
    disabled = SendspinLink(SendspinConfig(enabled=False))
    assert disabled.enabled is False and disabled.prepare_commands() == [] and disabled.release_commands() == []


@pytest.mark.asyncio
async def test_sendspin_wait_for_and_malformed_payload():
    link = SendspinLink(SendspinConfig(enabled=True, player_id="salon"))
    assert await link.wait_for(lambda s: s.bluetooth_connected, timeout=0.02) is False
    link.handle_state_payload("not json")
    assert link.state.available is False
    link.handle_state_payload("[1,2]")
    assert link.state.available is False

    async def update():
        await asyncio.sleep(0.01)
        link.handle_state_payload(json.dumps({"bluetooth_connected": True}))

    task = asyncio.create_task(update())
    assert await link.wait_for(lambda s: s.ready_for_audio, timeout=0.5) is True
    await task


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: Any):
        return False


class _FakeSession:
    def __init__(self, status: int = 200) -> None:
        self.calls: list[dict[str, Any]] = []
        self.status = status
        self.closed = False

    def post(self, url: str, *, json: Any, headers: Any, timeout: Any):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        return _FakeResponse(self.status)

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_music_assistant_http_client_contract():
    session = _FakeSession()
    cfg = MusicAssistantConfig(
        enabled=True,
        url="http://ma.local:8095/",
        player_id="player-1",
        token="super-secret-token",
        timeout=2.5,
    )
    client = MusicAssistantClient(cfg, session=session)
    assert client.enabled is True
    assert await client.pause() is True
    assert await client.stop() is True
    assert await client.play() is True
    assert [c["json"]["command"] for c in session.calls] == [
        "players/cmd/pause",
        "players/cmd/stop",
        "players/cmd/play",
    ]
    assert all(c["url"] == "http://ma.local:8095/api" for c in session.calls)
    assert all(c["json"]["args"] == {"player_id": "player-1"} for c in session.calls)
    assert all(c["headers"]["Authorization"] == "Bearer super-secret-token" for c in session.calls)
    assert all("message_id" in c["json"] for c in session.calls)
    # Injected session is not closed by the client.
    await client.close()
    assert session.closed is False


@pytest.mark.asyncio
async def test_music_assistant_error_and_disabled():
    session = _FakeSession(status=500)
    cfg = MusicAssistantConfig(enabled=True, url="http://ma.local:8095", player_id="p", token="t")
    client = MusicAssistantClient(cfg, session=session)
    assert await client.pause() is False

    disabled_session = _FakeSession()
    client2 = MusicAssistantClient(MusicAssistantConfig(enabled=False), session=disabled_session)
    assert await client2.pause() is False
    assert disabled_session.calls == []

    no_token_session = _FakeSession()
    client3 = MusicAssistantClient(
        MusicAssistantConfig(enabled=True, player_id="p", token=""), session=no_token_session
    )
    assert await client3.pause() is False
    assert no_token_session.calls == []


def test_discovery_payloads_without_experimental_entities(tmp_path: Path):
    cfg = make_config(tmp_path, ma_enabled=False)
    payloads = build_discovery_payloads(cfg)
    by_object = {}
    for topic, payload in payloads:
        parts = topic.split("/")
        assert parts[0] == "homeassistant" and parts[-1] == "config"
        by_object[parts[3]] = payload
        assert payload["unique_id"].startswith("samsung_soundbar_soundbar_")
        assert "object_id" not in payload
        assert payload["default_entity_id"].startswith(f"{parts[1]}.soundbar_")
        assert payload["availability_topic"] == "samsung_soundbar/soundbar/availability"
        assert payload["device"]["connections"] == [["bluetooth", "AA:BB:CC:DD:EE:FF"]]
        assert payload["device"]["model"] == "HW-K450"
        json.dumps(payload)  # must be serialisable
    # No unsupported entities: no absolute volume number, no power switch, no bass/sound mode.
    assert "number" not in {topic.split("/")[1] for topic, _ in payloads}
    assert "sound_mode" not in by_object and "bass" not in by_object and "volume_number" not in by_object
    assert "music_play" not in by_object
    assert by_object["source"]["options"] == ["D.IN", "Bluetooth", "AUX", "HDMI", "USB"]
    assert "none" in by_object["source"]["value_template"]
    assert by_object["source"]["command_topic"] == "samsung_soundbar/soundbar/cmd/source"
    assert by_object["mute"]["value_template"] == "{{ 'ON' if value_json.muted == true else 'OFF' }}"
    assert by_object["bluetooth"]["device_class"] == "connectivity"
    assert by_object["streaming"]["device_class"] == "running"
    assert by_object["rssi"]["unit_of_measurement"] == "dBm"
    assert by_object["status"]["json_attributes_topic"] == "samsung_soundbar/soundbar/state"
    assert by_object["status"]["value_template"] == "{{ value_json.state }}"
    # State is JSON and never a command; command topics are distinct.
    assert by_object["volume"]["state_topic"] == "samsung_soundbar/soundbar/state"
    actions = {p["command_topic"].split("/")[-1] for p in by_object.values() if "command_topic" in p}
    assert {
        "source",
        "power_off",
        "prepare_music",
        "return_to_tv",
        "reconnect",
        "mute",
        "volume_up",
        "volume_down",
    } <= actions


def test_discovery_with_music_assistant_adds_play_button(tmp_path: Path):
    cfg = make_config(tmp_path, ma_enabled=True)
    payloads = build_discovery_payloads(cfg)
    objects = {topic.split("/")[3]: payload for topic, payload in payloads}
    assert "music_play" in objects
    assert objects["music_play"]["command_topic"] == "samsung_soundbar/soundbar/cmd/music_play"


def test_parse_payload():
    assert _parse_payload(b"ON") == "ON"
    assert _parse_payload(b'"D.IN"') == "D.IN"
    assert _parse_payload(" Bluetooth ") == "Bluetooth"
    assert _parse_payload(b"\xff") == "�"


class _FakeCommandCoordinator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.snapshot = Snapshot()

    async def select_source(self, source):
        self.calls.append(("select_source", source))

    async def power_off(self):
        self.calls.append(("power_off", None))

    async def prepare_music(self):
        self.calls.append(("prepare_music", None))

    async def request_music(self):
        self.calls.append(("request_music", None))

    async def return_to_tv(self):
        self.calls.append(("return_to_tv", None))

    async def connect_explicit(self):
        self.calls.append(("connect_explicit", None))

    async def refresh(self):
        self.calls.append(("refresh", None))

    async def disconnect_explicit(self):
        self.calls.append(("disconnect_explicit", None))

    async def volume_up(self):
        self.calls.append(("volume_up", None))

    async def volume_down(self):
        self.calls.append(("volume_down", None))

    async def set_mute(self, wanted):
        self.calls.append(("set_mute", wanted))

    async def play_pause(self):
        self.calls.append(("play_pause", None))

    async def stop_playback(self):
        self.calls.append(("stop_playback", None))

    async def next_track(self):
        self.calls.append(("next_track", None))

    async def previous_track(self):
        self.calls.append(("previous_track", None))

    async def repeat_toggle(self):
        self.calls.append(("repeat_toggle", None))

    async def on_sendspin_state(self, state):
        self.calls.append(("on_sendspin_state", state))

    async def on_sendspin_unavailable(self, **kwargs):
        self.calls.append(("on_sendspin_unavailable", kwargs))


@pytest.mark.asyncio
async def test_mqtt_command_dispatch_mapping(tmp_path: Path):
    cfg = make_config(tmp_path, ma_enabled=True)
    fake = _FakeCommandCoordinator()
    link = SendspinLink(cfg.sendspin)
    service = MqttService(cfg, fake, link)  # type: ignore[arg-type]
    await service._dispatch_command("source", "D.IN")
    await service._dispatch_command("source", "Bluetooth")
    await service._dispatch_command("source", "nope")
    await service._dispatch_command("mute", "ON")
    await service._dispatch_command("mute", "OFF")
    await service._dispatch_command("power_off", "PRESS")
    await service._dispatch_command("prepare_music", "PRESS")
    await service._dispatch_command("music_play", "PRESS")
    await service._dispatch_command("return_to_tv", "PRESS")
    await service._dispatch_command("reconnect", "PRESS")
    await service._dispatch_command("volume_up", "PRESS")
    await service._dispatch_command("unknown", "PRESS")
    assert fake.calls == [
        ("select_source", Source.DIN),
        ("select_source", Source.MOBILE),
        ("set_mute", True),
        ("set_mute", False),
        ("power_off", None),
        ("prepare_music", None),
        ("request_music", None),
        ("return_to_tv", None),
        ("connect_explicit", None),
        ("volume_up", None),
    ]


class _FakeMqttClient:
    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []
        self.subscribed: list[tuple[str, int]] = []

    async def publish(self, topic: str, *, payload: Any, qos: int = 0, retain: bool = False) -> None:
        self.published.append({"topic": topic, "payload": payload, "qos": qos, "retain": retain})

    async def subscribe(self, topic: str, *, qos: int = 0) -> None:
        self.subscribed.append((topic, qos))


@pytest.mark.asyncio
async def test_mqtt_connect_publishes_retained_and_commands_non_retained(tmp_path: Path):
    cfg = make_config(tmp_path, ma_enabled=True)
    fake_coord = _FakeCommandCoordinator()
    link = SendspinLink(cfg.sendspin)
    service = MqttService(cfg, fake_coord, link)  # type: ignore[arg-type]
    client = _FakeMqttClient()
    service._client = client
    service._connected = True
    await service._on_connect(client)
    by_topic = {item["topic"]: item for item in client.published if isinstance(item["topic"], str)}
    assert by_topic["samsung_soundbar/soundbar/availability"]["payload"] == "online"
    assert by_topic["samsung_soundbar/soundbar/availability"]["retain"] is True
    assert by_topic["samsung_soundbar/soundbar/state"]["retain"] is True
    discovery = [item for item in client.published if str(item["topic"]).startswith("homeassistant/")]
    assert len(discovery) > 15 and all(item["retain"] for item in discovery)
    assert ("samsung_soundbar/soundbar/cmd/+", 1) in client.subscribed
    assert ("sendspin/soundbar/state", 1) in client.subscribed
    # Commands to the Sendspin bridge are never retained.
    await service.publish_bridge_commands([("reconnect", "PRESS"), ("set_standby", "ON")])
    cmds = [item for item in client.published if str(item["topic"]).startswith("sendspin/")]
    assert [(c["topic"], c["payload"], c["retain"]) for c in cmds] == [
        ("sendspin/soundbar/cmd/reconnect", "PRESS", False),
        ("sendspin/soundbar/cmd/set_standby", "ON", False),
    ]
    # Clean stop publishes retained offline explicitly and closes nothing else.
    await service.stop()
    assert client.published[-1]["topic"] == "samsung_soundbar/soundbar/availability"
    assert client.published[-1]["payload"] == "offline"
    assert client.published[-1]["retain"] is True


def test_select_soundbar_from_bluez_objects():
    from samsung_soundbar_bridge.discovery import select_soundbar_from_objects

    objects = {
        "/org/bluez/hci1/dev_AA_BB_CC_DD_EE_FF": {
            "org.bluez.Device1": {
                "Address": "AA:BB:CC:DD:EE:FF",
                "Name": "[Samsung] Soundbar HW-K450",
                "Alias": "Soundbar Salon",
                "Paired": True,
                "Connected": False,
            }
        },
        "/org/bluez/hci1/dev_11_22_33_44_55_66": {
            "org.bluez.Device1": {
                "Address": "11:22:33:44:55:66",
                "Name": "Phone",
                "Paired": True,
            }
        },
        "/org/bluez/hci1/dev_00_11_22_33_44_55": {
            "org.bluez.Device1": {
                "Address": "00:11:22:33:44:55",
                "Name": "[Samsung] Soundbar unpaired",
                "Paired": False,
            }
        },
    }
    result = select_soundbar_from_objects(objects, model="HW-K450")
    assert result.mac == "AA:BB:CC:DD:EE:FF"
    # Explicit MAC hint wins even if the device name is custom.
    custom = {
        "/org/bluez/hci1/dev_AA_BB_CC_DD_EE_FF": {
            "org.bluez.Device1": {
                "Address": "AA:BB:CC:DD:EE:FF",
                "Name": "Living room speaker",
                "Paired": True,
            }
        }
    }
    assert select_soundbar_from_objects(custom, mac_hint="aa:bb:cc:dd:ee:ff").mac == "AA:BB:CC:DD:EE:FF"
    # Unpaired / unrelated devices only -> no automatic pick.
    none = select_soundbar_from_objects(
        {"/org/bluez/hci1/dev_11_22_33_44_55_66": objects["/org/bluez/hci1/dev_11_22_33_44_55_66"]},
        model="HW-K450",
    )
    assert none.mac is None and "Pair" in none.reason
    # Two identical paired soundbars -> ambiguous, explicit MAC required.
    two = dict(objects)
    two["/org/bluez/hci1/dev_AA_BB_CC_DD_EE_00"] = {
        "org.bluez.Device1": {
            "Address": "AA:BB:CC:DD:EE:00",
            "Name": "[Samsung] Soundbar HW-K450",
            "Paired": True,
        }
    }
    amb = select_soundbar_from_objects(two, model="HW-K450")
    assert amb.mac is None and "Several" in amb.reason


@pytest.mark.asyncio
async def test_sendspin_auto_binding_from_discovery_payload():
    link = SendspinLink(SendspinConfig(enabled=True, auto_detect=True))
    assert link.enabled is False and link.bound is False
    payload = {
        "unique_id": "sendspin_abc123_bluetooth_connected",
        "state_topic": "sendspin/abc123/state",
        "command_topic": "sendspin/abc123/cmd/reconnect",
        "device": {"connections": [["bluetooth", "AA:BB:CC:DD:EE:FF"]]},
    }
    parsed = link.parse_discovery(payload)
    assert parsed == ("abc123", "sendspin/abc123/state", "sendspin/abc123/cmd")
    assert link.bind(*parsed) is True
    assert link.enabled is True and link.bound is True
    assert link.player_id == "abc123"
    assert link.state_topic == "sendspin/abc123/state"
    assert link.command_topic("set_standby") == "sendspin/abc123/cmd/set_standby"
    # Binding twice is a no-op.
    assert link.bind(*parsed) is False

    link2 = SendspinLink(SendspinConfig(enabled=True, auto_detect=True))

    async def later():
        await asyncio.sleep(0.01)
        link2.bind("other", "sendspin/other/state")

    task = asyncio.create_task(later())
    assert await link2.wait_bound(0.5) is True
    await task
    assert link2.player_id == "other"


@pytest.mark.asyncio
async def test_mqtt_auto_detects_sendspin_player_for_soundbar_mac(tmp_path: Path):
    from types import SimpleNamespace

    cfg = make_config(tmp_path)
    cfg = cfg.__class__(
        **{
            **{f: getattr(cfg, f) for f in cfg.__dataclass_fields__},
            "sendspin": SendspinConfig(enabled=True, auto_detect=True),
        }
    )
    fake = _FakeCommandCoordinator()
    link = SendspinLink(cfg.sendspin)
    service = MqttService(cfg, fake, link)  # type: ignore[arg-type]
    client = _FakeMqttClient()
    service._client = client
    service._connected = True
    await service._on_connect(client)
    assert link.bound is False
    assert ("homeassistant/+/+/config", 1) in client.subscribed
    # Discovery for another speaker is ignored.
    other = {
        "unique_id": "sendspin_other_bluetooth_connected",
        "state_topic": "sendspin/other/state",
        "device": {"connections": [["bluetooth", "11:22:33:44:55:66"]]},
    }
    await service._handle_message(
        SimpleNamespace(
            topic="homeassistant/binary_sensor/sendspin_other_bluetooth_connected/config",
            payload=json.dumps(other).encode(),
        )
    )
    assert link.bound is False
    # Discovery for our soundbar MAC binds the player and subscribes to its state.
    mine = {
        "unique_id": "sendspin_player123_bluetooth_connected",
        "state_topic": "sendspin/player123/state",
        "command_topic": "sendspin/player123/cmd/reconnect",
        "device": {"connections": [["bluetooth", "aa:bb:cc:dd:ee:ff"]]},
    }
    await service._handle_message(
        SimpleNamespace(
            topic="homeassistant/binary_sensor/sendspin_player123_bluetooth_connected/config",
            payload=json.dumps(mine).encode(),
        )
    )
    assert link.bound is True and link.player_id == "player123"
    assert ("sendspin/player123/state", 1) in client.subscribed
    # State updates now reach the coordinator.
    state = {"bluetooth_connected": True, "audio_streaming": False, "rssi_dbm": -55}
    await service._handle_message(SimpleNamespace(topic="sendspin/player123/state", payload=json.dumps(state).encode()))
    assert any(call[0] == "on_sendspin_state" for call in fake.calls)
