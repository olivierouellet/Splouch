"""Wire-level checks for the decoders that have no recording to replay.

The CTS Gen6 is covered by real captures in `test_console_recordings.py`. The others
have never been near a deck here, so these pin them to their upstream references
instead: the Gen7 to `fabriziobertocci/coloradoScoreboard`, the Quantum to the OSM6
layout in `hakostra/swimming-scoreboard`, the Omnisport 2000 to Daktronics'
`OS2-Swimming.itf` and the packets in xy-kao.com's published RTD dump. Each test is one thing the decoder used to
get wrong.
"""

import os
import re

import pytest

from console_decoders import decoder_config
from console_decoders.cts_gen7 import _MAPPINGS, CTSGen7Decoder, _rot_l, _rot_r
from console_decoders.omnisport_2000 import Omnisport2000Decoder
from console_decoders.quantum import QuantumDecoder
from console_decoders.swiss_timing_ares21 import Ares21Decoder

# ── CTS Gen7 ──────────────────────────────────────────────────────────────────


def _gen7_encode(header: int, payload: list[int]) -> list[int]:
    """One Gen7 packet as it is on the wire: the decoder's remap, run backwards.

    The cipher is an XOR keyed on the header and the decoded length, so encoding is
    the same walk with plain and cipher text swapped.
    """
    plain = [len(payload), *payload]
    plain.append((header + sum(plain)) & 0x7F)
    mapper = _MAPPINGS[header & 31]
    odd = header % 2 == 1
    out = [header, plain[0] ^ (mapper & 0x7F)]
    for i, p in enumerate(plain[1:], start=1):
        rot = (plain[0] * i) & 0xFFFFFFFF
        key = (_rot_r(mapper, rot) if odd else _rot_l(mapper, rot)) & 0x7F
        out.append(p ^ key)
    return out


def _gen7_digits(pairs: list[tuple[int, str]]) -> list[int]:
    """(descriptor, char) pairs → the descriptor/value byte stream of one module."""
    return [b for desc, ch in pairs for b in (desc, ord(ch))]


def _gen7_feed(decoder: CTSGen7Decoder, stream: list[int]) -> dict:
    updates: dict = {}
    # A trailing header flushes the last real packet, as the next one would live.
    for b in [*stream, 0x80]:
        if decoder.is_packet_start(b, []):
            updates.update(decoder.feed([]))
    return updates


def test_gen7_digits_land_in_the_module_the_header_names():
    """The header byte is the module number; skipping it put every lane in module 0."""
    d = CTSGen7Decoder({"num_lanes": 8})
    lane3 = _gen7_digits(
        [
            (2, " "),
            (3, "1"),
            (4, " "),
            (5, "1"),
            (6 | 0x40, "0"),
            (7 | 0x40, "2"),
            (8, "3"),
            (9, "4"),
        ]
    )
    updates = _gen7_feed(d, _gen7_encode(0x83, lane3))
    assert updates["lane_time3"] == "1:02.34"
    assert updates["lane_place3"] == "1"
    assert "running_time" not in updates


def test_gen7_lanes_11_and_12_read_modules_0x17_and_0x18():
    """Lanes 11-12 sit on modules 0x17/0x18 (F1034 p.47); the decoder stopped at 10."""
    d = CTSGen7Decoder({"num_lanes": 12})
    lane = _gen7_digits(
        [(3, "2"), (5, "1"), (6 | 0x40, "0"), (7 | 0x40, "2"), (8, "3"), (9, "4")]
    )
    eleven = _gen7_feed(d, _gen7_encode(0x80 | 0x17, lane))
    assert eleven["lane_time11"] == "1:02.34"
    assert eleven["lane_place11"] == "2"
    twelve = _gen7_feed(d, _gen7_encode(0x80 | 0x18, lane))
    assert twelve["lane_time12"] == "1:02.34"
    assert "lane_time11" not in twelve


def test_gen7_lanes_past_the_pool_ignore_their_modules():
    d = CTSGen7Decoder({"num_lanes": 10})
    lane = _gen7_digits(
        [(3, "1"), (5, "1"), (6 | 0x40, "0"), (7 | 0x40, "2"), (8, "3"), (9, "4")]
    )
    updates = _gen7_feed(d, _gen7_encode(0x80 | 0x17, lane))
    assert not any(k.endswith(("11", "12")) for k in updates)


_GEN7_CLOCK = [(4, " "), (5, "9"), (6 | 0x40, "4"), (7 | 0x40, "2"), (8, "1"), (9, "5")]


def test_gen7_blank_with_time_of_day_puts_no_time_in_lane_3():
    """Blank (with Time of Day) puts the clock on module 03 too (F1034 p.22)."""
    d = CTSGen7Decoder({"num_lanes": 8})
    _gen7_feed(d, _gen7_encode(0x80 | 0x16, _gen7_digits(_GEN7_CLOCK)))
    updates = _gen7_feed(d, _gen7_encode(0x83, _gen7_digits(_GEN7_CLOCK)))
    assert updates.get("lane_time3", "") == ""
    assert d.get_lane_time(3) == ""


def test_gen7_time_of_day_arriving_after_lane_3_clears_it():
    d = CTSGen7Decoder({"num_lanes": 8})
    first = _gen7_feed(d, _gen7_encode(0x83, _gen7_digits(_GEN7_CLOCK)))
    assert first["lane_time3"]
    updates = _gen7_feed(d, _gen7_encode(0x80 | 0x16, _gen7_digits(_GEN7_CLOCK)))
    assert updates["lane_time3"] == ""


def test_gen7_a_placed_time_equal_to_the_clock_is_kept():
    d = CTSGen7Decoder({"num_lanes": 8})
    _gen7_feed(d, _gen7_encode(0x80 | 0x16, _gen7_digits(_GEN7_CLOCK)))
    placed = _gen7_digits([(3, "1"), *_GEN7_CLOCK])
    updates = _gen7_feed(d, _gen7_encode(0x83, placed))
    assert updates["lane_time3"] == "9:42.15"


def test_gen7_a_racing_lane_equal_to_the_clock_is_kept():
    d = CTSGen7Decoder({"num_lanes": 8})
    _gen7_feed(d, _gen7_encode(0x80 | 0x16, _gen7_digits(_GEN7_CLOCK)))
    _gen7_feed(d, _gen7_encode(0x80, _gen7_digits(_GEN7_CLOCK)))  # running time
    updates = _gen7_feed(d, _gen7_encode(0x83 | 0x40, _gen7_digits(_GEN7_CLOCK)))
    assert updates["lane_time3"] == "9:42.15"
    assert updates["lane_running3"] is True


def test_gen7_lane_time_without_a_time_of_day_is_kept():
    d = CTSGen7Decoder({"num_lanes": 8})
    updates = _gen7_feed(d, _gen7_encode(0x83, _gen7_digits(_GEN7_CLOCK)))
    assert updates["lane_time3"] == "9:42.15"


def test_cts_gen7_reads_event_heat_from_module_0d_when_swapped():
    swapped = {"console_options": {"cts_gen7_serial": {"cts_event_module": "0D"}}}
    d = CTSGen7Decoder(decoder_config("cts_gen7_serial", swapped))
    digits = _gen7_digits([(1, "3"), (7, "2")])
    assert "event_changed" not in _gen7_feed(d, _gen7_encode(0x8C, digits))
    assert _gen7_feed(d, _gen7_encode(0x8D, digits))["event_changed"] == (3, 2)
    normal = CTSGen7Decoder(decoder_config("cts_gen7_serial", {}))
    assert _gen7_feed(normal, _gen7_encode(0x8C, digits))["event_changed"] == (3, 2)


def test_gen7_posted_by_place_lands_on_each_swimmers_lane():
    """Lane Module Order = Place: module 1 holds the winner, lane in digits 0-1."""
    d = CTSGen7Decoder({"num_lanes": 4})
    line1 = _gen7_digits(
        [
            (1, "3"),
            (3, "1"),
            (5, "1"),
            (6 | 0x40, "0"),
            (7 | 0x40, "1"),
            (8, "1"),
            (9, "1"),
        ]
    )
    updates = _gen7_feed(d, _gen7_encode(0x81, line1))
    assert updates["lane_time3"] == "1:01.11" and updates["lane_place3"] == "1"
    assert "lane_time1" not in updates


def test_gen7_diagnostics_letters_change_no_lane():
    d = CTSGen7Decoder({"num_lanes": 4})
    real = _gen7_digits(
        [(3, "1"), (5, "1"), (6 | 0x40, "0"), (7 | 0x40, "2"), (8, "3"), (9, "4")]
    )
    _gen7_feed(d, _gen7_encode(0x82, real))
    diag = _gen7_digits([(3, "n"), (5, "P"), (6, "A"), (8, "F"), (9, "E")])
    updates = _gen7_feed(d, _gen7_encode(0x82, diag))
    assert not any(k.startswith("lane_") for k in updates)
    assert d.get_lane_time(2) == "1:02.34"


def test_gen7_self_test_changes_no_lane():
    d = CTSGen7Decoder({"num_lanes": 4})
    lit = _gen7_digits([(d_, "8") for d_ in range(10)])
    for mod in range(1, 5):
        updates = _gen7_feed(d, _gen7_encode(0x80 | mod, lit))
        assert not any(k.startswith("lane_") for k in updates), mod
    assert "running_time" not in _gen7_feed(d, _gen7_encode(0x80, lit))


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _gen7_lap_race(cfg, stops):
    """Lane 1 swims; each (stop, go) pair is seconds stopped, None = the finish."""
    d = CTSGen7Decoder({"num_lanes": 2, **cfg})
    clock = _Clock()
    d.clock = clock
    split = _gen7_digits(
        [(5, "3"), (6 | 0x40, "0"), (7 | 0x40, "1"), (8, "2"), (9, "3")]
    )
    counts = []
    _gen7_feed(d, _gen7_encode(0x80 | 0x40 | 1, split))  # start: lane 1 racing
    for held in stops:
        clock.t += 30
        u = _gen7_feed(d, _gen7_encode(0x81, split))  # touch: univ off, split shown
        counts.append(u.get("lane_splits1"))
        if held is None:
            break
        clock.t += held
        u = _gen7_feed(d, _gen7_encode(0x80 | 0x40 | 1, split))  # goes on
        counts.append(u.get("lane_splits1"))
    return d, counts


def test_gen7_counts_a_length_at_each_touch_and_the_finish():
    d, counts = _gen7_lap_race({"touchpad_sides": 2}, [5, 5, 5, None])
    assert counts == [1, None, 2, None, 3, None, 4]
    assert d.reset_lanes()["lane_splits1"] == 0
    assert d.adjust_splits(1, 1) == 1


def test_gen7_a_stop_timed_on_a_replays_clock_is_no_flicker():
    """A replay lends the decoder its own clock (`ConsoleDecoder.clock`). A lane that
    stopped under it and goes on under the wall's again stopped for real: across the
    two clocks the gap reads negative, which took the length back as a flicker."""
    d = CTSGen7Decoder({"num_lanes": 2, "touchpad_sides": 2})
    split = _gen7_digits(
        [(5, "3"), (6 | 0x40, "0"), (7 | 0x40, "1"), (8, "2"), (9, "3")]
    )
    d.clock = lambda: 1_797_084_635.0  # a replay's: the recording's own time
    _gen7_feed(d, _gen7_encode(0x80 | 0x40 | 1, split))  # lane 1 racing
    assert _gen7_feed(d, _gen7_encode(0x81, split))["lane_splits1"] == 1  # touch
    d.clock = lambda: 512.0  # the wall's again
    assert "lane_splits1" not in _gen7_feed(d, _gen7_encode(0x80 | 0x40 | 1, split))


def test_gen7_one_end_pads_count_in_twos():
    _, counts = _gen7_lap_race({"touchpad_sides": 1}, [5, None])
    assert counts == [2, None, 4]


def test_gen7_a_flicker_is_no_touch():
    _, counts = _gen7_lap_race(
        {"touchpad_sides": 2, "split_min_duration": 1.0}, [0.3, None]
    )
    assert counts == [1, 0, 1]


def test_gen7_reads_lengths_record_from_module_0b():
    d = CTSGen7Decoder({"num_lanes": 2})
    u = _gen7_feed(d, _gen7_encode(0x8B, _gen7_digits([(0, "1"), (1, "2")])))
    assert u["length_record"] == "12"


def _gen7_pool_packet(pool: int, header: int, digits: list[int]) -> list[int]:
    """A multi-pool packet: 0x9F, subtype 0x11, the pool, then a module packet
    under its own remap — the module header without its high bit, which the
    decoder restores."""
    inner = _gen7_encode(header, digits)
    return _gen7_encode(0x9F, [0x11, pool, header & 0x7F, *inner[1:]])


_LANE3 = _gen7_digits(
    [(3, "1"), (5, "1"), (6 | 0x40, "0"), (7 | 0x40, "2"), (8, "3"), (9, "4")]
)


@pytest.mark.parametrize(
    ("setting", "pool", "decoded"),
    [(None, 1, True), (None, 2, False), ("2", 2, True), ("2", 1, False)],
)
def test_gen7_decodes_only_its_pool(setting, pool, decoded):
    cfg = (
        {"console_options": {"cts_gen7_serial": {"gen7_pool": setting}}}
        if setting
        else {}
    )
    d = CTSGen7Decoder({"num_lanes": 4, **decoder_config("cts_gen7_serial", cfg)})
    updates = _gen7_feed(d, _gen7_pool_packet(pool, 0x83, _LANE3))
    assert (updates.get("lane_time3") == "1:02.34") is decoded


def test_gen7_plain_packets_decode_whatever_the_pool():
    d = CTSGen7Decoder(
        decoder_config(
            "cts_gen7_serial",
            {"console_options": {"cts_gen7_serial": {"gen7_pool": "2"}}},
        )
    )
    assert _gen7_feed(d, _gen7_encode(0x83, _LANE3))["lane_time3"] == "1:02.34"


def test_gen7_place_keeps_both_digits():
    d = CTSGen7Decoder({"num_lanes": 10})
    updates = _gen7_feed(d, _gen7_encode(0x8A, _gen7_digits([(2, "1"), (3, "0")])))
    assert updates["lane_place10"] == "10"


def test_gen7_event_number_reads_digits_1_3_4():
    """Upstream GetDigits(12, 1, 3) steps over digit 2."""
    d = CTSGen7Decoder({"num_lanes": 8})
    module12 = _gen7_digits(
        [(1, "1"), (2, "9"), (3, "2"), (4, "3"), (7, " "), (8, " "), (9, "4")]
    )
    updates = _gen7_feed(d, _gen7_encode(0x8C, module12))
    assert updates["event_changed"] == (123, 4)


def test_gen7_running_time_under_a_minute_has_no_leading_colon():
    d = CTSGen7Decoder({"num_lanes": 8})
    module0 = _gen7_digits([(4, " "), (5, " "), (6, "1"), (7, "2"), (8, "3")])
    assert _gen7_feed(d, _gen7_encode(0x80, module0))["running_time"] == "12.3"


def test_gen7_zero_bytes_reach_the_decoder(monkeypatch):
    """0x00 is a legal cipher byte; the worker used to drop it and break the remap."""
    import state
    import worker

    d = CTSGen7Decoder({"num_lanes": 8})
    seen: list[dict] = []
    monkeypatch.setattr(state, "_decoder", d, raising=False)
    monkeypatch.setattr(worker, "_handle_packet", lambda buf: seen.append(d.feed(buf)))

    # Find a lane packet whose ciphertext carries a 0x00.
    candidates = (
        (lane, _gen7_encode(0x80 | lane, _gen7_digits([(dig, ch)])))
        for lane in range(1, 9)
        for dig in range(4, 10)
        for ch in "0123456789"
    )
    lane, stream = next((ln, s) for ln, s in candidates if 0 in s)

    buf: list[int] = []
    for b in [*stream, 0x80]:
        buf = worker._ingest_byte(b, buf)
    assert any(f"lane_time{lane}" in u for u in seen)


# ── Quantum ───────────────────────────────────────────────────────────────────

_SOH, _STX, _EOT, _HOME, _LF = 0x01, 0x02, 0x04, 0x08, 0x0A


def _osm6(a: str, b: str, lane: str, lap: str, rank: str, time: str) -> list[int]:
    """One pt1 + pt2 pair for event 3, heat 2."""
    pt1 = f"{a}{b} ?? 400302  {rank:>2}".encode()
    pt2 = bytes([_LF]) + f"{lane}{lap:>2}".encode() + bytes([_STX])
    pt2 += f"{time:>11} ".encode()
    head = [_SOH, _STX, _HOME]
    return [*head, *pt1, _EOT, *head, *pt2, _EOT]


def _quantum_feed(d: QuantumDecoder, stream: list[int]) -> dict:
    updates: dict = {}
    buf: list[int] = []
    for b in [*stream, _SOH]:
        if d.is_packet_start(b, buf) and buf:
            updates.update(d.feed(buf))
            buf = []
        buf.append(b)
    return updates


def test_quantum_button_only_finish_stops_the_lane():
    d = QuantumDecoder({"num_lanes": 8})
    _quantum_feed(d, _osm6("0", " ", "?", "0", "", ""))
    _quantum_feed(d, _osm6("2", "S", "1", "0", "0", "14:17:55.26"))
    updates = _quantum_feed(d, _osm6("2", "B", "4", "4", "2", "1:22.07"))
    assert updates["lane_time4"] == "1:22.07"
    assert updates["lane_running4"] is False


def test_quantum_finish_without_a_time_stops_the_lane():
    d = QuantumDecoder({"num_lanes": 8})
    _quantum_feed(d, _osm6("2", "S", "1", "0", "0", "14:17:55.26"))
    updates = _quantum_feed(d, _osm6("2", "A", "5", "4", "", ""))
    assert updates["lane_running5"] is False
    assert not any(k.startswith(("lane_time", "lane_place")) for k in updates)


def test_quantum_frame_with_bytes_after_eot_still_decodes():
    d = QuantumDecoder({"num_lanes": 8})
    _quantum_feed(d, _osm6("2", "S", "1", "0", "0", "14:17:55.26"))
    stream = _osm6("2", "A", "3", "4", "1", "58.21")
    stream = [*stream, 0x0D, 0x0A]
    assert _quantum_feed(d, stream)["lane_time3"] == "58.21"


def test_quantum_same_heat_readied_again_clears_lanes_for_the_reswim():
    d = QuantumDecoder({"num_lanes": 8})
    _quantum_feed(d, _osm6("0", " ", "?", "0", "", ""))
    d.set_seed_times({1: "1:00.00"})
    _quantum_feed(d, _osm6("2", "S", "1", "0", "0", "14:17:55.26"))
    _quantum_feed(d, _osm6("2", "A", "3", "4", "1", "58.21"))
    updates = _quantum_feed(d, _osm6("0", " ", "?", "0", "", ""))
    assert updates["lane_time3"] == ""
    assert "event_changed" not in updates
    assert d.lane_seed_times == {1: "1:00.00"}
    restart = _quantum_feed(d, _osm6("2", "S", "1", "0", "0", "14:20:01.00"))
    assert restart["dismiss_overlay"] is True


# ── Ares 21 ───────────────────────────────────────────────────────────────────


def _ares(header: str, data: str) -> list[int]:
    return [0x01, *header.encode(), 0x02, *data.encode(), 0x04]


def test_ares_zero_clock_is_not_a_start():
    d = Ares21Decoder({"num_lanes": 8})
    assert "dismiss_overlay" not in d.feed(_ares("0040100000", "00:00.0"))
    assert d.feed(_ares("0040100000", "00:00.1"))["dismiss_overlay"] is True


def test_ares_single_digit_seconds_parse():
    d = Ares21Decoder({"num_lanes": 8})
    updates = d.feed(_ares("0040100220", "1 5.23"))
    assert (updates["lane_place1"], updates["lane_time1"]) == ("1", "5.23")


# ── Omnisport 2000 ────────────────────────────────────────────────────────────


def _rtd(offset: int, data: str, checksum: str | None = None) -> list[int]:
    """One RTD packet writing `data` at `offset` of the console's buffer."""
    body = [*b"00000000", 0x01, *f"004210{offset:04d}".encode(), 0x02]
    body += [*data.encode(), 0x04]
    ck = checksum if checksum is not None else f"{sum(body) & 0xFF:02X}"
    return [0x16, *body, *ck.encode(), 0x17]


def _line(lane: int, place: str = "", time: str = "", lengths: str = "") -> str:
    """One 36-character result line: name, team, lane, place, time, lengths."""
    return f"{'':15}{'':5}{lane:>2}{place:>3}{time:<9}{lengths:>2}"


def _line_offset(n: int) -> int:
    return 222 + 36 * (n - 1)


def _dak() -> Omnisport2000Decoder:
    d = Omnisport2000Decoder({"num_lanes": 8})
    # Event 5, heat 1, 4 lengths — the field run from the published capture.
    d.feed(_rtd(99, f"  5 {' 1':2}{'':20}F 4"))
    return d


def test_omnisport_checksum_matches_the_published_capture():
    """Packets copied byte for byte from xy-kao.com's RTD dump, checksums included."""
    d = Omnisport2000Decoder({"num_lanes": 8})
    assert d.feed(_rtd(0, "    0.1  ", "BD")) == {
        "running_time": "0.10",
        "dismiss_overlay": True,
        **{f"lane_running{i}": True for i in range(1, 9)},
    }
    assert d.feed(_rtd(0, "    4.0  ", "C0"))["running_time"] == "4.00"
    assert d.feed(_rtd(0, "    4.1  ", "C0")) == {}, "a bad checksum is dropped"


def test_omnisport_event_and_heat_come_from_the_buffer():
    d = Omnisport2000Decoder({"num_lanes": 8})
    updates = d.feed(_rtd(99, f"  5 {' 1':2}{'':20}F 4"))
    assert updates["event_changed"] == (5, 1)


def test_omnisport_split_then_finish_by_lane_number_not_line():
    d = _dak()
    d.feed(_rtd(0, "    1.0  "))
    # Line 1 carries lane 3: lines can be sorted by place.
    split = d.feed(_rtd(_line_offset(1), _line(3, "1", "28.41", "2")))
    assert split["lane_time3"] == "28.41"
    assert split["lane_splits3"] == 2
    assert split["lane_running3"] is False, "the lane holds its split"
    assert "lane_place3" not in split, "a place only at the finish"
    finish = d.feed(_rtd(_line_offset(1), _line(3, "1", "1:01.237", "4")))
    assert finish["lane_time3"] == "1:01.23"
    assert finish["lane_place3"] == "1"
    assert d.lane_running[3] is False


def _named_line(
    lane: int, name: str, place: str = "", time: str = "", lengths: str = ""
) -> str:
    return f"{name:<15}{'':5}{lane:>2}{place:>3}{time:<9}{lengths:>2}"


def test_omnisport_split_hold_ends_when_the_console_clears_the_line():
    d = _dak()
    d.feed(_rtd(0, "    1.0  "))
    d.feed(_rtd(_line_offset(3), _named_line(3, "SMITH, Ann", "1", "28.41", "2")))
    cleared = d.feed(_rtd(_line_offset(3), _named_line(3, "SMITH, Ann", "", "", "2")))
    assert cleared["lane_time3"] == ""
    assert cleared["lane_running3"] is True, "the swimmer goes on after the hold"
    assert not d.race_finished()


def test_omnisport_a_nameless_line_is_an_empty_lane():
    """No start list (a final not seeded yet): the console's names say who swims."""
    d = _dak()
    d.feed(_rtd(_line_offset(1), _named_line(1, "SMITH, Ann")))
    d.feed(_rtd(_line_offset(2), _named_line(2, "")))
    started = d.feed(_rtd(0, "    0.1  "))
    assert started.get("lane_running1") is True
    assert "lane_running2" not in started
    # Stale names at the gun: the line rewritten without a name stops the lane.
    d.feed(_rtd(0, "    0.0  "))
    d.feed(_rtd(_line_offset(2), _named_line(2, "JONES, Bea")))
    assert d.feed(_rtd(0, "    0.1  ")).get("lane_running2") is True
    stopped = d.feed(_rtd(_line_offset(2), _named_line(2, "")))
    assert stopped["lane_running2"] is False
    assert stopped["lane_time2"] == ""


def test_omnisport_a_line_erased_whole_after_the_gun_is_a_scratch():
    """Lane 0 of a real heat: named at the start, blanked whole 4 s in, never swum."""
    d = Omnisport2000Decoder({"num_lanes": 4, "first_lane": 0})
    for n in range(1, 5):
        d.feed(_rtd(_line_offset(n), _named_line(n - 1, f"SWIMMER {n}")))
    d.feed(_rtd(0, "    0.1  "))
    assert d.feed(_rtd(_line_offset(1), " " * 36)) == {
        "lane_running1": False,
        "lane_time1": "",
        "lane_place1": " ",
        "scratch_changed": True,
    }, "stopped and blanked: no frozen clock left in the cell"
    assert d.scratched_lanes() == {1}
    for n in range(2, 5):
        d.feed(
            _rtd(_line_offset(n), _named_line(n - 1, f"SWIMMER {n}", str(n), "58.21"))
        )
    assert d.race_finished()


def test_omnisport_a_scratch_before_the_gun_keeps_the_lane_out():
    d = Omnisport2000Decoder({"num_lanes": 3, "first_lane": 0})
    for n in range(1, 4):
        d.feed(_rtd(_line_offset(n), _named_line(n - 1, f"SWIMMER {n}")))
    assert d.feed(_rtd(_line_offset(2), " " * 36)) == {"scratch_changed": True}
    started = d.feed(_rtd(0, "    0.1  "))
    assert started.get("lane_running1") and started.get("lane_running3")
    assert "lane_running2" not in started


def test_omnisport_a_line_carrying_the_lane_again_lifts_the_scratch():
    """The next heat's lines — or the operator undoing it — give the row back."""
    d = Omnisport2000Decoder({"num_lanes": 3, "first_lane": 0})
    for n in range(1, 4):
        d.feed(_rtd(_line_offset(n), _named_line(n - 1, f"SWIMMER {n}")))
    d.feed(_rtd(_line_offset(2), " " * 36))
    back = d.feed(_preview(_line_offset(2), _named_line(1, "NEXT HEAT")))
    assert back == {"scratch_changed": True} and not d.scratched_lanes()


def test_omnisport_an_erased_line_out_of_lane_order_says_nothing():
    """Sorted by place, a line's position is not a lane: leave every lane running."""
    d = Omnisport2000Decoder({"num_lanes": 4, "first_lane": 0})
    d.feed(_rtd(_line_offset(1), _named_line(2, "SWIMMER 3")))
    d.feed(_rtd(0, "    0.1  "))
    assert d.feed(_rtd(_line_offset(2), " " * 36)) == {}


def test_omnisport_a_line_never_a_lanes_says_nothing_when_rewritten_blank():
    """Line 4 was blank from the start (a 3-lane heat): blank again is no scratch."""
    d = Omnisport2000Decoder({"num_lanes": 4, "first_lane": 0})
    for n in range(1, 4):
        d.feed(_rtd(_line_offset(n), _named_line(n - 1, f"SWIMMER {n}")))
    d.set_heat_lanes({1, 2, 3, 4})
    d._named.clear()  # the console's names are not what is under test
    d.feed(_rtd(0, "    0.1  "))
    assert d.feed(_rtd(_line_offset(4), " " * 36)) == {}
    assert d.lane_running[4] is True


def test_omnisport_reports_its_official_results_flag():
    d = Omnisport2000Decoder({"num_lanes": 8, "rtd_validates": True})
    assert d.validates_results
    assert d.feed(_rtd(1484, "Official Results"))["results_official"] is True
    assert d.feed(_rtd(1484, " " * 16))["results_official"] is False


def test_rtd_without_the_preset_does_not_validate():
    """A Gen7 set to RTD shares the decoder but was never seen writing the flag."""
    d = Omnisport2000Decoder({"num_lanes": 8})
    assert not d.validates_results
    assert "results_official" not in d.feed(_rtd(1484, "Official Results"))


def _preview(offset: int, data: str) -> list[int]:
    body = [*b"00000000", 0x01, *f"004010{offset:04d}".encode(), 0x02]
    body += [*data.encode(), 0x04]
    return [0x16, *body, *f"{sum(body) & 0xFF:02X}".encode(), 0x17]


def test_omnisport_next_heat_page_changes_the_heat_before_the_start():
    """Sub-code 01 carries the heat the operator moved to; the live page waits for the gun."""
    d = _dak()
    updates = d.feed(_preview(99, "005F02"))
    assert updates["event_changed"] == (5, 2)
    assert d.feed(_rtd(99, f"  5 {' 2':2}")).get("event_changed") is None


def test_omnisport_next_heat_page_is_ignored_during_a_race():
    d = _dak()
    d.feed(_rtd(0, "    1.0  "))
    assert d.feed(_preview(99, "005F02")) == {}


def _gen7(**options: str) -> Omnisport2000Decoder:
    """A Gen7 set to RTD: the OmniSport behaviours are off until chosen on site."""
    settings = {"num_lanes": 8, "console_options": {"cts_gen7_rs485_rtd": options}}
    d = Omnisport2000Decoder(decoder_config("cts_gen7_rs485_rtd", settings))
    d.feed(_rtd(99, f"  5 {' 1':2}{'':20}F 4"))
    return d


def test_gen7_rtd_keeps_running_through_a_split_by_default():
    d = _gen7()
    d.feed(_rtd(0, "    1.0  "))
    split = d.feed(_rtd(_line_offset(1), _line(3, "1", "28.41", "2")))
    assert "lane_running3" not in split and d.lane_running[3] is True
    held = _gen7(rtd_split_hold="on")
    held.feed(_rtd(0, "    1.0  "))
    hold = held.feed(_rtd(_line_offset(1), _line(3, "1", "28.41", "2")))
    assert hold["lane_running3"] is False


def test_gen7_rtd_reads_sub_code_01_as_live_until_told_otherwise():
    d = _gen7()
    d.feed(_rtd(0, "    1.0  "))
    assert d.feed(_preview(99, "005F02"))["event_changed"] == (5, 2)
    d = _gen7(rtd_preview_sub_code="01")
    d.feed(_rtd(0, "    1.0  "))
    assert d.feed(_preview(99, "005F02")) == {}, "the next heat waits for the end"


def test_gen7_rtd_a_live_sub_code_01_is_never_the_next_heat_page():
    """Header sub-code 01 chosen as the live page wins over the next-heat option."""
    d = _gen7(rtd_sub_code="01", rtd_preview_sub_code="01")
    d.feed(_rtd(0, "    1.0  "))
    assert d.feed(_preview(99, "005F02"))["event_changed"] == (5, 2)


def test_gen7_rtd_waits_for_official_results_only_when_chosen():
    assert not _gen7().validates_results
    d = _gen7(rtd_validates="on")
    assert d.validates_results
    assert d.feed(_rtd(1484, "Official Results"))["results_official"] is True


def test_rtd_places_at_a_split_show_but_never_finish():
    d = Omnisport2000Decoder(
        decoder_config(
            "dak_os2000_rtd",
            {
                "num_lanes": 2,
                "console_options": {"dak_os2000_rtd": {"rtd_split_places": "on"}},
            },
        )
    )
    d.feed(_rtd(99, f"  5 {' 1':2}{'':20}F 4"))
    d.feed(_rtd(0, "    1.0  "))
    split = d.feed(_rtd(_line_offset(1), _line(1, "1", "28.41", "2")))
    assert split["lane_place1"] == "1" and split["lane_at_split1"] is True
    assert d.lane_at_split(1)
    d.feed(_rtd(_line_offset(2), _line(2, "2", "28.90", "2")))
    assert not d.race_finished(), "both lanes held on a placed split"
    cleared = d.feed(_rtd(_line_offset(1), _line(1)))
    assert cleared["lane_place1"] == " " and cleared["lane_at_split1"] is False
    finish = d.feed(_rtd(_line_offset(2), _line(2, "1", "1:01.23", "4")))
    assert finish["lane_place2"] == "1" and finish["lane_at_split2"] is False
    assert d.reset_lanes().get("lane_at_split1") is None


def test_rtd_places_at_a_split_stay_hidden_by_default():
    d = _dak()
    d.feed(_rtd(0, "    1.0  "))
    split = d.feed(_rtd(_line_offset(1), _line(3, "1", "28.41", "2")))
    assert "lane_at_split3" not in split and not d.lane_at_split(3)


def test_omnisport_entries_keep_their_behaviours():
    d = Omnisport2000Decoder(decoder_config("dak_os2000_rtd", {"num_lanes": 8}))
    assert d.split_hold and d.preview_sub_codes == ("01",) and d.validates_results


def test_omnisport_partial_field_write_lands_in_place():
    """A packet can carry just one field of a line; the rest of it stays put."""
    d = _dak()
    d.feed(_rtd(_line_offset(2), _line(2)))
    d.feed(_rtd(_line_offset(2) + 22, "  2"))  # place only — no time yet
    updates = d.feed(_rtd(_line_offset(2) + 25, "59.80     4"[:9]))
    assert updates["lane_time2"] == "59.80"
    assert updates["lane_place2"] == "2"


def test_omnisport_clock_back_at_zero_rearms_the_start():
    d = _dak()
    assert d.feed(_rtd(0, "    0.3  ")).get("dismiss_overlay")
    d.feed(_rtd(0, "    0.0  "))
    assert d.feed(_rtd(0, "    0.1  ")).get("dismiss_overlay"), "a restart is seen"


def test_omnisport_other_header_prefix_is_ignored():
    d = Omnisport2000Decoder({"num_lanes": 8})
    body = [*b"00000000", 0x01, *b"0021100000", 0x02, *b"    0.1  ", 0x04]
    assert d.feed([0x16, *body, *f"{sum(body) & 0xFF:02X}".encode(), 0x17]) == {}


# ── Whole-pool starts and empty lanes ─────────────────────────────────────────
# The Quantum, ARES 21 and Omnisport 2000 send one start for the pool. They used to
# put every lane in the water, and an empty lane never touches — so the heat never
# finished. The start lists now say which lanes to start (`set_heat_lanes`).


def _start_and_finish(key: str, heat_lanes) -> bool:
    """Start a heat on lanes 3 and 4 only, finish both, ask whether it is over."""
    if key == "quantum_osm6":
        q = QuantumDecoder({"num_lanes": 8})
        # Readied first, as a console does: the start lists come with the heat's
        # `event_changed`, and a start naming a heat never announced drops them.
        _quantum_feed(q, _osm6("0", " ", "?", "0", "", ""))
        q.set_heat_lanes(heat_lanes)
        _quantum_feed(q, _osm6("2", "S", "1", "0", "0", "14:17:55.26"))
        _quantum_feed(q, _osm6("2", "A", "3", "4", "1", "58.21"))
        _quantum_feed(q, _osm6("2", "A", "4", "4", "2", "58.90"))
        return q.race_finished()
    if key == "ares21_ertd":
        a = Ares21Decoder({"num_lanes": 8})
        a.set_heat_lanes(heat_lanes)
        a.feed(_ares("0040100000", "00:00.1"))
        a.feed(_ares(f"0040100{220 + 36 * 2:03d}", "1 00:58.21"))
        a.feed(_ares(f"0040100{220 + 36 * 3:03d}", "2 00:58.90"))
        return a.race_finished()
    d = Omnisport2000Decoder({"num_lanes": 8})
    d.set_heat_lanes(heat_lanes)
    d.feed(_rtd(0, "    0.1  "))
    d.feed(_rtd(_line_offset(1), _line(3, "1", "58.21")))
    d.feed(_rtd(_line_offset(2), _line(4, "2", "58.90")))
    return d.race_finished()


@pytest.mark.parametrize("key", ["quantum_osm6", "ares21_ertd", "dak_os2000_rtd"])
def test_empty_lanes_no_longer_hold_the_heat_open(key):
    assert _start_and_finish(key, {3, 4}), "an empty lane kept the race running"


@pytest.mark.parametrize("key", ["quantum_osm6", "ares21_ertd", "dak_os2000_rtd"])
def test_without_start_lists_every_lane_still_starts(key):
    """No meet loaded: the only safe guess is the old one, all lanes."""
    assert not _start_and_finish(key, ())


def test_heat_lanes_survive_a_reswim_reset():
    d = QuantumDecoder({"num_lanes": 8})
    d.set_heat_lanes({3, 4})
    d.reset_lanes()
    assert d.lanes_to_start() == [3, 4]


def _gen6_updates(heat_lanes) -> list[dict]:
    """Every update a CTS Gen6 makes replaying a real race, packet by packet."""
    from console_decoders.cts_gen6 import CTSGen6Decoder

    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "server",
        "console_recordings",
        "200m_medley_2heats.serial",
    )
    d = CTSGen6Decoder({"num_lanes": 8})
    d.set_heat_lanes(heat_lanes)
    out, buf = [], []
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for m in re.finditer(r"\[[0-9.]+\]\s*|([0-9a-fA-F]{2})", text):
        if not m.group(1):
            continue
        b = int(m.group(1), 16)
        if d.is_packet_start(b, buf) and buf:
            out.append(d.feed(buf))
            buf = []
        buf.append(b)
    out.append(d.feed(buf))
    out.append({"finished": d.race_finished()})
    return out


def test_the_cts_never_reads_the_heat_lanes():
    """A CTS reports each lane's running state off the wire. Telling it which lanes
    are in the heat — even wrongly — must change nothing it decodes."""
    assert _gen6_updates({4}) == _gen6_updates(())


# ── CTS Gen6, real captures ───────────────────────────────────────────────────
# From fabriziobertocci/coloradoScoreboard's samples (MIT): a whole race, and the
# console's two Scoreboard Blank modes. See console_recordings/README.md.

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _gen6_replay(path: str):
    """Feed a hex `.raw` through a CTS Gen6; return (decoder, updates)."""
    from console_decoders.cts_gen6 import CTSGen6Decoder

    d = CTSGen6Decoder({"num_lanes": 8})
    with open(path, encoding="utf-8") as f:
        data = [int(h, 16) for h in re.findall(r"[0-9a-f]{2}", f.read())]
    out, buf = [], []
    for b in data:
        if d.is_packet_start(b, buf) and buf:
            out.append(d.feed(buf))
            buf = []
        buf.append(b)
    out.append(d.feed(buf))
    return d, out


def test_gen6_captured_race_finishes_with_every_place():
    d, updates = _gen6_replay(
        os.path.join(_ROOT, "server", "console_recordings", "real_race_25y_breast.raw")
    )
    assert any(u.get("event_changed") == (28, 1) for u in updates)
    results = {ln: (d.get_lane_time(ln), d.get_lane_place(ln)) for ln in range(1, 7)}
    assert results == {
        1: ("0:57.58", "6"),
        2: ("0:30.69", "2"),
        3: ("0:27.25", "1"),
        4: ("0:41.27", "4"),
        5: ("0:32.32", "3"),
        6: ("0:56.32", "5"),
    }
    assert d.race_finished()


def test_gen6_scoreboard_blank_puts_no_time_in_a_lane():
    """Blank mode keeps the clock on lane 3's module; it is not a 0:39.00 swim."""
    d, updates = _gen6_replay(
        os.path.join(_ROOT, "tests", "fixtures", "cts_gen6_blank.raw")
    )
    assert all(d.get_lane_time(ln) == "" for ln in range(1, 9))
    last = [u["lane_time3"] for u in updates if "lane_time3" in u]
    assert last and last[-1] == "", "the clock was left in lane 3"
    assert not d.race_finished()


def test_gen6_total_blank_is_quiet():
    d, _ = _gen6_replay(
        os.path.join(_ROOT, "tests", "fixtures", "cts_gen6_total_blank.raw")
    )
    assert all(d.get_lane_time(ln) == "" for ln in range(1, 9))


def test_gen6_a_placed_time_equal_to_the_clock_is_still_a_result():
    """The time-of-day rule needs a blank place: a finish always has one."""
    from console_decoders.cts_gen6 import CTSGen6Decoder

    d = CTSGen6Decoder({"num_lanes": 8})
    tod = [0x00, 0x10, 0x20, 0x30, 0x4C, 0x56, 0x60, 0x70]  # "    39  "
    d.feed([0x92, *tod])  # channel 22, the clock
    d.feed([0xB8, 0x00, 0x1E, *tod[2:]])  # lane 3, place 1, same digits
    assert d.get_lane_time(3) == "0:39.00"


# ── ARES 21 on the RTD core ───────────────────────────────────────────────────
# The Ares speaks Daktronics RTD to Venus controllers: header prefix 004010, result
# lines from offset 200. The line layout is the Daktronics swimming template's,
# inferred; SRAYS's `place time` text is the fallback.


def _ares_rtd(offset: int, data: str, checksum: str | None = None) -> list[int]:
    """A full RTD packet (SYN, zeros, checksum, ETB) with the Ares prefix."""
    body = [*b"00000000", 0x01, *f"004010{offset:04d}".encode(), 0x02]
    body += [*data.encode(), 0x04]
    ck = checksum if checksum is not None else f"{sum(body) & 0xFF:02X}"
    return [0x16, *body, *ck.encode(), 0x17]


def _ares_line(n: int) -> int:
    return 200 + 36 * (n - 1)


def test_ares_template_line_gives_lane_place_time_and_lengths():
    d = Ares21Decoder({"num_lanes": 8})
    d.feed(_ares_rtd(99, f"  7 {' 2':2}{'':20}F 4"))  # event 7 heat 2, 4 lengths
    d.feed(_ares_rtd(0, "    0.1  "))
    split = d.feed(_ares_rtd(_ares_line(1), _line(5, "2", "31.07", "2")))
    assert (split["lane_time5"], split["lane_splits5"]) == ("31.07", 2)
    assert "lane_place5" not in split, "a place only at the finish"
    assert "lane_running5" not in split, "no split hold on the ARES"
    finish = d.feed(_ares_rtd(_ares_line(1), _line(5, "1", "1:04.882", "4")))
    assert finish["lane_time5"] == "1:04.88"
    assert finish["lane_place5"] == "1"


def test_ares_partial_write_lands_in_place():
    d = Ares21Decoder({"num_lanes": 8})
    d.feed(_ares_rtd(_ares_line(4), _line(4)))
    d.feed(_ares_rtd(_ares_line(4) + 22, "  3"))
    updates = d.feed(_ares_rtd(_ares_line(4) + 25, "58.40    "))
    assert (updates["lane_time4"], updates["lane_place4"]) == ("58.40", "3")


def test_ares_srays_style_result_is_read_by_line():
    """`1 00:54.32` at line 3's result offset: place 1 in lane 3, not lane 1."""
    d = Ares21Decoder({"num_lanes": 8})
    updates = d.feed(_ares("0040100292", "1 00:54.32"))
    assert (updates["lane_time3"], updates["lane_place3"]) == ("54.32", "1")
    assert "lane_time1" not in updates


def test_ares_event_from_number_fields_or_title():
    d = Ares21Decoder({"num_lanes": 8})
    assert d.feed(_ares_rtd(99, "  7 2"))["event_changed"] == (7, 2)
    d2 = Ares21Decoder({"num_lanes": 8})
    assert d2.feed(_ares("0040100069", "Event 12 Heat 3"))["event_changed"] == (12, 3)


def test_ares_bad_checksum_is_dropped():
    d = Ares21Decoder({"num_lanes": 8})
    assert d.feed(_ares_rtd(0, "    0.1  ", checksum="00")) == {}
    assert d.feed(_ares_rtd(0, "    0.1  "))["running_time"] == "0.10"


def test_ares_and_omnisport_prefixes_do_not_cross():
    d = Ares21Decoder({"num_lanes": 8})
    assert d.feed(_rtd(0, "    0.1  ")) == {}, "an Omnisport packet read as Ares"
    o = Omnisport2000Decoder({"num_lanes": 8})
    assert o.feed(_ares_rtd(0, "    0.1  ")) == {}, "an Ares packet read as Omnisport"
