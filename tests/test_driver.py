from __future__ import annotations

import asyncio

import pytest
from conftest import wait_until

from samsung_soundbar_bridge import protocol as p
from samsung_soundbar_bridge.driver import DriverNotConnected, SoundbarDriver
from samsung_soundbar_bridge.simulator import SimulatedSoundbarTransport
from samsung_soundbar_bridge.transport import TransportError


async def _driver(transport: SimulatedSoundbarTransport | None = None, **kwargs):
    transport = transport or SimulatedSoundbarTransport()
    events: list[p.ResponseEvent] = []
    disconnects: list[tuple[str, str]] = []

    async def on_event(event: p.ResponseEvent) -> None:
        events.append(event)

    async def on_disconnect(cause: str, message: str) -> None:
        disconnects.append((cause, message))

    driver = SoundbarDriver(
        transport,
        command_timeout=0.5,
        query_timeout=0.3,
        on_event=on_event,
        on_disconnect=on_disconnect,
        **kwargs,
    )
    return driver, transport, events, disconnects


@pytest.mark.asyncio
async def test_connect_identify_and_queries():
    driver, transport, events, _ = await _driver()
    await driver.connect()
    assert driver.connected and transport.connected
    info = await driver.app_start()
    assert isinstance(info, p.SystemInfo) and info.model_name == "HW-K450"
    vol = await driver.query_volume()
    assert vol.current == 20 and vol.maximum == 50
    assert (await driver.query_mute()).muted is False
    assert (await driver.query_bt_power()).on is True
    assert (await driver.query_repeat()).mode == "off"
    assert any(isinstance(e, p.SystemInfo) for e in events)
    await driver.disconnect()
    assert not driver.connected


@pytest.mark.asyncio
async def test_switch_source_and_source_next():
    driver, transport, events, _ = await _driver()
    await driver.connect()
    changed = await driver.switch_source(p.Source.MOBILE)
    assert changed.source == int(p.Source.MOBILE)
    assert transport.source == p.Source.MOBILE
    changed = await driver.source_next()
    assert changed.source == int(p.Source.AUX)
    assert transport.source == p.Source.AUX
    # Two-argument form is passed through (tuner AM).
    changed = await driver.switch_source(p.Source.TUNER, 1)
    assert changed.source == int(p.Source.TUNER) and changed.extra == 1 and changed.tuner_is_am
    assert any(isinstance(e, p.SourceChanged) for e in events)
    await driver.disconnect()


@pytest.mark.asyncio
async def test_controls_and_queries():
    driver, transport, _, _ = await _driver()
    await driver.connect()
    await driver.volume_up()
    await driver.volume_up()
    await driver.volume_down()
    assert transport.volume == 21
    await driver.mute_toggle()
    assert transport.muted is True
    await driver.mute_toggle()
    assert transport.muted is False
    await driver.set_bt_power(False)
    assert transport.bt_power is False
    assert (await driver.query_bt_power()).on is False
    await driver.set_bt_power(True)
    await driver.repeat_toggle()
    assert transport.repeat_raw == 9  # off (7) -> all (9)
    await driver.next_track()
    await driver.previous_track()
    await driver.play_pause()
    await driver.stop()
    await driver.disconnect()


@pytest.mark.asyncio
async def test_unknown_or_malformed_frames_are_ignored():
    driver, transport, events, _ = await _driver()
    await driver.connect()
    # Inject an unknown frame and a malformed known response; query afterwards still works.
    await transport._read_queue.put(p.encode_frame(0x0B, 0x99, b"\x00"))
    await transport._read_queue.put(p.encode_frame(0x0B, 0x7F, b"\x00"))
    event = await driver.query_volume()
    assert event.current == 20


@pytest.mark.asyncio
async def test_query_timeout_and_connect_failure():
    transport = SimulatedSoundbarTransport()
    transport.response_delay = 0.5
    driver, _, _, _ = await _driver(transport)
    await driver.connect()
    with pytest.raises(TimeoutError):
        await driver.query_volume()
    await driver.disconnect()

    failing = SimulatedSoundbarTransport()
    failing.fail_next_connect = True
    driver2, _, _, _ = await _driver(failing)
    with pytest.raises(TransportError):
        await driver2.connect()
    with pytest.raises(DriverNotConnected):
        await driver2.volume_up()


@pytest.mark.asyncio
async def test_unexpected_disconnect_callback_has_cause():
    driver, transport, _, disconnects = await _driver()
    await driver.connect()
    transport.drop(cause="radio")
    assert await wait_until(lambda: bool(disconnects))
    assert disconnects[0][0] == "radio"
    assert not driver.connected
    with pytest.raises(DriverNotConnected):
        await driver.volume_up()


@pytest.mark.asyncio
async def test_clean_disconnect_does_not_call_unexpected_callback():
    driver, transport, _, disconnects = await _driver()
    await driver.connect()
    await driver.disconnect()
    await asyncio.sleep(0.02)
    assert disconnects == []
