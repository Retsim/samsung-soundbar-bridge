from __future__ import annotations

import json
import time
from pathlib import Path

from samsung_soundbar_bridge.__main__ import main


def test_check_config_and_dump_discovery(capsys, tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        """
[app]
node_id = "soundbar"
name = "Soundbar Salon"
[bluetooth]
mac = "AA:BB:CC:DD:EE:FF"
[sendspin]
enabled = false
[music_assistant]
enabled = false
""",
        encoding="utf-8",
    )
    assert main(["--config", str(cfg), "--check-config"]) == 0
    assert "Configuration OK" in capsys.readouterr().out
    assert main(["--config", str(cfg), "--dump-discovery"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and len(data) > 10
    assert data[0]["topic"].startswith("homeassistant/select/samsung_soundbar_soundbar/")
    assert "payload" in data[0]


def test_check_config_failure(capsys, tmp_path: Path):
    cfg = tmp_path / "bad.toml"
    cfg.write_text('[bluetooth]\nmac = "bad"\n[sendspin]\nenabled = false\n', encoding="utf-8")
    assert main(["--config", str(cfg), "--check-config"]) == 2
    assert "invalid bluetooth.mac" in capsys.readouterr().err
    assert main(["--config", str(tmp_path / "missing.toml"), "--check-config"]) == 2


def test_healthcheck(tmp_path: Path):
    hb = tmp_path / "heartbeat"
    hb.write_text(str(int(time.time())), encoding="ascii")
    assert main(["--healthcheck", str(hb)]) == 0
    hb.write_text(str(int(time.time()) - 60), encoding="ascii")
    assert main(["--healthcheck", str(hb)]) == 1
    assert main(["--healthcheck", str(tmp_path / "missing")]) == 1


def test_example_config_is_valid():
    example = Path(__file__).resolve().parent.parent / "examples" / "config.toml"
    assert main(["--config", str(example), "--check-config"]) == 0
