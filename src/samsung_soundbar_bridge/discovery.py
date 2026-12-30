"""Zero-config discovery helpers (host BlueZ via D-Bus).

* Soundbar MAC: look up paired ``org.bluez.Device1`` objects and pick the
  Samsung soundbar by name hint / model.  An explicit ``bluetooth.mac`` in the
  config always wins.
* Sendspin player ID: discovered over MQTT from Sendspin Bluetooth Bridge's
  retained Home Assistant discovery payload (see ``integrations/sendspin.py``
  and ``mqtt.py``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .config import Config

logger = logging.getLogger(__name__)


class DiscoveryError(RuntimeError):
    """A required device could not be discovered automatically."""


def _unwrap(value: Any) -> Any:
    """Unwrap dbus-fast Variant objects (and tolerate plain Python values in tests)."""

    return (
        value.value
        if hasattr(value, "value") and not isinstance(value, (dict, list, str, bytes, int, float, bool))
        else value
    )


@dataclass(frozen=True, slots=True)
class SoundbarCandidate:
    mac: str
    name: str
    alias: str = ""
    connected: bool = False
    paired: bool = True
    path: str = ""
    score: int = 0

    @property
    def label(self) -> str:
        return self.alias or self.name or self.mac


@dataclass(slots=True)
class SoundbarDetection:
    mac: str | None = None
    candidates: list[SoundbarCandidate] = field(default_factory=list)
    reason: str = ""


def select_soundbar_from_objects(
    objects: dict[str, Any],
    *,
    model: str = "HW-K450",
    name_hint: str = "Soundbar",
    mac_hint: str = "",
) -> SoundbarDetection:
    """Pure selection logic over BlueZ ``GetManagedObjects`` output."""

    model_l = model.lower()
    hint_l = name_hint.lower()
    mac_l = mac_hint.upper()
    candidates: list[SoundbarCandidate] = []

    for path, interfaces in (objects or {}).items():
        if not isinstance(interfaces, dict):
            continue
        dev = interfaces.get("org.bluez.Device1")
        if not isinstance(dev, dict):
            continue
        address = str(_unwrap(dev.get("Address", "")) or "").upper()
        if not address:
            continue
        paired = bool(_unwrap(dev.get("Paired", False)))
        # Only paired devices are connecting candidates; unpaired entries are noise.
        if not paired:
            continue
        name = str(_unwrap(dev.get("Name", "")) or "")
        alias = str(_unwrap(dev.get("Alias", "")) or "")
        connected = bool(_unwrap(dev.get("Connected", False)))
        names = f"{name} {alias}".lower()
        score = 0
        if address == mac_l:
            score += 100
        if model_l and model_l in names:
            score += 8
        if hint_l and hint_l in names:
            score += 4
        if "samsung" in names:
            score += 2
        if "[samsung]" in names or "[av]" in names:
            score += 2
        if any(tag in names for tag in ("hw-k", "hw-j", "hw-m", "hw-n", "hw-r", "hw-q")):
            score += 2
        if connected:
            score += 1
        if score <= 0:
            # Paired device with no matching name is only selected by explicit MAC (handled above).
            continue
        candidates.append(
            SoundbarCandidate(
                mac=address,
                name=name,
                alias=alias,
                connected=connected,
                paired=paired,
                path=str(path),
                score=score,
            )
        )

    if not candidates:
        return SoundbarDetection(
            candidates=[],
            reason=(
                "No paired Samsung soundbar found in BlueZ. Pair it on the host first "
                "(bluetoothctl), or set [bluetooth] mac explicitly."
            ),
        )

    candidates.sort(key=lambda c: (c.score, c.connected, c.name), reverse=True)
    best = candidates[0]
    if len(candidates) > 1 and candidates[1].score == best.score and best.mac != mac_l:
        listed = ", ".join(f"{c.label} ({c.mac})" for c in candidates)
        return SoundbarDetection(
            candidates=candidates,
            reason=f"Several paired soundbars match ({listed}); set [bluetooth] mac explicitly.",
        )
    return SoundbarDetection(mac=best.mac, candidates=candidates, reason=f"Selected {best.label} ({best.mac})")


async def _read_bluez_managed_objects() -> dict[str, Any]:
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    bus = MessageBus(bus_type=BusType.SYSTEM)
    await bus.connect()
    try:
        introspection = await bus.introspect("org.bluez", "/")
        proxy = bus.get_proxy_object("org.bluez", "/", introspection)
        manager = proxy.get_interface("org.freedesktop.DBus.ObjectManager")
        return await manager.call_get_managed_objects()  # type: ignore[no-any-return]
    finally:
        bus.disconnect()


async def detect_soundbar_mac(config: Config) -> str:
    """Return the configured MAC or auto-detect the paired Samsung soundbar."""

    if config.bluetooth.mac:
        return config.bluetooth.mac
    if not config.bluetooth.auto_detect:
        raise DiscoveryError("bluetooth.mac is empty and bluetooth.auto_detect is disabled")
    try:
        objects = await _read_bluez_managed_objects()
    except Exception as exc:
        raise DiscoveryError(
            "Unable to read paired Bluetooth devices from the host BlueZ over D-Bus "
            f"({type(exc).__name__}: {exc}). Mount /run/dbus/system_bus_socket or set [bluetooth] mac."
        ) from exc
    result = select_soundbar_from_objects(
        objects,
        model=config.app.model,
        name_hint=config.bluetooth.name_hint,
    )
    if not result.mac:
        raise DiscoveryError(result.reason)
    logger.info("Bluetooth auto-detection: %s", result.reason)
    return result.mac


__all__ = [
    "DiscoveryError",
    "SoundbarCandidate",
    "SoundbarDetection",
    "detect_soundbar_mac",
    "select_soundbar_from_objects",
]
