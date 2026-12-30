"""Bluetooth RFCOMM/SPP transport abstraction and Linux implementation.

Only the standard Linux kernel RFCOMM socket is used; BlueZ on the host owns
pairing, the ACL link and A2DP.  No bluetoothd is started and no adapter is
reset from this process.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

from .protocol import Frame, FrameParser

logger = logging.getLogger(__name__)

RADIO_ERRNOS = frozenset(
    {
        errno.ETIMEDOUT,
        errno.EHOSTUNREACH,
        errno.ENETUNREACH,
        errno.EHOSTDOWN,
        errno.ENETDOWN,
        errno.ECONNABORTED,
    }
)


class TransportError(OSError):
    """Raised when the RFCOMM transport cannot be opened or fails."""

    def __init__(self, message: str, *, cause: str = "unknown", last_error: BaseException | None = None) -> None:
        super().__init__(message)
        self.cause = cause
        self.last_error = last_error


def classify_transport_error(exc: BaseException | None) -> str:
    """Classify an RFCOMM failure as ``radio``, ``manual`` or ``unknown``.

    EOF and a plain reset are deliberately *unknown*: the bar may have been
    switched off manually, changed source, or lost radio.  Only clear network
    error codes are treated as radio incidents.
    """

    if isinstance(exc, TransportError):
        return exc.cause
    if isinstance(exc, OSError) and exc.errno in RADIO_ERRNOS:
        return "radio"
    return "unknown"


class SppTransport(Protocol):
    """Byte-stream transport used by the async Samsung driver."""

    async def connect(self) -> None: ...

    async def read(self) -> bytes: ...

    async def write(self, data: bytes) -> None: ...

    async def close(self) -> None: ...


class LinuxRFCOMMTransport:
    """Linux kernel RFCOMM client socket with channel fallback.

    The Android application first asks for the SPP UUID and falls back to
    channels 1 then 2.  Python's standard library cannot do an SDP query, so
    the configured channel list (default ``[1, 2]``) is tried in order.
    """

    def __init__(
        self,
        mac: str,
        channels: tuple[int, ...] = (1, 2),
        *,
        connect_timeout: float = 10.0,
        poll_interval: float = 0.0,
    ) -> None:
        self.mac = mac.upper()
        self.channels = channels
        self.connect_timeout = connect_timeout
        self.poll_interval = poll_interval
        self._sock: socket.socket | None = None
        self.channel: int | None = None
        self.last_error: BaseException | None = None

    async def connect(self) -> None:
        if self._sock is not None:
            return
        if not hasattr(socket, "AF_BLUETOOTH") or not hasattr(socket, "BTPROTO_RFCOMM"):
            raise TransportError(
                "Python was built without AF_BLUETOOTH/BTPROTO_RFCOMM support",
                cause="unknown",
            )
        attempts: list[str] = []
        last_exc: BaseException | None = None
        for channel in self.channels:
            sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            try:
                sock.settimeout(self.connect_timeout)
                await asyncio.to_thread(sock.connect, (self.mac, int(channel)))
                sock.setblocking(False)
            except OSError as exc:
                last_exc = exc
                attempts.append(f"channel {channel}: {exc}")
                try:
                    sock.close()
                except OSError:
                    pass
                continue
            self._sock = sock
            self.channel = int(channel)
            self.last_error = None
            logger.info("RFCOMM SPP connected to %s on channel %s", self.mac, channel)
            return
        self.last_error = last_exc
        cause = classify_transport_error(last_exc)
        message = f"Unable to connect RFCOMM SPP to {self.mac}: " + "; ".join(attempts)
        logger.error(message)
        raise TransportError(message, cause=cause, last_error=last_exc)

    async def read(self) -> bytes:
        sock = self._sock
        if sock is None:
            raise TransportError("SPP socket is not connected", cause="unknown")
        loop = asyncio.get_running_loop()
        try:
            data = await loop.sock_recv(sock, 4096)
        except OSError as exc:
            cause = classify_transport_error(exc)
            raise TransportError(f"SPP read failed: {exc}", cause=cause, last_error=exc) from exc
        if not data:
            # EOF: the remote side closed the RFCOMM connection.  We cannot tell
            # a manual power-off from a radio loss here; caller classifies it.
            raise TransportError("SPP connection closed by remote device (EOF)", cause="unknown")
        return data

    async def write(self, data: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise TransportError("SPP socket is not connected", cause="unknown")
        loop = asyncio.get_running_loop()
        try:
            await loop.sock_sendall(sock, data)
        except OSError as exc:
            cause = classify_transport_error(exc)
            raise TransportError(f"SPP write failed: {exc}", cause=cause, last_error=exc) from exc

    async def close(self) -> None:
        sock, self._sock = self._sock, None
        self.channel = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


@asynccontextmanager
async def open_transport(transport: SppTransport) -> AsyncIterator[SppTransport]:
    await transport.connect()
    try:
        yield transport
    finally:
        await transport.close()


class FrameReader:
    """Adapt an :class:`SppTransport` read loop to parsed protocol frames."""

    def __init__(self, transport: SppTransport) -> None:
        self._transport = transport
        self._parser = FrameParser()

    def reset(self) -> None:
        self._parser.reset()

    async def read_frames(self) -> list[Frame]:
        data = await self._transport.read()
        return self._parser.feed(data)


__all__ = [
    "FrameReader",
    "LinuxRFCOMMTransport",
    "SppTransport",
    "TransportError",
    "classify_transport_error",
    "open_transport",
]
