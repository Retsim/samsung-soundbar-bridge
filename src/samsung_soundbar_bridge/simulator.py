"""In-memory HW-K450 simulator used by unit tests and offline demos.

It implements enough of the SPP protocol (sources, queries, power-off, mute,
volume, BT Power) to exercise the driver, coordinator and MQTT discovery
without any Bluetooth hardware.
"""

from __future__ import annotations

import asyncio
import contextlib

from . import protocol as p
from .transport import TransportError

MODEL_NAME = "HW-K450"


class SimulatedSoundbarTransport:
    """Async SPP transport backed by an in-memory simulated soundbar."""

    def __init__(self, *, model_name: str = MODEL_NAME, source: p.Source = p.Source.DIN) -> None:
        self.model_name = model_name
        self.source = p.Source(source)
        self.volume = 20
        self.volume_max = 50
        self.muted = False
        self.bt_power = True
        self.repeat_raw = 7
        self.power_on = True
        self._read_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._connected = False
        self._closed_event = asyncio.Event()
        self._drop_cause = "unknown"
        self.tx_frames: list[bytes] = []
        self.connect_calls = 0
        self.fail_next_connect: bool = False
        self.fail_connect_until: int = 0
        self.response_delay = 0.0

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        self.connect_calls += 1
        if self.fail_next_connect or self.fail_connect_until > 0:
            self.fail_next_connect = False
            if self.fail_connect_until > 0:
                self.fail_connect_until -= 1
            raise TransportError("simulated connection refused", cause="radio")
        self._connected = True
        self.power_on = True
        self._drop_cause = "unknown"
        self._closed_event.clear()
        # drain stale input
        while not self._read_queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._read_queue.get_nowait()

    async def read(self) -> bytes:
        # Wait for either a queued response or a simulated link loss.
        while True:
            if not self._read_queue.empty():
                return await self._read_queue.get()
            if not self._connected or self._closed_event.is_set():
                raise TransportError("simulated connection lost", cause=self._drop_cause)
            get_task = asyncio.create_task(self._read_queue.get())
            close_task = asyncio.create_task(self._closed_event.wait())
            done, pending = await asyncio.wait({get_task, close_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            for task in pending:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if get_task in done and not get_task.cancelled():
                return get_task.result()
            if close_task in done and self._closed_event.is_set():
                raise TransportError("simulated connection lost", cause=self._drop_cause)

    async def write(self, data: bytes) -> None:
        if not self._connected:
            raise TransportError("simulated link is closed", cause="unknown")
        self.tx_frames.append(bytes(data))
        parser = p.FrameParser()
        for frame in parser.feed(data):
            self._handle_frame(frame)

    def _reply(self, group: int, opcode: int, data: bytes = b"", *, delay: float | None = None) -> None:
        raw = p.encode_frame(group, opcode, data)

        async def _send() -> None:
            wait = self.response_delay if delay is None else delay
            if wait:
                await asyncio.sleep(wait)
            if self._connected:
                await self._read_queue.put(raw)

        asyncio.create_task(_send())

    def _handle_frame(self, frame: p.Frame) -> None:
        g, o, d = frame.group, frame.opcode, frame.data
        if g == p.GROUP_SYSTEM and o == p.OP_APP and d[:1] == b"\x01":
            model = self.model_name.encode("utf-8")
            payload = b"\x00\x00\x00" + b"\x01" + model
            self._reply(p.GROUP_SYSTEM, p.OP_SYSTEM_INFO, payload)
            return
        if g == p.GROUP_REMOTE and o == p.OP_SWITCH_SOURCE:
            if len(d) == 1:
                self.source = p.Source(d[0])
                self._reply(p.GROUP_REMOTE, p.OP_SWITCH_SOURCE, bytes([d[0]]))
            elif len(d) >= 2 and d[0] == 0x90:
                order = [p.Source.DIN, p.Source.MOBILE, p.Source.AUX, p.Source.HDMI, p.Source.USB]
                try:
                    idx = order.index(self.source)
                    self.source = order[(idx + 1) % len(order)]
                except ValueError:
                    self.source = p.Source.DIN
                self._reply(p.GROUP_REMOTE, p.OP_SWITCH_SOURCE, bytes([int(self.source), 0]))
            elif len(d) >= 2 and d[0] == 0xA0:
                self._reply(p.GROUP_REMOTE, p.OP_SWITCH_SOURCE, bytes([int(self.source)]))
            elif len(d) >= 2:
                # tuner / generic two-argument form
                if d[0] == int(p.Source.TUNER):
                    self.source = p.Source.TUNER
                    self._reply(p.GROUP_REMOTE, p.OP_SWITCH_SOURCE, bytes([d[0], d[1]]))
                else:
                    self.source = p.Source(d[0])
                    self._reply(p.GROUP_REMOTE, p.OP_SWITCH_SOURCE, bytes([d[0], d[1]]))
            return
        if g == p.GROUP_REMOTE and o == p.OP_VOLUME:
            if len(d) == 1 and d[0] == 0:
                self._reply(p.GROUP_REMOTE, p.OP_VOLUME, bytes([0, self.volume, self.volume_max]))
            elif len(d) >= 2 and d[0] == 0x01:
                self.volume = max(0, min(self.volume_max, self.volume + (1 if d[1] else -1)))
            return
        if g == p.GROUP_REMOTE and o == p.OP_MUTE:
            if len(d) == 1 and d[0] == 0:
                self.muted = not self.muted
            elif len(d) >= 2 and d[0] == 0x10:
                self._reply(p.GROUP_REMOTE, p.OP_MUTE, bytes([0, 1 if self.muted else 0]))
            return
        if g == p.GROUP_REMOTE and o == p.OP_REPEAT:
            if len(d) >= 2 and d[0] == 0x10:
                self._reply(p.GROUP_REMOTE, p.OP_REPEAT, bytes([self.repeat_raw]))
            elif len(d) == 1:
                self.repeat_raw = d[0]
            elif len(d) >= 2 and d[0] == 0x00 and d[1] == 0:
                self.repeat_raw = {7: 9, 9: 1, 1: 3, 3: 4, 4: 7}.get(self.repeat_raw, 7)
            return
        if g == p.GROUP_SYSTEM and o == p.OP_BT_POWER:
            if len(d) >= 2 and d[0] == 0x10:
                self._reply(p.GROUP_SYSTEM, p.OP_BT_POWER, bytes([0, 1 if self.bt_power else 0]))
            elif len(d) >= 2 and d[0] == 0x00:
                self.bt_power = bool(d[1])
            return
        if g == p.GROUP_REMOTE and o == p.OP_POWER:
            self.power_on = False
            # Real bar emits 08/01/00 and drops the link; signal both.
            self._reply(p.GROUP_SYSTEM, p.OP_APP, b"\x00", delay=0.02)
            asyncio.create_task(self._drop_after(0.05))
            return
        if g == p.GROUP_REMOTE and o in (p.OP_NEXT, p.OP_PREV) and d[:1] == b"\x00":
            self._reply(p.GROUP_REMOTE, o, b"\x00")
            return

    async def _drop_after(self, delay: float) -> None:
        await asyncio.sleep(delay)
        self.drop()

    def emit_source_external(self, source: int | p.Source) -> None:
        """Simulate a remote-control source change on the bar itself."""

        self.source = p.Source(int(source))
        self._reply(p.GROUP_REMOTE, p.OP_SWITCH_SOURCE, bytes([int(source)]), delay=0)

    def emit_power_off_notice(self) -> None:
        self.power_on = False
        self._reply(p.GROUP_SYSTEM, p.OP_APP, b"\x00", delay=0)

    def drop(self, *, cause: str = "unknown") -> None:
        """Close the simulated link; the next read raises a TransportError."""

        self._drop_cause = cause
        self._connected = False
        self._closed_event.set()

    async def close(self) -> None:
        self._connected = False
        self._closed_event.set()
        self._closed_event = asyncio.Event()

    # convenience for tests
    def frames(self) -> list[p.Frame]:
        parser = p.FrameParser()
        out: list[p.Frame] = []
        pending = bytearray()
        for raw in self.tx_frames:
            pending.extend(raw)
            out.extend(parser.feed(pending))
            pending.clear()
        return out


__all__ = ["MODEL_NAME", "SimulatedSoundbarTransport"]
