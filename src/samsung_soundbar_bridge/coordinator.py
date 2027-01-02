"""Coordinator between the Samsung SPP driver, Sendspin bridge and Music Assistant."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from . import protocol as p
from .config import Config
from .driver import SoundbarDriver
from .integrations.adapter import AdapterProbe, AlwaysAvailableProbe, SysfsAdapterProbe
from .integrations.music_assistant import MusicAssistantClient
from .integrations.sendspin import SendspinLink, SendspinState
from .state import (
    ConnectRequested,
    DisconnectReason,
    ErrorEvent,
    ExplicitDisconnect,
    IntentCancelled,
    PlaybackIntent,
    PowerOffEvent,
    ReconnectExhausted,
    ReconnectScheduled,
    Snapshot,
    SoundbarStateMachine,
    SourceEvent,
    SppConnected,
    SppDisconnected,
    Startup,
    StreamingEvent,
    SystemState,
    TransportOutage,
)
from .transport import classify_transport_error

logger = logging.getLogger(__name__)

StateCallback = Callable[[Snapshot], Awaitable[None] | None]
SendspinCommandCallback = Callable[[list[tuple[str, str]]], Awaitable[None] | None]


class Coordinator:
    """Arbitrates user intent, manual takeovers and A2DP/SPP coordination.

    All high-level methods are explicit user actions.  Event callbacks are
    intentionally non-blocking: the driver read loop calls them synchronously
    and long-running side effects run in background tasks.
    """

    def __init__(
        self,
        config: Config,
        driver: SoundbarDriver,
        sendspin: SendspinLink,
        music_assistant: MusicAssistantClient,
        *,
        on_state: StateCallback | None = None,
        publish_sendspin_commands: SendspinCommandCallback | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        adapter_probe: AdapterProbe | None = None,
        outage_recovery_initial_delay: float = 2.0,
        outage_recovery_max_delay: float = 10.0,
    ) -> None:
        self.config = config
        self.driver = driver
        self.sendspin = sendspin
        self.music_assistant = music_assistant
        self.state_machine = SoundbarStateMachine()
        self._on_state = on_state
        self._publish_sendspin_commands = publish_sendspin_commands
        self._sleep = sleep
        self._adapter_probe: AdapterProbe = adapter_probe or (
            SysfsAdapterProbe(config.bluetooth.adapter) if config.bluetooth.adapter else AlwaysAvailableProbe()
        )
        self._outage_recovery_initial_delay = max(0.01, float(outage_recovery_initial_delay))
        self._outage_recovery_max_delay = max(self._outage_recovery_initial_delay, float(outage_recovery_max_delay))
        self._transport_outage_active = False
        self._outage_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._retry_task: asyncio.Task[None] | None = None
        self._retry_generation = 0
        self._local_source_depth = 0
        self._closed = False
        self._probe_source_active = False
        self._probe_source_result: p.SourceChanged | None = None
        self._op_lock = asyncio.Lock()

    @property
    def snapshot(self) -> Snapshot:
        return self.state_machine.snapshot

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        self._closed = False
        self.state_machine.apply(Startup())
        await self._notify()
        if self.config.automation.auto_connect_on_start:
            # Explicit opt-in only; the default never connects on startup.
            await self.connect_explicit(reason="startup")

    async def close(self) -> None:
        self._closed = True
        self._transport_outage_active = False
        self._cancel_retry()
        self.state_machine.apply(ExplicitDisconnect(DisconnectReason.SHUTDOWN.value))
        await self._notify()
        tasks, self._tasks = list(self._tasks), set()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(Exception):
            if self.driver.connected:
                await self.driver.disconnect()
        with contextlib.suppress(Exception):
            await self.music_assistant.close()

    async def _notify(self) -> None:
        callback = self._on_state
        if callback is None:
            return
        try:
            result = callback(self.snapshot)
            if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
                await result
        except Exception:
            logger.exception("State callback failed")

    def _spawn(self, coro: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _notify_soon(self) -> None:
        if self._closed:
            return
        self._spawn(self._notify(), name="notify-state")

    async def _publish_bridge_commands(self, commands: list[tuple[str, str]]) -> None:
        if not commands or self._publish_sendspin_commands is None:
            return
        try:
            result = self._publish_sendspin_commands(commands)
            if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
                await result
        except Exception:
            logger.exception("Publishing Sendspin bridge commands failed")

    # -- driver events (must return quickly) -------------------------------

    async def on_driver_event(self, event: p.ResponseEvent) -> None:
        if isinstance(event, p.SourceChanged):
            if self._probe_source_active:
                # Response to the optional GET_CURRENT_SOURCE probe; handled by
                # the probe task, not as an unsolicited user source change.
                self._probe_source_result = event
                return
            external = self._local_source_depth <= 0
            before = self.state_machine.snapshot
            self.state_machine.apply(SourceEvent(source=event.source, external=external))
            logger.info(
                "Source reported: %s (id=%s, external=%s, state %s -> %s)",
                p.source_label(event.source),
                event.source,
                external,
                before.state.value,
                self.state_machine.snapshot.state.value,
            )
            await self._notify()
            if external and event.source != int(p.Source.MOBILE):
                self._cancel_retry()
                self._spawn(self._external_takeover(event.source), name="external-source-takeover")
            return

        if isinstance(event, p.PowerOffNotice):
            logger.info("Power-off notice received from soundbar")
            self._cancel_retry()
            self.state_machine.apply(PowerOffEvent())
            await self._notify()
            self._spawn(self._power_off_side_effects(), name="power-off-side-effects")
            return

        if isinstance(event, p.VolumeReported):
            self.state_machine.update_volume(event.current, event.maximum)
            await self._notify()
            return
        if isinstance(event, p.MuteReported):
            self.state_machine.update_mute(event.muted)
            await self._notify()
            return
        if isinstance(event, p.BtPowerReported):
            self.state_machine.update_bt_power(event.on)
            await self._notify()
            return
        if isinstance(event, p.SystemInfo):
            model = event.model_name or self.state_machine.snapshot.model
            self.state_machine.update_system_info(product=event.product, model=model)
            if event.product == 1 and event.model_name:
                logger.info("Soundbar identified as %s", event.model_name)
            elif event.product == 0:
                logger.warning("Device reports product=0 (GIGA), not a soundbar; continuing cautiously")
            else:
                logger.info("SYSTEM_INFO product=%s model=%s", event.product, event.model_name)
            await self._notify()
            return

        if isinstance(event, p.PlaybackAck):
            logger.debug("Playback ack: %s", event.kind)
        elif isinstance(event, p.RepeatReported):
            logger.debug("Repeat mode: %s (raw=%s)", event.mode, event.raw)
        elif isinstance(event, p.PlaybackStatus):
            logger.debug("Playback status: %s playing=%s", event.status, event.playing)
        else:
            logger.debug("Unhandled response event: %r", event)

    async def _adapter_available(self) -> bool:
        try:
            return bool(await self._adapter_probe.available())
        except Exception as exc:
            logger.debug("Bluetooth adapter probe raised %s; treating adapter as present", type(exc).__name__)
            return True

    async def _begin_transport_outage(self, *, was_streaming: bool) -> None:
        """Handle loss of the local Bluetooth adapter without treating it as user action."""

        logger.warning(
            "Bluetooth adapter unavailable: transport outage (streaming=%s) — "
            "not a soundbar power-off, auto-recovery armed",
            was_streaming,
        )
        self._cancel_retry()
        self._transport_outage_active = True
        self.state_machine.apply(TransportOutage())
        await self._notify()
        if self._outage_task is None or self._outage_task.done():
            self._outage_task = self._spawn(
                self._recover_transport_outage(was_streaming=was_streaming), name="transport-outage-recovery"
            )

    async def _recover_transport_outage(self, *, was_streaming: bool) -> None:
        delay = self._outage_recovery_initial_delay
        try:
            while not self._closed and not await self._adapter_available():
                await self._sleep(delay)
                delay = min(delay * 1.5, self._outage_recovery_max_delay)
            if self._closed:
                return
            self._transport_outage_active = False
            logger.info("Bluetooth adapter is back after transport outage; waking Sendspin link")
            await self._publish_bridge_commands(self.sendspin.explicit_reconnect_commands())
            if was_streaming:
                if self.music_assistant.enabled:
                    logger.info("Resuming Music Assistant playback after transport outage")
                    await self.music_assistant.play()
                else:
                    logger.info("Transport outage recovered; restart playback from Home Assistant / Music Assistant")
            await self._notify()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Transport outage recovery failed: %s", exc)
        finally:
            if self._outage_task is asyncio.current_task():
                self._outage_task = None

    async def on_driver_disconnect(self, cause: str, message: str) -> None:
        """Classify an unexpected SPP loss and decide retry vs manual takeover."""

        before = self.state_machine.snapshot
        if self._transport_outage_active:
            self.state_machine.apply(TransportOutage())
            await self._notify()
            return
        if cause != "manual" and before.playback_intent == PlaybackIntent.MUSIC and not before.manual_override:
            if not await self._adapter_available():
                await self._begin_transport_outage(was_streaming=before.streaming)
                return
        allow_retry = self._should_retry(before, cause)
        logger.warning(
            "Unexpected SPP disconnect (cause=%s, state=%s, intent=%s, manual_override=%s, allow_retry=%s): %s",
            cause,
            before.state.value,
            before.playback_intent.value,
            before.manual_override,
            allow_retry,
            message,
        )
        self.state_machine.apply(SppDisconnected(cause=cause, allow_reconnect=allow_retry))
        await self._notify()
        if allow_retry:
            self._start_retry_loop(cause)
        else:
            self._cancel_retry()
            if before.playback_intent == PlaybackIntent.MUSIC and not before.manual_override:
                # The system could not prove this was a voluntary user action, but
                # the bar is no longer reachable: stop playback and release A2DP,
                # then wait for an explicit new music request.
                self._spawn(self._manual_takeover_side_effects(), name="disconnect-takeover")

    def _should_retry(self, snapshot: Snapshot, cause: str) -> bool:
        if snapshot.playback_intent != PlaybackIntent.MUSIC or snapshot.manual_override:
            return False
        if snapshot.spp_connected is False and snapshot.state in {
            SystemState.STANDBY,
            SystemState.EXTERNAL_SOURCE,
            SystemState.DISCONNECTED,
        }:
            return False
        if snapshot.source not in (None, int(p.Source.MOBILE)):
            return False
        if cause == "manual":
            return False
        if cause == "radio":
            return True
        # Unknown cause: default is manual takeover (spec § 7 case D).
        return self.config.reconnect.unknown_disconnect == "reconnect"

    # -- timeout / error helpers -------------------------------------------

    # -- SPP connection helpers --------------------------------------------

    async def _probe_after_connect(self) -> None:
        """Read benign state after connecting; never fails the connection."""

        if self.config.soundbar.probe_on_connect:
            try:
                info = await self.driver.app_start()
                await self.on_driver_event(info)
            except Exception as exc:
                logger.debug("SYSTEM_INFO probe did not answer: %s", exc)
        for query in (self.driver.query_volume, self.driver.query_mute, self.driver.query_bt_power):
            try:
                event = await query()
                await self.on_driver_event(event)
            except Exception as exc:
                logger.debug("Post-connect probe %s failed: %s", getattr(query, "__name__", query), exc)

    async def _connect_spp(self) -> None:
        """Connect SPP once and publish the SppConnected state."""

        if self.driver.connected:
            self.state_machine.apply(SppConnected())
            await self._notify()
            return
        await self.driver.connect()
        self.state_machine.apply(SppConnected())
        await self._notify()
        await self._probe_after_connect()

    async def _ensure_spp_for_action(self, *, allow_bridge_wake: bool) -> bool:
        if self.driver.connected:
            return True
        try:
            await self._connect_spp()
            return True
        except Exception as exc:
            cause = classify_transport_error(exc)
            logger.info("First SPP connection attempt failed (%s): %s", cause, exc)
        if allow_bridge_wake and self.sendspin.enabled:
            # A2DP/ACL reconnection can wake a bar whose Bluetooth Power option is
            # enabled.  This is only done for an explicit user action.
            await self._publish_bridge_commands(self.sendspin.prepare_commands())
            with contextlib.suppress(Exception):
                ready = await self.sendspin.wait_for(
                    lambda state: state.bluetooth_connected and not state.standby,
                    timeout=self.config.sendspin.wake_timeout,
                )
                if ready:
                    logger.info("Sendspin bridge woke/reconnected the Bluetooth link; retrying SPP")
            await self._sleep(0.5)
            try:
                await self._connect_spp()
                return True
            except Exception as exc:
                logger.warning("Second SPP connection attempt failed: %s", exc)
        self._handle_error("Unable to establish Samsung SPP connection")
        return False

    def _handle_error(self, message: str) -> None:
        self.state_machine.apply(ErrorEvent(message))
        logger.error(message)
        self._notify_soon()

    async def _switch_source_local(self, source: int | p.Source, *, timeout: float | None = None) -> p.SourceChanged:
        self._local_source_depth += 1
        try:
            return await self.driver.switch_source(source, timeout=timeout)
        finally:
            self._local_source_depth = max(0, self._local_source_depth - 1)

    # -- high-level user actions -------------------------------------------

    async def prepare_music(self, *, claim_audio: bool = False) -> bool:
        """Explicitly prepare Bluetooth/A2DP for Music Assistant playback.

        Steps: wake A2DP via the Sendspin bridge first, wait for the output to
        be ready, then connect SPP, ensure Bluetooth Power and select Mobile
        (6).  It does not start playback: Home Assistant / Music Assistant does
        that after this action returns successful, avoiding lost first seconds.

        A2DP must come up before SPP: on the HW-K450, opening the SPP/RFCOMM
        control channel first can prevent BlueZ/WirePlumber from registering
        the A2DP sink at all (audio then silently plays to Sendspin's fallback
        sink), while connecting SPP after A2DP is established coexists fine.
        """

        async with self._op_lock:
            logger.info("Music preparation requested")
            self._cancel_retry()
            self.state_machine.apply(ConnectRequested(reason="music"))
            await self._notify()
            if self.config.sendspin.enabled and not self.sendspin.enabled and self.sendspin.config.auto_detect:
                await self.sendspin.wait_bound(self.config.sendspin.discovery_timeout)
            # 1) Wake A2DP first.  With zero-config auto-detection, no bridge
            # found simply means SPP-only control (or Local Audio manages A2DP
            # itself), so readiness is not required in that case.
            if self.config.sendspin.enabled and not self.sendspin.bound:
                logger.warning(
                    "No Sendspin Bluetooth Bridge player was discovered for %s; "
                    "continuing without A2DP readiness confirmation",
                    self.snapshot.model or "this soundbar",
                )
            elif self.config.sendspin.enabled:
                commands = self.sendspin.prepare_commands()
                if commands:
                    await self._publish_bridge_commands(commands)
                ready = await self.sendspin.wait_for(
                    lambda state: state.ready_for_audio,
                    timeout=self.config.sendspin.wake_timeout,
                )
                if not ready:
                    logger.info("A2DP not ready after first wake; retrying with an explicit reconnect")
                    await self._publish_bridge_commands(self.sendspin.explicit_reconnect_commands())
                    await self.sendspin.wait_for(
                        lambda state: state.ready_for_audio,
                        timeout=self.config.sendspin.wake_timeout,
                    )
            # 2) SPP only after the A2DP wake attempt above.
            if not await self._ensure_spp_for_action(allow_bridge_wake=True):
                self.state_machine.apply(ExplicitDisconnect(DisconnectReason.RECONNECT_FAILED.value))
                self._handle_error("Music preparation failed: SPP connection unavailable")
                return False
            try:
                snapshot = self.snapshot
                if snapshot.model and "HW-K" not in snapshot.model.upper():
                    logger.warning(
                        "Detected model %r is not a HW-K model; protocol compatibility is not guaranteed",
                        snapshot.model,
                    )
                if self.config.soundbar.ensure_bt_power_on_music:
                    try:
                        bt_power = await self.driver.query_bt_power()
                        await self.on_driver_event(bt_power)
                        if not bt_power.on:
                            await self.driver.set_bt_power(True)
                            logger.info("Bluetooth Power enabled on soundbar")
                    except Exception as exc:
                        logger.debug("Bluetooth Power check/enable skipped: %s", exc)
                # 3) Final readiness confirmation after SPP/source known.  This
                # also gives Sendspin one more wake window to recover if the
                # SPP connect or a source switch disturbed the A2DP link.
                if self.config.sendspin.enabled and self.sendspin.bound:
                    ready = await self.sendspin.wait_for(
                        lambda state: state.ready_for_audio,
                        timeout=self.config.sendspin.wake_timeout,
                    )
                    if not ready:
                        logger.warning(
                            "A2DP link was not confirmed ready within %.1fs", self.config.sendspin.wake_timeout
                        )
                        self.state_machine.apply(IntentCancelled("audio_not_ready"))
                        self._handle_error("Bluetooth audio output was not confirmed by the Sendspin bridge")
                        return False
                if self.config.automation.switch_source_to_a2dp_on_music:
                    if self.snapshot.source != int(p.Source.MOBILE):
                        result = await self._switch_source_local(p.Source.MOBILE)
                        if result.source != int(p.Source.MOBILE):
                            self.state_machine.apply(IntentCancelled("source_refused"))
                            self._handle_error(
                                f"Soundbar refused Bluetooth source (reported {p.source_label(result.source)})"
                            )
                            return False
                if claim_audio:
                    claim = self.sendspin.claim_audio_commands()
                    if claim:
                        await self._publish_bridge_commands(claim)
                await self._notify()
                logger.info("Music output ready (source=%s)", p.source_label(self.snapshot.source))
                return True
            except Exception as exc:
                logger.warning("Music preparation failed: %s", exc)
                self.state_machine.apply(IntentCancelled("preparation_failed"))
                self._handle_error(f"Music preparation failed: {exc}")
                return False

    async def request_music(self) -> bool:
        """Prepare the output, then resume Music Assistant playback if configured."""

        if not await self.prepare_music():
            return False
        if self.music_assistant.enabled:
            return await self.music_assistant.play()
        logger.info("Music output prepared; start playback from Home Assistant / Music Assistant")
        return True

    async def select_source(self, source: int | p.Source | str) -> bool:
        src = p.parse_source(source) if not isinstance(source, p.Source) else source
        if src == p.Source.MOBILE:
            return await self.prepare_music()
        return await self.select_external_source(src)

    async def select_external_source(self, source: int | p.Source) -> bool:
        """Switch to a non-Bluetooth source, stopping music and releasing A2DP."""

        src = p.Source(int(source))
        if src == p.Source.MOBILE:
            return await self.prepare_music()
        async with self._op_lock:
            logger.info("External source selection: %s", p.source_label(src))
            self._cancel_retry()
            self.state_machine.apply(ExplicitDisconnect(DisconnectReason.SOURCE_SELECTED.value))
            await self._notify()
            await self._pause_and_release()
            if not self.driver.connected:
                # Explicit user source choice: open SPP once so the command can
                # actually reach the bar (e.g. dashboard source buttons after a
                # container restart).  If the bar is off/unreachable, fall back
                # to recording the desired source without retrying.
                try:
                    await self._connect_spp()
                except Exception as exc:
                    logger.info(
                        "SPP not connected (%s); %s recorded as desired source only",
                        exc,
                        p.source_label(src),
                    )
                    self.state_machine.apply(SourceEvent(source=int(src), external=False))
                    self.state_machine.update_source_estimate(int(src))
                    await self._notify()
                    return True
            try:
                result = await self._switch_source_local(src)
                if result.source != int(src):
                    logger.warning(
                        "Requested source %s, bar reported %s",
                        p.source_label(src),
                        p.source_label(result.source),
                    )
                return result.source == int(src)
            except Exception as exc:
                self._handle_error(f"Source switch to {p.source_label(src)} failed: {exc}")
                return False

    async def return_to_tv(self) -> bool:
        return await self.select_external_source(p.Source.DIN)

    async def power_off(self) -> bool:
        """Explicitly request soundbar power-off; never retried automatically."""

        async with self._op_lock:
            logger.info("Power off requested")
            self._cancel_retry()
            if not self.driver.connected:
                logger.warning("Power off requested while SPP is not connected; command not sent")
                self._handle_error("Power off unavailable: soundbar SPP link is not connected")
                return False
            try:
                # Send the SPP POWER command before releasing A2DP: releasing
                # via Sendspin may drop the ACL/RFCOMM link the command needs.
                await self.driver.power_off()
            except Exception as exc:
                self._handle_error(f"Power off command failed: {exc}")
                await self._pause_and_release(pause_ma=self.config.automation.pause_ma_on_power_off)
                return False
            self.state_machine.apply(PowerOffEvent())
            await self._notify()
            await self._pause_and_release(pause_ma=self.config.automation.pause_ma_on_power_off)
            return True

    async def connect_explicit(self, *, reason: str = "explicit") -> bool:
        """Explicit reconnect button: connect SPP and ask the bridge to reconnect.

        Does not change the source.  If the bar is on D.IN, an ACL/A2DP
        reconnect may still trigger Samsung's automatic Bluetooth switch; that
        is why this is never called automatically at startup.
        """

        async with self._op_lock:
            logger.info("Explicit connection requested (%s)", reason)
            self._cancel_retry()
            self.state_machine.apply(ConnectRequested(reason=reason))
            await self._notify()
            ok = await self._ensure_spp_for_action(allow_bridge_wake=True)
            if not ok:
                self.state_machine.apply(ReconnectExhausted("Unable to connect to the soundbar"))
                self._handle_error("Unable to connect to the soundbar")
                return False
            await self._publish_bridge_commands(self.sendspin.explicit_reconnect_commands())
            return True

    async def disconnect_explicit(self) -> None:
        self._cancel_retry()
        await self._pause_and_release()
        self.state_machine.apply(ExplicitDisconnect(DisconnectReason.EXPLICIT_DISCONNECT.value))
        await self._notify()
        with contextlib.suppress(Exception):
            if self.driver.connected:
                await self.driver.disconnect()

    async def refresh(self) -> None:
        """Read benign state (volume, mute, BT Power) if SPP is already connected."""

        if not self.driver.connected:
            logger.info("Refresh skipped: SPP not connected (no intrusive reconnect)")
            return
        for query in (self.driver.query_volume, self.driver.query_mute, self.driver.query_bt_power):
            try:
                event = await query()
                await self.on_driver_event(event)
            except Exception as exc:
                logger.debug("Refresh query %s failed: %s", getattr(query, "__name__", query), exc)

    # -- simple controls ---------------------------------------------------

    async def _ensure_spp_for_control(self) -> bool:
        """Open SPP on demand for an explicit user control button.

        Source switches and failed preparations can drop SPP while A2DP keeps
        playing.  A dashboard/voice volume or mute press is an explicit user
        action, so reconnect non-intrusively instead of failing silently.
        """
        if self.driver.connected:
            return True
        try:
            await self._connect_spp()
            logger.info("SPP reconnected on demand for user control")
            return True
        except Exception as exc:
            logger.warning("Unable to reconnect SPP for control: %s", exc)
            return False

    async def volume_up(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.volume_up()
            self._spawn(self._refresh_state_later(), name="refresh-volume")

    async def volume_down(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.volume_down()
            self._spawn(self._refresh_state_later(), name="refresh-volume")

    async def toggle_mute(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.mute_toggle()
            self._spawn(self._refresh_state_later(), name="refresh-mute")

    async def set_mute(self, muted: bool) -> bool:
        if not await self._ensure_spp_for_control():
            return False
        try:
            current = await self.driver.query_mute()
            await self.on_driver_event(current)
            if current.muted == bool(muted):
                return True
            await self.driver.mute_toggle()
            # The MUTE command has no dedicated acknowledgement: read the state.
            self._spawn(self._refresh_state_later(), name="refresh-mute")
            return True
        except Exception as exc:
            logger.warning("Mute request failed: %s", exc)
            return False

    async def _refresh_state_later(self) -> None:
        await self._sleep(0.25)
        with contextlib.suppress(Exception):
            await self.refresh()

    async def play_pause(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.play_pause()

    async def stop_playback(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.stop()

    async def next_track(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.next_track()

    async def previous_track(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.previous_track()

    async def repeat_toggle(self) -> None:
        if await self._ensure_spp_for_control():
            await self.driver.repeat_toggle()

    # -- Sendspin telemetry ------------------------------------------------

    async def on_sendspin_state(self, state: SendspinState) -> None:
        before = self.snapshot
        starting_stream = bool(state.audio_streaming and not before.streaming)
        if starting_stream and (before.manual_override or before.playback_intent != PlaybackIntent.MUSIC):
            # A new MA/HA stream (including after a user power-off + explicit
            # Play) is an explicit music request: clear manual takeover and
            # restore the MUSIC intent before merging telemetry so state can
            # become PLAYING.
            logger.info("Music streaming started: explicit music request clears manual takeover")
            self._cancel_retry()
            self.state_machine.apply(ConnectRequested(reason="music"))
        if starting_stream and state.standby and not state.bluetooth_connected and self.config.sendspin.enabled:
            # Daemon parked on its fallback sink but MA just started streaming
            # (e.g. direct play bypassing prepare): wake A2DP ourselves instead
            # of relying solely on Sendspin's play detection, which can miss
            # the transition when the daemon was already streaming to fallback.
            logger.info("Music streaming while Sendspin is parked in standby: waking A2DP")
            self._spawn(
                self._publish_bridge_commands(self.sendspin.prepare_commands()),
                name="wake-on-stream-start",
            )
        self.state_machine.update_bridge_state(
            bluetooth_connected=state.bluetooth_connected,
            streaming=state.audio_streaming,
            standby=state.standby,
            reconnecting=state.reconnecting,
            rssi=state.rssi_dbm,
            health=state.health,
        )
        after = self.snapshot
        if (before.state, before.streaming, before.bluetooth_connected) != (
            after.state,
            after.streaming,
            after.bluetooth_connected,
        ):
            logger.info(
                "Sendspin link update: bt=%s streaming=%s standby=%s reconnecting=%s -> state=%s",
                state.bluetooth_connected,
                state.audio_streaming,
                state.standby,
                state.reconnecting,
                after.state.value,
            )
        await self._notify()
        if before.bluetooth_connected and not state.bluetooth_connected and not state.standby:
            was_streaming = before.streaming
            if self._transport_outage_active or not await self._adapter_available():
                await self._begin_transport_outage(was_streaming=was_streaming)
                return
            # The A2DP link dropped while the local adapter is present: this is
            # how a user power-off (or a source change on the bar) looks from
            # Sendspin: never let its auto-reconnect wake the bar back up.
            # Park Sendspin in standby immediately; an explicit Play later will
            # wake it (and Bluetooth Power On can wake the bar).
            logger.info(
                "A2DP link lost (streaming=%s): manual takeover (release Sendspin A2DP%s)",
                was_streaming,
                ", pause MA" if was_streaming else "",
            )
            self._cancel_retry()
            self.state_machine.apply(SppDisconnected(cause="manual", allow_reconnect=False))
            await self._notify()
            self._spawn(self._manual_takeover_side_effects(pause_ma=was_streaming), name="a2dp-loss-takeover")
            return
        if (
            state.bluetooth_connected
            and state.audio_streaming
            and (not before.streaming or not before.bluetooth_connected)
            and self.config.automation.switch_source_to_a2dp_on_music
            and self.snapshot.source != int(p.Source.MOBILE)
        ):
            # MA/HA started playback (possibly waking from standby) while the bar
            # was on another source: switch the bar to Bluetooth so the explicit
            # music request is heard.
            self._spawn(self._switch_source_for_streaming(), name="streaming-source-switch")
        if (
            self.config.soundbar.probe_source_on_stream_stop
            and before.streaming
            and not after.streaming
            and self.driver.connected
            and after.playback_intent == PlaybackIntent.MUSIC
            and not after.manual_override
        ):
            self._spawn(self._probe_source_after_stream_stop(), name="probe-source-after-stream-stop")

    async def _probe_source_after_stream_stop(self) -> None:
        """Optional experimental check: ask the bar for its source over live SPP.

        Only called when ``soundbar.probe_source_on_stream_stop`` is enabled.
        GET_CURRENT_SOURCE (FF 0B 03 67 A0 00) exists in the protocol table but
        was not exercised by the Android UI, hence the opt-in default.
        """

        self._probe_source_active = True
        self._probe_source_result = None
        try:
            result = await self.driver.query_source()
        except Exception as exc:
            logger.debug("Source probe after audio stop did not answer: %s", exc)
            return
        finally:
            self._probe_source_active = False
        if result.source == int(p.Source.MOBILE):
            return
        snapshot = self.snapshot
        if snapshot.playback_intent != PlaybackIntent.MUSIC or snapshot.manual_override:
            return
        logger.info(
            "Audio stopped and source probe reports %s: applying manual takeover", p.source_label(result.source)
        )
        self._cancel_retry()
        self.state_machine.apply(SourceEvent(source=result.source, external=True))
        await self._notify()
        await self._external_takeover(result.source)

    async def on_sendspin_unavailable(self, *, error: str | None = None) -> None:
        self.sendspin.mark_unavailable(error=error)
        self.state_machine.update_bridge_state(
            bluetooth_connected=False,
            streaming=False,
            reconnecting=False,
        )
        if self.snapshot.playback_intent == PlaybackIntent.MUSIC and self.snapshot.state == SystemState.PLAYING:
            self.state_machine.apply(StreamingEvent(active=False))
        await self._notify()

    # -- retry loop --------------------------------------------------------

    def _cancel_retry(self) -> None:
        self._retry_generation += 1
        task, self._retry_task = self._retry_task, None
        if task is not None and not task.done():
            task.cancel()

    def _start_retry_loop(self, cause: str) -> None:
        self._cancel_retry()
        generation = self._retry_generation
        self._retry_task = asyncio.create_task(self._retry_loop(cause, generation), name="samsung-spp-retry")

    async def _retry_loop(self, cause: str, generation: int) -> None:
        max_attempts = self.config.reconnect.max_attempts
        backoff = self.config.reconnect.backoff_seconds
        reason = (
            DisconnectReason.RADIO_LOSS_RETRY.value if cause == "radio" else DisconnectReason.INDETERMINATE_RETRY.value
        )
        if max_attempts <= 0:
            self.state_machine.apply(ReconnectExhausted("reconnect disabled"))
            await self._notify()
            return
        last_error = "reconnect failed"
        try:
            for attempt in range(1, max_attempts + 1):
                if generation != self._retry_generation or self._closed:
                    return
                snapshot = self.snapshot
                if snapshot.manual_override or snapshot.playback_intent != PlaybackIntent.MUSIC:
                    logger.info("Retry cancelled: manual takeover or playback intent cleared")
                    return
                delay = float(backoff[min(attempt - 1, len(backoff) - 1)])
                self.state_machine.apply(ReconnectScheduled(attempt=attempt, reason=reason))
                await self._notify()
                logger.info("SPP reconnect attempt %s/%s in %.1fs", attempt, max_attempts, delay)
                await self._sleep(delay)
                if generation != self._retry_generation or self._closed:
                    return
                snapshot = self.snapshot
                if snapshot.manual_override or snapshot.playback_intent != PlaybackIntent.MUSIC:
                    return
                try:
                    await self.driver.connect()
                    self.state_machine.apply(SppConnected())
                    await self._notify()
                    # Re-assert Bluetooth source now that SPP is back.
                    try:
                        await self._switch_source_local(p.Source.MOBILE)
                    except Exception as exc:
                        logger.debug("Could not re-assert Bluetooth source after retry: %s", exc)
                    await self._probe_after_connect()
                    logger.info("SPP reconnect succeeded on attempt %s", attempt)
                    return
                except Exception as exc:
                    last_error = str(exc)
                    logger.warning("SPP reconnect attempt %s failed: %s", attempt, exc)
                    if self.driver.connected:
                        with contextlib.suppress(Exception):
                            await self.driver.disconnect()
            self.state_machine.apply(ReconnectExhausted(last_error))
            await self._notify()
            logger.error("SPP reconnect attempts exhausted: %s", last_error)
            if self.config.automation.pause_ma_on_external_source:
                await self.music_assistant.pause()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unexpected error in SPP retry loop: %s", exc)
            self.state_machine.apply(ReconnectExhausted(str(exc)))
            await self._notify()

    # -- side effects ------------------------------------------------------

    async def _pause_and_release(self, *, pause_ma: bool | None = None) -> None:
        should_pause = self.config.automation.pause_ma_on_external_source if pause_ma is None else pause_ma
        # Release A2DP first so Sendspin cannot outrun us and reconnect the bar
        # while we are still waiting for the Music Assistant pause call.
        if self.config.automation.release_audio_on_external_source:
            await self._publish_bridge_commands(self.sendspin.release_commands())
        if should_pause:
            await self.music_assistant.pause()

    async def _manual_takeover_side_effects(self, *, pause_ma: bool | None = None) -> None:
        await self._pause_and_release(pause_ma=pause_ma)
        await self._notify()

    async def _external_takeover(self, source: int) -> None:
        """User changed source on the bar itself: give control back to the user."""

        logger.info("External source %s detected: pausing playback and releasing A2DP", p.source_label(source))
        await self._pause_and_release()
        await self._notify()

    async def _switch_source_for_streaming(self) -> None:
        """A new MA/HA music stream started while the bar was on another source."""

        async with self._op_lock:
            snapshot = self.snapshot
            if snapshot.source in (None, int(p.Source.MOBILE)):
                # Unknown source after a bridge restart: do NOT open SPP while
                # A2DP is streaming.  On the HW-K450 opening SPP can drop the
                # A2DP transport and leave Sendspin stuck on its fallback sink.
                return
            if not self.driver.connected:
                try:
                    await self._connect_spp()
                except Exception as exc:
                    logger.debug("Streaming started but SPP reconnect failed: %s", exc)
                    return
                # The SPP connect probe may have just reported the real source;
                # never switch/reconnect if the bar is already on Bluetooth.
                snapshot = self.snapshot
                if snapshot.source in (None, int(p.Source.MOBILE)):
                    return
            self._cancel_retry()
            self.state_machine.apply(ConnectRequested(reason="music"))
            await self._notify()
            try:
                result = await self._switch_source_local(p.Source.MOBILE)
                if result.source == int(p.Source.MOBILE):
                    logger.info("Music streaming started: switched soundbar source to Bluetooth")
                else:
                    logger.warning(
                        "Music streaming started but bar reported source %s",
                        p.source_label(result.source),
                    )
            except Exception as exc:
                logger.warning("Could not switch soundbar to Bluetooth for streaming: %s", exc)
            await self._notify()

    async def _power_off_side_effects(self) -> None:
        await self._pause_and_release(pause_ma=self.config.automation.pause_ma_on_power_off)
        await self._notify()


# Backwards-friendly alias used in docs / tests.
SoundbarCoordinator = Coordinator

__all__ = ["Coordinator", "SoundbarCoordinator"]
