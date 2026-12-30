"""Async Samsung SPP driver: framing, command dispatch and response correlation."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from . import protocol as p
from .transport import FrameReader, SppTransport, TransportError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=p.ResponseEvent)
EventCallback = Callable[[p.ResponseEvent], Awaitable[None] | None]
DisconnectCallback = Callable[[str, str], Awaitable[None] | None]


class DriverError(RuntimeError):
    """Driver-level failure."""


class DriverNotConnected(DriverError):
    """No SPP link is currently available."""


class DriverTimeout(DriverError):
    """A command response was not received before the timeout."""


@dataclass(slots=True)
class _Waiter:
    event_type: type
    future: asyncio.Future[Any]
    predicate: Callable[[Any], bool] | None = None


class SoundbarDriver:
    """Manages one RFCOMM SPP connection to a Samsung soundbar."""

    def __init__(
        self,
        transport: SppTransport,
        *,
        command_timeout: float = 4.0,
        query_timeout: float = 3.0,
        on_event: EventCallback | None = None,
        on_disconnect: DisconnectCallback | None = None,
    ) -> None:
        self.transport = transport
        self.command_timeout = command_timeout
        self.query_timeout = query_timeout
        self.on_event = on_event
        self.on_disconnect = on_disconnect
        self._reader = FrameReader(transport)
        self._read_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._waiters: list[_Waiter] = []
        self._connected = False
        self._closing = False
        self.last_disconnect_cause: str | None = None
        self.last_disconnect_message: str | None = None

    @property
    def connected(self) -> bool:
        return self._connected and self._read_task is not None and not self._read_task.done()

    async def connect(self) -> None:
        """Open the transport and start the read loop."""

        if self.connected:
            return
        self._closing = False
        self._reader.reset()
        await self.transport.connect()
        self._connected = True
        self.last_disconnect_cause = None
        self.last_disconnect_message = None
        self._read_task = asyncio.create_task(self._read_loop(), name="samsung-spp-reader")
        logger.info("Samsung SPP driver connected")

    async def disconnect(self) -> None:
        """Close the SPP link without invoking the unexpected-disconnect callback."""

        self._closing = True
        self._connected = False
        task, self._read_task = self._read_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        await self.transport.close()
        self._fail_waiters(DriverNotConnected("SPP link closed"))
        logger.info("Samsung SPP driver disconnected")

    async def _read_loop(self) -> None:
        cause = "unknown"
        message = "SPP connection lost"
        try:
            while True:
                frames = await self._reader.read_frames()
                for frame in frames:
                    logger.debug("RX %s", frame.hex())
                    event = p.decode_response(frame)
                    if event is None:
                        logger.debug("RX unrecognised or malformed frame: %s", frame.hex())
                        continue
                    self._resolve_waiters(event)
                    await self._emit_event(event)
        except asyncio.CancelledError:
            raise
        except TransportError as exc:
            cause = exc.cause
            message = str(exc)
            logger.info("SPP read loop ended: %s (cause=%s)", exc, cause)
        except Exception as exc:  # defensive: never leave the driver silently dead
            cause = "unknown"
            message = f"unexpected SPP reader error: {exc!r}"
            logger.exception("Unexpected error in Samsung SPP reader")
        finally:
            was_connected = self._connected
            self._connected = False
            self._read_task = None
            with contextlib.suppress(Exception):
                await self.transport.close()
            self._fail_waiters(DriverNotConnected(message))
            if was_connected and not self._closing:
                self.last_disconnect_cause = cause
                self.last_disconnect_message = message
                try:
                    result = self.on_disconnect(cause, message) if self.on_disconnect else None
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    logger.exception("on_disconnect callback failed")
            elif was_connected:
                logger.debug("SPP link closed cleanly (driver disconnect requested)")

    async def _emit_event(self, event: p.ResponseEvent) -> None:
        callback = self.on_event
        if callback is None:
            return
        try:
            result = callback(event)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("Event callback failed for %r", event)

    # -- waiters -----------------------------------------------------------

    async def wait_for(
        self,
        event_type: type[T],
        *,
        timeout: float | None = None,
        predicate: Callable[[T], bool] | None = None,
    ) -> T:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        waiter = _Waiter(event_type=event_type, future=future, predicate=predicate)
        self._waiters.append(waiter)
        try:
            return await asyncio.wait_for(future, self.query_timeout if timeout is None else timeout)
        finally:
            try:
                self._waiters.remove(waiter)
            except ValueError:
                pass

    def _resolve_waiters(self, event: p.ResponseEvent) -> None:
        for waiter in list(self._waiters):
            if not isinstance(event, waiter.event_type):
                continue
            if waiter.predicate is not None:
                try:
                    if not waiter.predicate(event):
                        continue
                except Exception:
                    logger.exception("Waiter predicate failed")
                    continue
            if not waiter.future.done():
                waiter.future.set_result(event)
            try:
                self._waiters.remove(waiter)
            except ValueError:
                pass

    def _fail_waiters(self, exc: BaseException) -> None:
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.future.done():
                waiter.future.set_exception(exc)

    # -- raw send ----------------------------------------------------------

    async def send_raw(self, data: bytes, *, timeout: float | None = None) -> None:
        if not self.connected:
            raise DriverNotConnected("SPP link is not connected")
        async with asyncio.timeout(self.command_timeout if timeout is None else timeout):
            async with self._write_lock:
                logger.debug("TX %s", data.hex(" ").upper())
                try:
                    await self.transport.write(data)
                except TransportError as exc:
                    raise DriverNotConnected(str(exc)) from exc

    async def _request(
        self,
        event_type: type[T],
        data: bytes,
        *,
        timeout: float | None = None,
        predicate: Callable[[T], bool] | None = None,
    ) -> T:
        waiter_task = asyncio.create_task(
            self.wait_for(event_type, timeout=timeout, predicate=predicate),
            name=f"wait-{event_type.__name__}",
        )
        # Let the waiter register before the bytes go out.
        await asyncio.sleep(0)
        try:
            await self.send_raw(data, timeout=timeout)
            return await waiter_task
        except BaseException:
            waiter_task.cancel()
            try:
                await waiter_task
            except (asyncio.CancelledError, Exception):
                pass
            raise

    # -- high level requests ----------------------------------------------

    async def app_start(self, *, timeout: float | None = None) -> p.SystemInfo:
        return await self._request(p.SystemInfo, p.cmd_app_start(), timeout=timeout or self.query_timeout * 2)

    async def switch_source(
        self,
        source: int | p.Source,
        extra: int | None = None,
        *,
        timeout: float | None = None,
    ) -> p.SourceChanged:
        """Select a source and wait for the bar's confirmation.

        Returns the actual reported source (which may differ if the bar refused
        or normalised the request).
        """

        return await self._request(
            p.SourceChanged,
            p.cmd_switch_source(source, extra),
            timeout=timeout or self.command_timeout,
        )

    async def source_next(self, *, timeout: float | None = None) -> p.SourceChanged:
        return await self._request(p.SourceChanged, p.cmd_source_next(), timeout=timeout or self.command_timeout)

    async def query_source(self, *, timeout: float | None = None) -> p.SourceChanged:
        return await self._request(p.SourceChanged, p.cmd_get_source(), timeout=timeout or self.query_timeout)

    async def query_volume(self) -> p.VolumeReported:
        return await self._request(p.VolumeReported, p.cmd_query_volume(), timeout=self.query_timeout)

    async def query_mute(self) -> p.MuteReported:
        return await self._request(p.MuteReported, p.cmd_query_mute(), timeout=self.query_timeout)

    async def query_bt_power(self) -> p.BtPowerReported:
        return await self._request(p.BtPowerReported, p.cmd_query_bt_power(), timeout=self.query_timeout)

    async def query_repeat(self) -> p.RepeatReported:
        return await self._request(p.RepeatReported, p.cmd_query_repeat(), timeout=self.query_timeout)

    # Commands without a dedicated acknowledgement -------------------------

    async def power_off(self) -> None:
        await self.send_raw(p.cmd_power_off())

    async def volume_up(self) -> None:
        await self.send_raw(p.cmd_volume_up())

    async def volume_down(self) -> None:
        await self.send_raw(p.cmd_volume_down())

    async def mute_toggle(self) -> None:
        await self.send_raw(p.cmd_mute_toggle())

    async def play_pause(self) -> None:
        await self.send_raw(p.cmd_play_pause())

    async def stop(self) -> None:
        await self.send_raw(p.cmd_stop())

    async def next_track(self) -> None:
        await self.send_raw(p.cmd_next())

    async def previous_track(self) -> None:
        await self.send_raw(p.cmd_previous())

    async def repeat_toggle(self) -> None:
        await self.send_raw(p.cmd_repeat_toggle())

    async def set_bt_power(self, on: bool) -> None:
        await self.send_raw(p.cmd_bt_power(on))


__all__ = [
    "DriverError",
    "DriverNotConnected",
    "DriverTimeout",
    "SoundbarDriver",
]
