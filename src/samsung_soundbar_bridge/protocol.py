"""Pure Samsung Audio Remote SPP protocol implementation.

The wire format, command identifiers and response layouts come from the static
analysis of ``com.samsung.samsungband`` 1.3.7 / 1.5.16 (see
``docs/research/PROTOCOL.md`` and ``docs/research/commands.json``).

Only commands that were actually used by the soundbar-facing code paths (or
that are required for the state machine) are exposed as builders here.  The
complete research catalogue lives in ``docs/research/commands.json``.

Frame layout (normal requests and responses)::

    0xFF | GG | LL | OO | DATA (LL - 1 bytes)

``LL`` counts the bytes that follow it (opcode + data), so a complete frame is
``LL + 3`` bytes long.  The Android receiver did not use ``LL`` for framing and
had fixed per-response readers; on Linux we use the length field for framing
and validate each response payload.  Frames with an inconsistent length are
resynchronised by dropping one byte.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Final

FRAME_START: Final[int] = 0xFF
MAX_FRAME_DATA: Final[int] = 254  # LL is one byte and includes the opcode
MAX_FRAME_LENGTH: Final[int] = 255

# Command groups (families)
GROUP_FOOTBALL: Final[int] = 0x06
GROUP_TV_SOUNDCONNECT: Final[int] = 0x07
GROUP_SYSTEM: Final[int] = 0x08
GROUP_DJ: Final[int] = 0x09
GROUP_AUDIO: Final[int] = 0x0A
GROUP_REMOTE: Final[int] = 0x0B
GROUP_TUNER: Final[int] = 0x0C
GROUP_MEDIA: Final[int] = 0x0D


class Source(IntEnum):
    """Source identifiers used by ``REQUEST_SWITCH_SOURCE`` / responses."""

    AUX_LEGACY = 0
    DIN = 1
    CD = 2
    USB = 3
    HDMI = 4
    MOBILE = 6  # Bluetooth / A2DP, labelled "Mobile" by the Android app
    TV_SOUNDCONNECT = 7
    DIN_ALT = 10
    AUX2 = 17
    TUNER = 18
    AUX = 19
    USB1 = 49
    USB2 = 50
    BLUETOOTH = 64  # added in 1.5.16, not shown for HW-J/HW-K


SOURCE_LABELS: Final[dict[int, str]] = {
    0: "AUX",
    1: "D.in",
    2: "CD",
    3: "USB",
    4: "HDMI",
    6: "Mobile",
    7: "TV SoundConnect",
    10: "D.in",
    17: "AUX2",
    18: "Tuner",
    19: "AUX",
    49: "USB1",
    50: "USB2",
    64: "Bluetooth",
}

# Public configuration labels -> Source.  These are the inputs that are shown
# for a HW-K450 by the Android app (see docs/research/PROTOCOL.md § 5.2).
SOURCE_ALIASES: Final[dict[str, Source]] = {
    "din": Source.DIN,
    "d.in": Source.DIN,
    "d_in": Source.DIN,
    "optical": Source.DIN,
    "a2dp": Source.MOBILE,
    "bt": Source.MOBILE,
    "bluetooth": Source.MOBILE,
    "mobile": Source.MOBILE,
    "aux": Source.AUX,
    "aux1": Source.AUX,
    "hdmi": Source.HDMI,
    "usb": Source.USB,
}

SOURCE_DISPLAY: Final[dict[Source, str]] = {
    Source.DIN: "D.IN",
    Source.MOBILE: "Bluetooth",
    Source.AUX: "AUX",
    Source.HDMI: "HDMI",
    Source.USB: "USB",
}

# Human-facing option labels used by the Home Assistant select entity.
DEFAULT_SOURCE_IDS: Final[tuple[Source, ...]] = (
    Source.DIN,
    Source.MOBILE,
    Source.AUX,
    Source.HDMI,
    Source.USB,
)

REPEAT_LABELS: Final[dict[int, str]] = {
    1: "track",
    3: "folder",
    4: "shuffle",
    7: "off",
    9: "all",
}
REPEAT_MODE_TO_RAW: Final[dict[str, int]] = {label: raw for raw, label in REPEAT_LABELS.items()}


def parse_source(value: str | int | Source) -> Source:
    """Resolve a source from a config key, display label or numeric ID."""

    if isinstance(value, Source):
        return value
    if isinstance(value, int):
        return Source(value)
    key = value.strip().lower()
    if key in SOURCE_ALIASES:
        return SOURCE_ALIASES[key]
    for raw, label in SOURCE_LABELS.items():
        if key == label.lower():
            return Source(raw)
    try:
        return Source(int(key, 0))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Unknown source: {value!r}") from exc


def source_label(source: int | Source | None) -> str:
    if source is None:
        return "unknown"
    return SOURCE_LABELS.get(int(source), f"unknown ({int(source)})")


def source_display_label(source: int | Source | None, allowed: tuple[Source, ...] = DEFAULT_SOURCE_IDS) -> str:
    """Stable display label for the configured source set.

    Mobile (6) is presented as "Bluetooth" on the soundbar UI; D.IN keeps its
    dot because that is how Samsung labels the optical input.
    """

    if source is None:
        return "unknown"
    try:
        src = Source(int(source))
    except ValueError:
        return source_label(source)
    if src in allowed:
        return SOURCE_DISPLAY[src]
    return source_label(src)


def label_to_source(label: str, allowed: tuple[Source, ...] = DEFAULT_SOURCE_IDS) -> Source | None:
    wanted = label.strip().lower()
    for src in allowed:
        if SOURCE_DISPLAY[src].lower() == wanted or source_label(src).lower() == wanted:
            return src
    return parse_source(label) if wanted in SOURCE_ALIASES else None


# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Frame:
    """A decoded SPP frame (without the leading 0xFF and length byte)."""

    group: int
    opcode: int
    data: bytes = b""
    length: int | None = None

    def to_bytes(self) -> bytes:
        ll = 1 + len(self.data) if self.length is None else self.length
        return bytes((FRAME_START, self.group & 0xFF, ll & 0xFF, self.opcode & 0xFF)) + self.data

    def hex(self) -> str:
        return self.to_bytes().hex(" ").upper()


def encode_frame(group: int, opcode: int, data: bytes | bytearray | list[int] = b"") -> bytes:
    """Encode a normal Samsung frame ``FF GG LL OO DATA``.

    Raises ``ValueError`` when the payload cannot fit the one-byte length field.
    """

    payload = bytes(data)
    length = 1 + len(payload)
    if length > MAX_FRAME_LENGTH:
        raise ValueError("frame payload too large")
    return bytes((FRAME_START, group & 0xFF, length, opcode & 0xFF)) + payload


def xor_checksum(values: bytes | bytearray | list[int]) -> int:
    """XOR checksum used only by the unused ACK / REQUEST_TITLE builders."""

    result = 0
    for value in values:
        result ^= value & 0xFF
    return result


class FrameParser:
    """Incremental parser for the SPP byte stream.

    ``feed`` accepts arbitrary chunks and returns all complete frames.  A bad
    length byte or a missing start byte causes a one-byte resynchronisation.
    """

    def __init__(self, max_buffer: int = 4096) -> None:
        self._buffer = bytearray()
        self._max_buffer = max_buffer

    @property
    def buffered_bytes(self) -> int:
        return len(self._buffer)

    def reset(self) -> None:
        self._buffer.clear()

    def feed(self, chunk: bytes | bytearray) -> list[Frame]:
        if not chunk:
            return []
        self._buffer.extend(chunk)
        frames: list[Frame] = []
        buf = self._buffer
        while True:
            start = buf.find(FRAME_START)
            if start < 0:
                # Keep nothing: no frame can start in this chunk.
                buf.clear()
                break
            if start:
                del buf[:start]
            if len(buf) < 4:
                break
            group, ll, opcode = buf[1], buf[2], buf[3]
            if ll < 1:
                del buf[:1]
                continue
            total = ll + 3
            if total > MAX_FRAME_LENGTH + 3:
                del buf[:1]
                continue
            if len(buf) < total:
                break
            data = bytes(buf[4:total])
            frames.append(Frame(group=group, opcode=opcode, data=data, length=ll))
            del buf[:total]
        if len(buf) > self._max_buffer:
            # Pathological stream; keep the tail so a late 0xFF can resync.
            del buf[: len(buf) - self._max_buffer]
        return frames


# ---------------------------------------------------------------------------
# Command builders (only validated / deliberately supported commands)
# ---------------------------------------------------------------------------

# Request groups/opcodes are the constants from TransferCommand in
# controller/b/e.java.  Each helper documents the exact bytes produced.

OP_APP = 0x01
OP_POWER = 0x20
OP_SWITCH_SOURCE = 0x67
OP_VOLUME = 0x7F
OP_MUTE = 0x74
OP_PLAY_PAUSE = 0x04
OP_STOP = 0x03
OP_NEXT = 0x05
OP_PREV = 0x06
OP_SCAN_FF = 0x07
OP_SCAN_FR = 0x08
OP_REPEAT = 0x19
OP_BT_POWER = 0x9D
OP_AUDIO_EFFECT = 0xDA
OP_TONE_EQ = 0x73
OP_SYSTEM_INFO = 0x64


def cmd_app_start() -> bytes:
    """``APP_START`` — FF 08 02 01 01 (requests SYSTEM_INFO)."""

    return encode_frame(GROUP_SYSTEM, OP_APP, b"\x01")


def cmd_app_end() -> bytes:
    """``APP_END`` — FF 08 02 01 00 (declared, not called by the app UI)."""

    return encode_frame(GROUP_SYSTEM, OP_APP, b"\x00")


def cmd_switch_source(source: int | Source, extra: int | None = None) -> bytes:
    """``REQUEST_SWITCH_SOURCE``.

    * one argument: FF 0B 02 67 <source>
    * two arguments: FF 0B 03 67 <source> <extra> (tuner uses extra 0=FM, 1=AM)
    """

    src = int(source)
    if not 0 <= src <= 0xFF:
        raise ValueError("source ID must fit in one byte")
    if extra is None:
        return encode_frame(GROUP_REMOTE, OP_SWITCH_SOURCE, bytes((src,)))
    if not 0 <= extra <= 0xFF:
        raise ValueError("source extra must fit in one byte")
    return encode_frame(GROUP_REMOTE, OP_SWITCH_SOURCE, bytes((src, extra)))


def cmd_source_next() -> bytes:
    """``SOURCE`` — FF 0B 03 67 90 00 (cycle to next source)."""

    return encode_frame(GROUP_REMOTE, OP_SWITCH_SOURCE, b"\x90\x00")


def cmd_get_source() -> bytes:
    """``GET_CURRENT_SOURCE`` — FF 0B 03 67 A0 00 (not called by the app UI)."""

    return encode_frame(GROUP_REMOTE, OP_SWITCH_SOURCE, b"\xa0\x00")


def cmd_power_off() -> bytes:
    """``POWER`` — FF 0B 02 20 01 (used by the app as a power-off request)."""

    return encode_frame(GROUP_REMOTE, OP_POWER, b"\x01")


def cmd_volume_up() -> bytes:
    """``VOLUME_UP`` — FF 0B 03 7F 01 01 (relative +1 step)."""

    return encode_frame(GROUP_REMOTE, OP_VOLUME, b"\x01\x01")


def cmd_volume_down() -> bytes:
    """``VOLUME_DOWN`` — FF 0B 03 7F 01 00 (relative -1 step)."""

    return encode_frame(GROUP_REMOTE, OP_VOLUME, b"\x01\x00")


def cmd_query_volume() -> bytes:
    """``REQ_CUR_VOLUME`` — FF 0B 02 7F 00."""

    return encode_frame(GROUP_REMOTE, OP_VOLUME, b"\x00")


def cmd_mute_toggle() -> bytes:
    """``MUTE`` — FF 0B 02 74 00 (no parameter: toggle, state read separately)."""

    return encode_frame(GROUP_REMOTE, OP_MUTE, b"\x00")


def cmd_query_mute() -> bytes:
    """``REQ_CUR_MUTE`` — FF 0B 03 74 10 00."""

    return encode_frame(GROUP_REMOTE, OP_MUTE, b"\x10\x00")


def cmd_play_pause() -> bytes:
    """``PLAY_PAUSE`` — FF 0B 02 04 00."""

    return encode_frame(GROUP_REMOTE, OP_PLAY_PAUSE, b"\x00")


def cmd_stop() -> bytes:
    """``STOP`` — FF 0B 02 03 01."""

    return encode_frame(GROUP_REMOTE, OP_STOP, b"\x01")


def cmd_next() -> bytes:
    """``F_SKIP`` — FF 0B 02 05 00."""

    return encode_frame(GROUP_REMOTE, OP_NEXT, b"\x00")


def cmd_previous() -> bytes:
    """``R_SKIP`` — FF 0B 02 06 00."""

    return encode_frame(GROUP_REMOTE, OP_PREV, b"\x00")


def cmd_scan_ff() -> bytes:
    """``SCAN_FF`` — FF 0B 02 07 00."""

    return encode_frame(GROUP_REMOTE, OP_SCAN_FF, b"\x00")


def cmd_scan_fr() -> bytes:
    """``SCAN_FR`` — FF 0B 02 08 00."""

    return encode_frame(GROUP_REMOTE, OP_SCAN_FR, b"\x00")


def cmd_repeat_toggle() -> bytes:
    """``TOGGLE_REPEAT_MODE_REMOTE`` — FF 0B 03 19 00 00 (remote Repeat key)."""

    return encode_frame(GROUP_REMOTE, OP_REPEAT, b"\x00\x00")


def cmd_query_repeat() -> bytes:
    """``REQ_CUR_REPEAT`` — FF 0B 03 19 10 00."""

    return encode_frame(GROUP_REMOTE, OP_REPEAT, b"\x10\x00")


def cmd_repeat_mode(mode: str | int) -> bytes:
    """Set a direct repeat mode (``REPEAT_*`` family, FF 0B 02 19 <raw>)."""

    if isinstance(mode, str):
        key = mode.strip().lower()
        if key not in REPEAT_MODE_TO_RAW:
            raise ValueError(f"Unknown repeat mode: {mode!r}")
        raw = REPEAT_MODE_TO_RAW[key]
    else:
        raw = int(mode)
    if raw not in REPEAT_LABELS:
        raise ValueError(f"Unknown repeat raw value: {raw!r}")
    return encode_frame(GROUP_REMOTE, OP_REPEAT, bytes((raw,)))


def cmd_bt_power(on: bool) -> bytes:
    """``BLUETOOTH_POWER_ON/OFF`` — FF 08 03 9D 00 01/00."""

    return encode_frame(GROUP_SYSTEM, OP_BT_POWER, bytes((0x00, 1 if on else 0)))


def cmd_query_bt_power() -> bytes:
    """``REQUEST_CURRENT_BT_POWER_MODE`` — FF 08 03 9D 10 00."""

    return encode_frame(GROUP_SYSTEM, OP_BT_POWER, b"\x10\x00")


def cmd_audio_mode(mode: int = 2) -> bytes:
    """``AUDIO_CURRENT_MODE`` — FF 0A 03 DA 00 <mode> (1 EQ, 2 settings, 3 DJ, 5 football)."""

    return encode_frame(GROUP_AUDIO, OP_AUDIO_EFFECT, bytes((0x00, mode & 0xFF)))


def cmd_tone_eq() -> bytes:
    """``CURRENT_MODE_TONE`` — FF 0A 03 DA 00 06 (GIGA/party EQ read)."""

    return encode_frame(GROUP_AUDIO, OP_AUDIO_EFFECT, b"\x00\x06")


# Experimental commands that exist in the catalogue but are *not* exposed as
# supported HW-K450 features until validated on hardware.  Kept here for a
# future, explicitly opt-in diagnostics mode.
def cmd_woofer_toggle() -> bytes:
    """``WOOFER`` — FF 0A 03 DA 24 00 (SAT/GIGA remote, K450 support unproven)."""

    return encode_frame(GROUP_AUDIO, OP_AUDIO_EFFECT, b"\x24\x00")


def cmd_sound_mode_toggle() -> bytes:
    """``SOUND_MODE`` — FF 0A 03 DA 20 00 (SAT/GIGA remote, K450 support unproven)."""

    return encode_frame(GROUP_AUDIO, OP_AUDIO_EFFECT, b"\x20\x00")


def cmd_surround_mode_toggle() -> bytes:
    """``SURROUND_MODE`` — FF 0A 03 DA 30 00 (SAT/GIGA remote, K450 support unproven)."""

    return encode_frame(GROUP_AUDIO, OP_AUDIO_EFFECT, b"\x30\x00")


def cmd_night_mode_toggle() -> bytes:
    """``NIGHT_MODE`` — FF 0A 03 DA 25 00 (SAT/GIGA remote, K450 support unproven)."""

    return encode_frame(GROUP_AUDIO, OP_AUDIO_EFFECT, b"\x25\x00")


# ---------------------------------------------------------------------------
# Response decoding
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceChanged:
    source: int
    extra: int | None = None
    from_query: bool = False  # filled by driver, not part of the wire data

    @property
    def tuner_is_am(self) -> bool:
        return self.source == Source.TUNER and self.extra == 1


@dataclass(frozen=True, slots=True)
class VolumeReported:
    current: int
    maximum: int


@dataclass(frozen=True, slots=True)
class MuteReported:
    muted: bool


@dataclass(frozen=True, slots=True)
class BtPowerReported:
    on: bool


@dataclass(frozen=True, slots=True)
class SystemInfo:
    product: int
    model_name: str | None = None
    module_id: int | None = None
    flags: int | None = None
    buyer_code: int | None = None
    mpec_version: int | None = None
    volume_step: int | None = None
    tuner_support_am: bool | None = None
    usb_count: int | None = None
    aux_count: int | None = None
    fm_freq_step: int | None = None
    am_freq_step: int | None = None

    @property
    def is_soundbar(self) -> bool:
        return self.product == 1


@dataclass(frozen=True, slots=True)
class PowerOffNotice:
    """``FF 08 LL 01 00``: the bar announced a power-off / end of session."""


@dataclass(frozen=True, slots=True)
class PlaybackAck:
    kind: str  # "next" or "previous"


@dataclass(frozen=True, slots=True)
class RepeatReported:
    raw: int
    mode: str


@dataclass(frozen=True, slots=True)
class PlaybackStatus:
    status: int
    playing: bool
    disc_status: int | None = None
    source: str = "play_status"


@dataclass(frozen=True, slots=True)
class AudioEffect:
    eq_mode: int
    giga_sound: int
    dj_effect_1_mode: int
    dj_effect_1_value: int
    panning_mode: int
    panning_value: int
    football: int
    eq_bands: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class NowPlayingTime:
    total_ms: int
    position_ms: int


@dataclass(frozen=True, slots=True)
class UnknownResponse:
    group: int
    opcode: int
    data: bytes


ResponseEvent = (
    SourceChanged
    | VolumeReported
    | MuteReported
    | BtPowerReported
    | SystemInfo
    | PowerOffNotice
    | PlaybackAck
    | RepeatReported
    | PlaybackStatus
    | AudioEffect
    | NowPlayingTime
    | UnknownResponse
)


def decode_system_info(data: bytes) -> SystemInfo | None:
    if len(data) < 4:
        return None
    product = data[3]
    if product == 0:
        if len(data) < 9:
            return None
        flags = data[5]
        return SystemInfo(
            product=0,
            module_id=data[4],
            flags=flags,
            buyer_code=data[6],
            mpec_version=int.from_bytes(data[7:9], "big"),
            volume_step=30 if flags & 0x01 else 50,
            tuner_support_am=bool(flags & 0x02),
            usb_count=2 if flags & 0x04 else 1,
            aux_count=2 if flags & 0x10 else 1,
            fm_freq_step=100 if flags & 0x20 else 50,
            am_freq_step=10 if flags & 0x40 else 9,
        )
    if product == 1:
        name_bytes = data[4:]
        end = name_bytes.find(b"|")
        if end >= 0:
            name_bytes = name_bytes[:end]
        name = name_bytes.decode("utf-8", errors="replace").strip("\x00 \t\r\n")
        return SystemInfo(product=1, model_name=name)
    return SystemInfo(product=product)


def decode_audio_effect(data: bytes) -> AudioEffect | None:
    if len(data) < 10:
        return None
    eq_mode, giga, dj1, dj2, football = data[:5]
    bands = tuple(value - 6 for value in data[5:10])
    return AudioEffect(
        eq_mode=eq_mode,
        giga_sound=giga,
        dj_effect_1_mode=dj1 & 0x07,
        dj_effect_1_value=(dj1 >> 3) - 15,
        panning_mode=dj2 & 0x07,
        panning_value=(dj2 >> 3) - 15,
        football=football,
        eq_bands=bands,
    )


def decode_response(frame: Frame) -> ResponseEvent | None:
    """Decode a known response frame.

    Returns ``None`` for malformed payloads or headers that are not part of the
    supported subset.  Unknown frames should be logged raw by the driver.
    """

    g, o, d = frame.group, frame.opcode, frame.data
    if g == GROUP_REMOTE and o == OP_SWITCH_SOURCE:
        if len(d) < 1:
            return None
        extra = d[1] if frame.length == 3 and len(d) >= 2 else None
        return SourceChanged(source=d[0], extra=extra)
    if g == GROUP_REMOTE and o == OP_VOLUME:
        if len(d) < 3:
            return None
        return VolumeReported(current=d[1], maximum=d[2])
    if g == GROUP_REMOTE and o == OP_MUTE:
        if len(d) < 2:
            return None
        return MuteReported(muted=bool(d[1]))
    if g == GROUP_REMOTE and o == OP_REPEAT:
        if len(d) < 1:
            return None
        raw = d[0]
        return RepeatReported(raw=raw, mode=REPEAT_LABELS.get(raw, "unknown"))
    if g == GROUP_REMOTE and o in (OP_NEXT, OP_PREV):
        if len(d) < 1 or d[0] != 0:
            return None
        return PlaybackAck(kind="next" if o == OP_NEXT else "previous")
    if g == GROUP_SYSTEM and o == OP_BT_POWER:
        if len(d) < 2:
            return None
        return BtPowerReported(on=d[1] != 0)
    if g == GROUP_SYSTEM and o == OP_APP:
        if len(d) >= 1 and d[0] == 0:
            return PowerOffNotice()
        return None
    if g == GROUP_SYSTEM and o == OP_SYSTEM_INFO:
        return decode_system_info(d)
    if g == GROUP_AUDIO and o == OP_AUDIO_EFFECT:
        return decode_audio_effect(d)
    if g == GROUP_MEDIA and o == 0x83:
        if len(d) < 2:
            return None
        status = d[1]
        return PlaybackStatus(
            status=status,
            playing=((status >> 5) & 0x03) == 1,
            disc_status=(status >> 2) & 0x07,
            source="cur_play_status",
        )
    if g == GROUP_MEDIA and o == 0x85:
        if len(d) < 2:
            return None
        return PlaybackStatus(status=d[1], playing=d[1] != 0, source="playback_status")
    if g == GROUP_MEDIA and o == 0x82:
        if len(d) < 6:
            return None
        total = (d[0] * 3600 + d[1] * 60 + d[2]) * 1000
        position = (d[3] * 3600 + d[4] * 60 + d[5]) * 1000
        return NowPlayingTime(total_ms=total, position_ms=position)
    return None


__all__ = [
    "AudioEffect",
    "BtPowerReported",
    "DEFAULT_SOURCE_IDS",
    "Frame",
    "FrameParser",
    "MuteReported",
    "NowPlayingTime",
    "PlaybackAck",
    "PlaybackStatus",
    "PowerOffNotice",
    "REPEAT_LABELS",
    "RepeatReported",
    "SOURCE_ALIASES",
    "SOURCE_DISPLAY",
    "SOURCE_LABELS",
    "Source",
    "SourceChanged",
    "SystemInfo",
    "UnknownResponse",
    "VolumeReported",
    "cmd_app_end",
    "cmd_app_start",
    "cmd_audio_mode",
    "cmd_bt_power",
    "cmd_get_source",
    "cmd_mute_toggle",
    "cmd_next",
    "cmd_night_mode_toggle",
    "cmd_play_pause",
    "cmd_power_off",
    "cmd_previous",
    "cmd_query_bt_power",
    "cmd_query_mute",
    "cmd_query_repeat",
    "cmd_query_volume",
    "cmd_repeat_mode",
    "cmd_repeat_toggle",
    "cmd_scan_ff",
    "cmd_scan_fr",
    "cmd_sound_mode_toggle",
    "cmd_source_next",
    "cmd_stop",
    "cmd_surround_mode_toggle",
    "cmd_switch_source",
    "cmd_tone_eq",
    "cmd_volume_down",
    "cmd_volume_up",
    "cmd_woofer_toggle",
    "decode_response",
    "encode_frame",
    "label_to_source",
    "parse_source",
    "source_display_label",
    "source_label",
    "xor_checksum",
]
