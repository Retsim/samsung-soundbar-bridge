"""Read-only checks for the local Bluetooth adapter (dongle) availability.

The bridge never powers, resets or configures the adapter.  It only asks
BlueZ whether the configured controller still exists and is powered, so a
dongle/VirtualHere outage is not mistaken for the user switching the soundbar
off.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

logger = logging.getLogger(__name__)

ADAPTER_INTERFACE = "org.bluez.Adapter1"


def _unwrap(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


def _find_adapter(objects: dict[str, Any], adapter: str) -> dict[str, Any] | None:
    wanted = adapter.strip()
    for path, interfaces in objects.items():
        if not isinstance(interfaces, dict):
            continue
        props = interfaces.get(ADAPTER_INTERFACE)
        if not isinstance(props, dict):
            continue
        if wanted.startswith("/"):
            if path == wanted:
                return props
            continue
        if ":" in wanted:
            if str(_unwrap(props.get("Address")) or "").upper() == wanted.upper():
                return props
        elif path == f"/org/bluez/{wanted}" or path.lower().endswith(f"/{wanted.lower()}"):
            return props
    return None


class AdapterProbe(Protocol):
    """Returns True only when the local Bluetooth adapter is present and powered."""

    async def available(self) -> bool: ...


class BlueZAdapterProbe:
    """Read-only BlueZ ObjectManager probe for one adapter (default ``hci0``)."""

    def __init__(self, adapter: str = "hci0", *, timeout: float = 1.5) -> None:
        self.adapter = adapter
        self.timeout = timeout

    async def available(self) -> bool:
        try:
            async with asyncio.timeout(self.timeout):
                return await self._read()
        except Exception as exc:
            # Fail safe: if we cannot prove the adapter is gone, keep the
            # conservative manual-takeover behaviour instead of auto-waking.
            logger.debug("Bluetooth adapter probe failed (%s); treating adapter as present", type(exc).__name__)
            return True

    async def _read(self) -> bool:
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus

        bus = MessageBus(bus_type=BusType.SYSTEM)
        await bus.connect()
        try:
            introspection = await bus.introspect("org.bluez", "/")
            proxy = bus.get_proxy_object("org.bluez", "/", introspection)
            manager = proxy.get_interface("org.freedesktop.DBus.ObjectManager")
            objects = await manager.call_get_managed_objects()  # type: ignore[no-any-return]
        finally:
            bus.disconnect()
        props = _find_adapter(objects or {}, self.adapter)
        if props is None:
            return False
        return bool(_unwrap(props.get("Powered", False)))


class AlwaysAvailableProbe:
    """Fallback probe when adapter monitoring is explicitly disabled."""

    async def available(self) -> bool:
        return True


__all__ = ["AdapterProbe", "AlwaysAvailableProbe", "BlueZAdapterProbe"]
