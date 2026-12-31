from __future__ import annotations

from pathlib import Path

import pytest

from samsung_soundbar_bridge.integrations.adapter import SysfsAdapterProbe


@pytest.mark.asyncio
async def test_sysfs_probe_detects_present_and_missing_adapter(tmp_path: Path):
    root = tmp_path / "bluetooth"
    root.mkdir()
    probe = SysfsAdapterProbe("hci0", root=root)
    assert await probe.available() is False
    (root / "hci0").mkdir()
    assert await probe.available() is True
    (root / "hci0").rmdir()
    assert await probe.available() is False


@pytest.mark.asyncio
async def test_sysfs_probe_matches_adapter_by_mac(tmp_path: Path):
    root = tmp_path / "bluetooth"
    hci = root / "hci0"
    hci.mkdir(parents=True)
    (hci / "address").write_text("11:22:33:44:55:66\n")
    probe = SysfsAdapterProbe("11:22:33:44:55:66", root=root)
    assert await probe.available() is True


@pytest.mark.asyncio
async def test_sysfs_probe_fails_safe_when_sysfs_absent(tmp_path: Path):
    probe = SysfsAdapterProbe("hci0", root=tmp_path / "does-not-exist")
    assert await probe.available() is True
