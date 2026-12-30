from __future__ import annotations

import pytest

from samsung_soundbar_bridge import protocol as p


def test_frames_match_reverse_engineering():
    expected = {
        "app_start": (p.cmd_app_start(), "FF 08 02 01 01"),
        "app_end": (p.cmd_app_end(), "FF 08 02 01 00"),
        "din": (p.cmd_switch_source(p.Source.DIN), "FF 0B 02 67 01"),
        "a2dp": (p.cmd_switch_source(p.Source.MOBILE), "FF 0B 02 67 06"),
        "hdmi": (p.cmd_switch_source(p.Source.HDMI), "FF 0B 02 67 04"),
        "aux": (p.cmd_switch_source(p.Source.AUX), "FF 0B 02 67 13"),
        "usb": (p.cmd_switch_source(p.Source.USB), "FF 0B 02 67 03"),
        "source_next": (p.cmd_source_next(), "FF 0B 03 67 90 00"),
        "get_source": (p.cmd_get_source(), "FF 0B 03 67 A0 00"),
        "power_off": (p.cmd_power_off(), "FF 0B 02 20 01"),
        "volume_up": (p.cmd_volume_up(), "FF 0B 03 7F 01 01"),
        "volume_down": (p.cmd_volume_down(), "FF 0B 03 7F 01 00"),
        "query_volume": (p.cmd_query_volume(), "FF 0B 02 7F 00"),
        "mute": (p.cmd_mute_toggle(), "FF 0B 02 74 00"),
        "query_mute": (p.cmd_query_mute(), "FF 0B 03 74 10 00"),
        "play_pause": (p.cmd_play_pause(), "FF 0B 02 04 00"),
        "stop": (p.cmd_stop(), "FF 0B 02 03 01"),
        "next": (p.cmd_next(), "FF 0B 02 05 00"),
        "previous": (p.cmd_previous(), "FF 0B 02 06 00"),
        "scan_ff": (p.cmd_scan_ff(), "FF 0B 02 07 00"),
        "scan_fr": (p.cmd_scan_fr(), "FF 0B 02 08 00"),
        "repeat_toggle": (p.cmd_repeat_toggle(), "FF 0B 03 19 00 00"),
        "repeat_query": (p.cmd_query_repeat(), "FF 0B 03 19 10 00"),
        "repeat_all": (p.cmd_repeat_mode("all"), "FF 0B 02 19 09"),
        "repeat_off": (p.cmd_repeat_mode("off"), "FF 0B 02 19 07"),
        "bt_on": (p.cmd_bt_power(True), "FF 08 03 9D 00 01"),
        "bt_off": (p.cmd_bt_power(False), "FF 08 03 9D 00 00"),
        "bt_query": (p.cmd_query_bt_power(), "FF 08 03 9D 10 00"),
        "woofer_experimental": (p.cmd_woofer_toggle(), "FF 0A 03 DA 24 00"),
        "sound_mode_experimental": (p.cmd_sound_mode_toggle(), "FF 0A 03 DA 20 00"),
        "surround_experimental": (p.cmd_surround_mode_toggle(), "FF 0A 03 DA 30 00"),
        "night_experimental": (p.cmd_night_mode_toggle(), "FF 0A 03 DA 25 00"),
    }
    for name, (raw, hex_expected) in expected.items():
        assert raw.hex(" ").upper() == hex_expected, name


def test_switch_source_two_args_and_validation():
    assert p.cmd_switch_source(p.Source.TUNER, 1).hex(" ").upper() == "FF 0B 03 67 12 01"
    with pytest.raises(ValueError):
        p.cmd_switch_source(256)
    with pytest.raises(ValueError):
        p.encode_frame(0x0B, 0x67, b"x" * 255)


def test_source_parsing_and_labels():
    assert p.parse_source("D.IN") is p.Source.DIN
    assert p.parse_source("bluetooth") is p.Source.MOBILE
    assert p.parse_source("optical") is p.Source.DIN
    assert p.parse_source(19) is p.Source.AUX
    assert p.source_display_label(p.Source.MOBILE) == "Bluetooth"
    assert p.source_display_label(p.Source.DIN) == "D.IN"
    assert p.source_display_label(99) == "unknown (99)"
    assert p.source_display_label(None) == "unknown"
    assert p.label_to_source("D.IN") is p.Source.DIN
    assert p.label_to_source("Bluetooth") is p.Source.MOBILE
    assert p.label_to_source("nope") is None
    with pytest.raises(ValueError):
        p.parse_source("does-not-exist")


def test_frame_parser_handles_chunks_noise_and_multiple_frames():
    parser = p.FrameParser()
    a = p.cmd_switch_source(p.Source.DIN)
    b = p.encode_frame(p.GROUP_REMOTE, p.OP_VOLUME, bytes([0, 20, 50]))
    # Noise without 0xFF, split chunks, and two frames in one chunk.
    assert parser.feed(b"\x00\x01\x02") == []
    frames = parser.feed(a + b[:2])
    assert [f.to_bytes() for f in frames] == [a]
    assert parser.feed(b[2:3]) == []
    frames = parser.feed(b[3:] + a)
    assert [f.to_bytes() for f in frames] == [b, a]
    assert parser.buffered_bytes == 0


def test_frame_parser_uses_length_not_start_byte_scan_for_payload_ff():
    # Volume response payload contains 0xFF; parser must not split there.
    frame = p.encode_frame(p.GROUP_REMOTE, p.OP_VOLUME, bytes([0xFF, 1, 50]))
    parser = p.FrameParser()
    got = parser.feed(frame + p.cmd_query_volume())
    assert len(got) == 2
    assert got[0].data == bytes([0xFF, 1, 50])
    assert got[1].to_bytes() == p.cmd_query_volume()


def test_frame_parser_resyncs_on_invalid_length():
    parser = p.FrameParser()
    bad = bytes([0xFF, 0x0B, 0x00, 0x67])
    good = p.cmd_query_volume()
    frames = parser.feed(bad + good)
    assert [f.to_bytes() for f in frames] == [good]


def test_decode_source_response_with_extra():
    frame = p.Frame(group=p.GROUP_REMOTE, opcode=p.OP_SWITCH_SOURCE, data=bytes([p.Source.TUNER, 1]), length=3)
    event = p.decode_response(frame)
    assert isinstance(event, p.SourceChanged)
    assert event.source == 18
    assert event.tuner_is_am is True
    short = p.Frame(group=p.GROUP_REMOTE, opcode=p.OP_SWITCH_SOURCE, data=bytes([p.Source.DIN]), length=2)
    assert p.decode_response(short) == p.SourceChanged(source=1, extra=None)


def test_decode_queries():
    vol = p.decode_response(p.Frame(0x0B, 0x7F, bytes([0, 23, 50]), 4))
    assert vol == p.VolumeReported(current=23, maximum=50)
    mute = p.decode_response(p.Frame(0x0B, 0x74, bytes([0, 1]), 3))
    assert mute == p.MuteReported(muted=True)
    bt = p.decode_response(p.Frame(0x08, 0x9D, bytes([0, 1]), 3))
    assert bt == p.BtPowerReported(on=True)
    repeat = p.decode_response(p.Frame(0x0B, 0x19, bytes([9]), 2))
    assert repeat == p.RepeatReported(raw=9, mode="all")
    assert p.decode_response(p.Frame(0x0B, 0x05, b"\x00", 2)) == p.PlaybackAck(kind="next")
    assert p.decode_response(p.Frame(0x0B, 0x06, b"\x00", 2)) == p.PlaybackAck(kind="previous")


def test_decode_system_info_soundbar_and_giga():
    name = b"HW-K450"
    data = b"\x00\x00\x00\x01" + name
    frame = p.Frame(0x08, 0x64, data, 1 + len(data))
    info = p.decode_response(frame)
    assert isinstance(info, p.SystemInfo)
    assert info.is_soundbar and info.model_name == "HW-K450"
    # "|" terminator
    data2 = b"\x00\x00\x00\x01HW-K450|extra"
    info2 = p.decode_response(p.Frame(0x08, 0x64, data2, 1 + len(data2)))
    assert isinstance(info2, p.SystemInfo) and info2.model_name == "HW-K450"
    # GIGA product 0: 3 ignored + product + module + flags + buyer + MPEC BE
    giga = b"\x00\x00\x00\x00\x07" + bytes([0x01 | 0x02 | 0x04 | 0x10 | 0x20]) + bytes([0x05, 0x01, 0x02])
    info3 = p.decode_response(p.Frame(0x08, 0x64, giga, 1 + len(giga)))
    assert isinstance(info3, p.SystemInfo)
    assert info3.product == 0 and info3.module_id == 7 and info3.volume_step == 30
    assert info3.tuner_support_am and info3.usb_count == 2 and info3.aux_count == 2
    assert info3.fm_freq_step == 100 and info3.am_freq_step == 9 and info3.mpec_version == 0x0102


def test_decode_power_off_and_playback_and_audio_effect():
    assert p.decode_response(p.Frame(0x08, 0x01, b"\x00", 2)) == p.PowerOffNotice()
    assert p.decode_response(p.Frame(0x08, 0x01, b"\x01", 2)) is None
    status_raw = (1 << 5) | (2 << 2)
    status = p.decode_response(p.Frame(0x0D, 0x83, bytes([0, status_raw]), 3))
    assert isinstance(status, p.PlaybackStatus) and status.playing is True and status.disc_status == 2
    # audio data: eq mode 2, giga 1, dj1 (mode 3, value 2 => (2+15)<<3|3=139), dj2 (mode 1, value -1 => 14<<3|1=113), football 0, bands raw [0,6,12,...]
    dj1 = ((2 + 15) << 3) | 3
    dj2 = ((0 + 15) << 3) | 1
    data = bytes([2, 1, dj1, dj2, 0, 0, 6, 12, 6, 0])
    effect = p.decode_response(p.Frame(0x0A, 0xDA, data, 1 + len(data)))
    assert isinstance(effect, p.AudioEffect)
    assert effect.eq_mode == 2 and effect.giga_sound == 1 and effect.football == 0
    assert effect.dj_effect_1_mode == 3 and effect.dj_effect_1_value == 2
    assert effect.panning_mode == 1 and effect.panning_value == 0
    assert effect.eq_bands == (-6, 0, 6, 0, -6)


def test_decode_now_playing_time_and_malformed():
    t = p.decode_response(p.Frame(0x0D, 0x82, bytes([1, 2, 3, 0, 1, 5]), 7))
    assert t == p.NowPlayingTime(total_ms=3723000, position_ms=65000)
    assert p.decode_response(p.Frame(0x0B, 0x7F, b"\x00")) is None
    assert p.decode_response(p.Frame(0x0B, 0x99, b"\x00")) is None
    assert p.decode_response(p.Frame(0x08, 0x64, b"\x00\x00")) is None


def test_xor_checksum():
    assert p.xor_checksum([0x03, 0x00, 0x05, 0x00, 0x00]) == 0x06
    assert p.xor_checksum([]) == 0
