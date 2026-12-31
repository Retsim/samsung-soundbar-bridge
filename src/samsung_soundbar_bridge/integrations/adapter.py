"""Read-only checks for the local Bluetooth adapter (dongle) availability.

The bridge never powers, resets or configures the adapter.  It only checks
whether the configured controller still exists in sysfs, so a USB
dongle/VirtualHere outage is not mistaken for the user switching the
soundbar off.  Docker already mounts /sys read-only in standard containers.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)

SYSFS_BLUETOOTH = Path("/sys/class/bluetooth")


class AdapterProbe(Protocol):
    """Returns True only when the local Bluetooth adapter is present."""

    async def available(self) -> bool: ...


class SysfsAdapterProbe:
    """Check that the configured controller (``hci0`` or MAC) exists in sysfs."""

    def __init__(self, adapter: str = "hci0", *, root: Path = SYSFS_BLUETOOTH) -> None:
        self.adapter = adapter.strip()
        self.root = root

    async def available(self) -> bool:
        try:
            return self._present()
        except Exception as exc:
            # Fail safe: if we cannot prove the adapter is gone, keep the
            # conservative manual-takeover behaviour instead of auto-waking.
            logger.debug("Bluetooth adapter check failed (%s); treating adapter as present", type(exc).__name__)
            return True

    def _present(self) -> bool:
        if not self.adapter:
            return True
        if not self.root.exists():
            # Not Linux sysfs (e.g. unit tests on another host): unknown -> present.
            return True
        wanted = self.adapter
        if ":" in wanted:
            wanted = wanted.upper()
            for entry in self.root.iterdir():
                address = entry / "address"
                try:
                    if address.read_text().strip().upper() == wanted:
                        return True
                except OSError:
                    continue
            return False
        return (self.root / wanted).exists()


class AlwaysAvailableProbe:
    """Fallback probe when adapter monitoring is explicitly disabled."""

    async def available(self) -> bool:
        return True


__all__ = ["AdapterProbe", "AlwaysAvailableProbe", "SysfsAdapterProbe"]
