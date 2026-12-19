"""One console, several outputs: the two-level registry, per-console decoder options,
and each decoder's handling of what its `*_serial.md` documents.
"""

import contextlib
import os
from typing import cast

import pytest
from starlette.requests import Request

import state
from console_decoders import (
    CONSOLES,
    DECODERS,
    console_models,
    decoder_config,
    default_output,
    make_decoder,
    option_specs,
    option_values,
    same_decoding,
)
from console_decoders.cts_gen6 import CTSGen6Decoder
from console_decoders.omnisport_2000 import Omnisport2000Decoder
from console_decoders.quantum import QuantumDecoder
from console_decoders.swiss_scoreboard import SwissScoreboardDecoder
from console_decoders.swiss_timing_ares21 import Ares21Decoder
from console_decoders.utils import is_swim_line, line_row

# ── Registry ───────────────────────────────────────────────────────────────────


def test_every_console_output_builds_its_decoder():
    for e in CONSOLES:
        dec = make_decoder(e.key, {"num_lanes": 8})
        assert type(dec) is DECODERS[e.decoder], e.key


def test_menu_groups_outputs_under_their_console():
    menu = dict(console_models())
    # The console's Comm Ports menu order (4-4-1 J2/J3, 4-4-2 J5, 4-4-3 J6), then 4-7.
    assert [k for k, _ in menu["OmniSport 2000 (Daktronics)"]] == [
        "dak_os2000_omega",
        "dak_os2000_rtd",
        "dak_os2000_rtd_omni6000",
        "dak_os2000_cts",
        "dak_os2000_j6_cts",
        "dak_os2000_udp",
    ]
    # Choosing the model picks J5 RTD, not the first entry; others fall back to first.
    assert default_output("OmniSport 2000 (Daktronics)") == "dak_os2000_rtd"
    assert (
        default_output("ARES 21 (Swiss Timing Omega)")
        == menu["ARES 21 (Swiss Timing Omega)"][0][0]
    )
    assert default_output("No such console") is None
    assert [k for k, _ in menu["ARES 21 (Swiss Timing Omega)"]] == [
        "ares21_ertd",
        "ares21_unt4",
        "ares21_gp_osm6",
    ]
    assert menu["System 6 (Colorado Timing System)"] == [("cts_sys6", "")]


def test_exposed_options_exist_on_the_decoder():
    for e in CONSOLES:
        keys = {o.key for o in DECODERS[e.decoder].OPTIONS}
        assert set(e.options) <= keys, e.key
        for opt, default in option_specs(e.key):
            assert default in {c for c, _ in opt.choices}, (e.key, opt.key)


def test_each_console_keeps_its_own_option_values():
    """The same OSM6 decoder, 7-E-1 on both: a Quantum set to 8-N-1 leaves the ARES."""
    settings = {"console_options": {"quantum_osm6": {"serial_format": "8N1"}}}
    assert option_values("ares21_gp_osm6", {})["serial_format"] == "7E1"
    assert option_values("quantum_osm6", {})["serial_format"] == "7E1"
    assert option_values("quantum_osm6", settings)["serial_format"] == "8N1"
    assert option_values("ares21_gp_osm6", settings)["serial_format"] == "7E1"


def test_a_value_outside_the_choices_falls_back_to_the_default():
    settings = {"console_options": {"ares21_unt4": {"scb_line_mode": "sideways"}}}
    assert option_values("ares21_unt4", settings)["scb_line_mode"] == "rank"


def test_presets_and_options_reach_the_decoder():
    omni2000 = cast(Omnisport2000Decoder, make_decoder("dak_os2000_rtd", {}))
    omni6000 = cast(Omnisport2000Decoder, make_decoder("dak_os2000_rtd_omni6000", {}))
    assert (omni2000.line_base, omni6000.line_base) == (222, 200)
    cfg = decoder_config(
        "dak_os2000_rtd",
        {"console_options": {"dak_os2000_rtd": {"rtd_offset": "5000"}}},
    )
    shifted = cast(Omnisport2000Decoder, make_decoder("dak_os2000_rtd", cfg))
    assert shifted.offset_shift == 5000
    gp = make_decoder("ares21_gp_osm6", {}).serial_config
    assert (gp.bytesize, gp.parity) == (7, "E")


def test_two_outputs_of_one_decoder_do_not_decode_alike():
    assert not same_decoding("dak_os2000_rtd", "dak_os2000_rtd_omni6000", {})
    assert same_decoding("cts_sys5", "cts_gen7_legacy", {})
    swapped = {"console_options": {"cts_gen7_legacy": {"cts_event_module": "0D"}}}
    assert not same_decoding("cts_sys5", "cts_gen7_legacy", swapped)


# ── Settings → Timing ──────────────────────────────────────────────────────────


class _FakeRequest:
    def __init__(self, form):
        self._form = form
        self.method = "POST"
        self.session = {"user": "score"}
        self.url = type("U", (), {"path": "/settings"})()
        self.cookies = {}
        self.query_params = {}
        self.headers = {}

    async def form(self):
        return _Form(self._form)


class _Form(dict):
    def getlist(self, key):
        v = self.get(key)
        return [] if v is None else [v]


def _post(monkeypatch, form, console="cts_sys6", decoder=None):
    import asyncio

    from routes import settings as settings_route

    monkeypatch.setattr(settings_route, "_restart_worker", lambda: None)
    monkeypatch.setattr(state, "save_settings", lambda: None)
    monkeypatch.setitem(state.settings, "console_type", console)
    monkeypatch.setitem(state.settings, "console_options", {})
    monkeypatch.setattr(state, "_decoder_console_type", console)
    monkeypatch.setattr(
        state, "_decoder", decoder or make_decoder(console, state.settings)
    )
    with contextlib.suppress(Exception):
        asyncio.run(
            settings_route.route_settings(
                cast(Request, _FakeRequest({"timing_settings_submit": "1", **form}))
            )
        )


def test_picking_a_console_model_selects_its_first_output(monkeypatch):
    _post(
        monkeypatch,
        {"console_model": "ARES 21 (Swiss Timing Omega)", "console_type": "cts_sys6"},
    )
    assert state.settings["console_type"] == "ares21_ertd"
    assert isinstance(state._decoder, Ares21Decoder)


def test_picking_an_output_keeps_it(monkeypatch):
    _post(
        monkeypatch,
        {
            "console_model": "ARES 21 (Swiss Timing Omega)",
            "console_type": "ares21_unt4",
        },
        console="ares21_ertd",
    )
    assert state.settings["console_type"] == "ares21_unt4"
    assert isinstance(state._decoder, SwissScoreboardDecoder)


def test_an_option_is_saved_for_its_console_and_rebuilds_the_decoder(monkeypatch):
    _post(
        monkeypatch,
        {
            "console_model": "ARES 21 (Swiss Timing Omega)",
            "console_type": "ares21_unt4",
            "console_opt_scb_line_mode": "lane",
        },
        console="ares21_unt4",
    )
    assert state.settings["console_options"] == {
        "ares21_unt4": {"scb_line_mode": "lane"}
    }
    assert cast(SwissScoreboardDecoder, state._decoder).rank_mode is False


def test_a_save_mid_race_hands_an_osm6_race_to_the_new_decoder(monkeypatch):
    """A new split hold mid-race rebuilds the decoder; the race goes with it."""
    monkeypatch.setitem(state.settings, "num_lanes", 10)
    racing = make_decoder("ares21_gp_osm6", state.settings)
    assert isinstance(racing, QuantumDecoder)
    for packet in _osm6_start(b"??"):
        racing.feed(packet)
    _post(
        monkeypatch,
        {
            "console_model": "ARES 21 (Swiss Timing Omega)",
            "console_type": "ares21_gp_osm6",
            "console_opt_osm6_split_hold": "5",
        },
        console="ares21_gp_osm6",
        decoder=racing,
    )
    new = state._decoder
    assert isinstance(new, QuantumDecoder) and new is not racing
    assert new._hold == 5.0
    assert new._started_at == racing._started_at is not None
    assert new.lane_running == racing.lane_running
    assert new.last_event_sent == (3, 2)


def test_option_fields_of_the_previous_console_are_ignored(monkeypatch):
    _post(
        monkeypatch,
        {
            "console_model": "Quantum (Swiss Timing Omega)",
            "console_type": "ares21_unt4",
            "console_opt_scb_line_mode": "lane",
        },
        console="ares21_unt4",
    )
    assert state.settings["console_type"] == "quantum_osm6"
    assert state.settings["console_options"] == {}


def test_the_timing_tab_shows_only_the_selected_consoles_options():
    from jinja2 import Environment, FileSystemLoader

    from routes.settings import _console_menu, _console_option_fields

    t = state.settings_strings("en")
    env = Environment(loader=FileSystemLoader(os.path.join("server", "templates")))
    tpl = env.get_template("settings/debug.html")

    def render(console):
        return tpl.render(
            t=t,
            console_type=console,
            console_menu=_console_menu(t),
            console_option_fields=_console_option_fields(t, console),
            console_info=None,
            console_requires_serial=True,
            serial_port_list=[],
            serial_port="",
            finish_debounce=3.0,
            finish_debounce_default=3.0,
            split_min_duration=1.0,
            split_min_duration_default=1.0,
        )

    unt4 = render("ares21_unt4")
    assert 'name="console_opt_scb_line_mode"' in unt4
    assert 'name="console_type"' in unt4 and "SCB — Venus ERTD" in unt4
    cts = render("cts_sys5")
    assert "console_opt_" not in cts
    assert '<input type="hidden" name="console_type" value="cts_sys5">' in cts
    assert 'name="console_opt_cts_event_module"' in render("cts_sys6")
    # A typed RTD port: hidden until "Custom…" is picked, shown filled once saved.
    udp = render("dak_os2000_udp")
    assert '<option value="custom" >' in udp
    assert 'name="console_opt_udp_port_custom"' in udp and 'value="" ' in udp
    assert "console_opt_udp_port_custom" not in render("dak_os2000_rtd")


def test_a_custom_option_value_is_bounded():
    from console_decoders.omnisport_2000 import Omnisport2000Decoder as Dec

    port = next(o for o in Dec.OPTIONS if o.key == "udp_port")
    assert port.accepts("21000") and port.accepts("18000") and port.accepts("65535")
    for bad in ("1023", "65536", "", "abc", "18000.5", "-1", "١٨٠٠٠", None):
        assert not port.accepts(bad), bad
    # An option without a range keeps to its choices.
    baud = next(o for o in Dec.OPTIONS if o.key == "serial_baud")
    assert not baud.accepts("4800")


def test_a_custom_rtd_port_is_saved_and_listened_on(monkeypatch):
    form = {
        "console_model": "OmniSport 2000 (Daktronics)",
        "console_type": "dak_os2000_udp",
        "console_opt_udp_port": "custom",
        "console_opt_udp_port_custom": "18000",
    }
    _post(monkeypatch, form, console="dak_os2000_udp")
    assert state.settings["console_options"] == {
        "dak_os2000_udp": {"udp_port": "18000"}
    }
    assert cast(Omnisport2000Decoder, state._decoder).udp_port == 18000


def test_an_out_of_range_custom_port_is_ignored(monkeypatch):
    for typed in ("80", "70000", ""):
        _post(
            monkeypatch,
            {
                "console_model": "OmniSport 2000 (Daktronics)",
                "console_type": "dak_os2000_udp",
                "console_opt_udp_port": "custom",
                "console_opt_udp_port_custom": typed,
            },
            console="dak_os2000_udp",
        )
        assert state.settings["console_options"] == {}, typed
        assert cast(Omnisport2000Decoder, state._decoder).udp_port == 21000


def test_a_custom_value_shows_as_custom_in_the_form(monkeypatch):
    from routes.settings import _console_option_fields

    monkeypatch.setitem(
        state.settings,
        "console_options",
        {"dak_os2000_udp": {"udp_port": "18000"}},
    )
    t = state.settings_strings("en")
    field = next(
        f for f in _console_option_fields(t, "dak_os2000_udp") if f["key"] == "udp_port"
    )
    assert (field["value"], field["is_custom"]) == ("18000", True)


# ── CTS legacy: the character table ────────────────────────────────────────────


def _cts_header(channel: int, running: bool = False) -> int:
    return 0x80 | (0x40 if running else 0) | (((channel ^ 0x1F) & 0x1F) << 1)


def _cts_lane(channel: int, place_nibble: int, digits: str) -> list[int]:
    """Lane packet: place in slot 1, time digits (6, 'MMSSHH') in slots 2-7."""
    data = [(1 << 4) | place_nibble]
    for slot, ch in enumerate(digits, start=2):
        data.append((slot << 4) | (0 if ch == " " else 0x0F ^ int(ch)))
    return [_cts_header(channel), *data]


@pytest.mark.parametrize(
    ("nibble", "place"),
    [(5, "10"), (0, " "), (4, "11"), (3, "12"), (0xF, "10"), (14, "1")],
)
def test_cts_places_ten_to_twelve(nibble, place):
    d = CTSGen6Decoder({"num_lanes": 10})
    updates = d.feed(_cts_lane(3, nibble, " 10234"))
    assert updates["lane_place3"] == place
    assert updates["lane_time3"] == "1:02.34"


def test_a_tenth_place_no_longer_holds_the_heat_open():
    d = CTSGen6Decoder({"num_lanes": 10})
    for lane in range(1, 11):
        place_nibble = 5 if lane == 10 else 0x0F ^ lane
        d.feed(_cts_lane(lane, place_nibble, " 10234"))
    assert d.race_finished()


def _cts_lane_running(channel: int, digits: str) -> list[int]:
    pkt = _cts_lane(channel, 0, digits)
    return [_cts_header(channel, running=True), *pkt[1:]]


def test_cts_counts_a_touch_but_not_a_lane_switched_off():
    """A lane switched off at the console stops on a blank line: no length, and
    the ones it had go, or the board shows a lap under a lane with no swimmer."""
    d = CTSGen6Decoder({"num_lanes": 4, "split_min_duration": 0})
    for ln in (1, 2):
        d.feed(_cts_lane_running(ln, "   012"))
    for _ in range(2):  # lane 1 touches: stopped on its split
        d.feed(_cts_lane(1, 0, "  3012"))
    assert d._splits.get(1) == 2
    for _ in range(2):  # lane 2 switched off: stopped on nothing
        u = d.feed(_cts_lane(2, 0, "      "))
        assert "lane_splits2" not in u
    assert not d._splits.get(2)

    d.feed(_cts_lane_running(1, "  3500"))  # lane 1 goes on, then is switched off
    assert d.feed(_cts_lane(1, 0, "      "))["lane_splits1"] == 0


def test_cts_parity_option():
    assert make_decoder("cts_sys6", {}).serial_config.parity == "E"
    cfg = {"console_options": {"dak_os2000_cts": {"serial_parity": "N"}}}
    assert make_decoder("dak_os2000_cts", cfg).serial_config.parity == "N"


# ── Daktronics RTD: header, presets, offset ────────────────────────────────────


def _rtd(header: str, data: str) -> list[int]:
    body = [*b"00000000", 0x01, *header.encode(), 0x02, *data.encode(), 0x04]
    return [0x16, *body, *f"{sum(body) & 0xFF:02X}".encode(), 0x17]


def _line(lane: int, place: str, time: str) -> str:
    return f"{'':20}{lane:>2}{place:>3}{time:<9}  "


def test_omni6000_lines_start_at_200():
    d = make_decoder("dak_os2000_rtd_omni6000", {"num_lanes": 8})
    updates = d.feed(_rtd("0042100200", _line(4, "1", "58.21")))
    assert updates["lane_time4"] == "58.21"
    assert (
        make_decoder("dak_os2000_rtd", {"num_lanes": 8})
        .feed(_rtd("0042100200", _line(4, "1", "58.21")))
        .get("lane_time4")
        is None
    )


def test_rtd_offset_is_subtracted():
    cfg = {
        "num_lanes": 8,
        "console_options": {"dak_os2000_rtd": {"rtd_offset": "5000"}},
    }
    d = make_decoder("dak_os2000_rtd", cfg)
    assert d.feed(_rtd("0042105000", "    0.1  "))["running_time"] == "0.10"
    assert d.feed(_rtd("0042100000", "    0.2  ")) == {}, "below the offset"


def test_other_message_types_are_dropped():
    d = make_decoder("dak_os2000_rtd", {"num_lanes": 8})
    assert d.feed(_rtd("0030100002", "")) == {}
    assert d.feed(_rtd("0040100000", "    0.1  ")) == {}, "ARES sub-code"


def test_ares_accepts_sub_code_00():
    d = Ares21Decoder({"num_lanes": 8})
    assert d.feed(_rtd("0040000000", "    0.1  "))["running_time"] == "0.10"


def test_ares_ertd_line_time_after_a_space():
    """The ARES puts rank (3) at +22, a space, then the time from +26."""
    d = Ares21Decoder({"num_lanes": 8})
    line = f"{'':20}{4:>2}{1:>3} 1:02.34   "
    assert d.feed(_rtd("0040100200", line))["lane_time4"] == "1:02.34"


@pytest.mark.parametrize(
    ("field", "writes", "pair"),
    [
        ("99", [(99, " 12"), (103, " 3")], (12, 3)),
        ("100", [(100, " 12"), (103, " 3")], (12, 3)),
        ("title", [(69, f"{'Event 12 Heat 3':<30}")], (12, 3)),
    ],
)
def test_ares_event_field_option(field, writes, pair):
    d = Ares21Decoder({"num_lanes": 8, "ertd_event_field": field})
    updates: dict = {}
    for offset, text in writes:
        updates.update(d.feed(_rtd(f"00401{offset:05d}", text)))
    assert updates["event_changed"] == pair


# ── OSM6 ───────────────────────────────────────────────────────────────────────


def _osm6(lane: str, time: str = "58.21") -> list[list[int]]:
    pt1 = [0x01, 0x02, 0x08, *b"2A ?? 400302   1", 0x04]
    pt2 = [
        0x01,
        0x02,
        0x08,
        0x0A,
        *f"{lane} 4".encode(),
        0x02,
        *f"{time:>11} ".encode(),
        0x04,
    ]
    return [pt1, pt2]


@pytest.mark.parametrize(
    ("option", "lane_key"), [("10", "lane_time10"), ("ignore", None)]
)
def test_osm6_lane_zero(option, lane_key):
    d = QuantumDecoder({"num_lanes": 10, "lane_zero": option})
    updates: dict = {}
    for p in _osm6("0"):
        updates.update(d.feed(p))
    if lane_key:
        assert updates[lane_key] == "58.21"
    else:
        # Blank times are the heat this touch names, cleared; none is the touch's.
        assert not any(v for k, v in updates.items() if k.startswith("lane_time"))


def _osm6_start(dd: bytes) -> list[list[int]]:
    """Event 3 heat 2 readied, then started: the frames an ARES 21 GP output sends."""
    ready = [0x01, 0x02, 0x08, *b"0  ?? 400302    ", 0x04]
    blank = [0x01, 0x02, 0x08, 0x0A, *b"   ", 0x02, *b" " * 12, 0x04]
    pt1 = [0x01, 0x02, 0x08, *b"2S ", *dd, *b" 400302    ", 0x04]
    pt2 = [0x01, 0x02, 0x08, 0x0A, *b"   ", 0x02, *b"01.33:04.43 ", 0x04]
    return [ready, blank, pt1, pt2]


@pytest.mark.parametrize(
    ("dd", "first", "heat", "running"),
    [
        # From an ARES 21 capture: a heat swum in lanes 1-7 of a ten-lane pool.
        (b"/<", 1, set(), {1, 2, 3, 4, 5, 6, 7}),
        (b"*!", 1, set(), {1, 3, 9}),
        (b"*!", 0, set(), {2, 4, 10}),
        (b"*!", 1, {3}, {3}),
    ],
)
def test_osm6_used_lanes_start_when_no_start_list(dd, first, heat, running):
    """DD, highest bit first, lane digits 0-4 then 5-9: `*` is digits 1 and 3,
    `!` digit 9. A start list, when there is one, still decides."""
    d = QuantumDecoder({"num_lanes": 10, "first_lane": first})
    ready, blank, *start = _osm6_start(dd)
    d.feed(ready)
    d.feed(blank)
    d.set_heat_lanes(heat)  # the app layer, on the heat's `event_changed`
    updates: dict = {}
    for p in start:
        updates.update(d.feed(p))
    started = {n for n in range(1, 11) if updates.get(f"lane_running{n}")}
    assert started == running


def test_osm6_empty_or_bad_used_lanes_start_every_lane():
    for dd in (b"  ", b"\x7f\x7f"):
        d = QuantumDecoder({"num_lanes": 4})
        updates: dict = {}
        for p in _osm6_start(dd):
            updates.update(d.feed(p))
        assert all(updates[f"lane_running{n}"] for n in range(1, 5))


# ── Swiss Timing scoreboard (UNT4 / GALACTICA / OmniSport OMEGA) ───────────────


def _scb(text: str) -> list[int]:
    return [0x01, *text.encode("latin-1"), 0x04]


def _running(t: str) -> list[int]:
    return _scb(f"\x14R02\x02\x081 \x02{t:>12}")


def _net(line: int, a: str, b: str, t: str) -> list[int]:
    return _scb(f"\x14S02\x02\x08{chr(10) * (line - 1)}{a} \x02{b:>2} {t:>9}")


def _clear(line: int, a: str) -> list[int]:
    return _scb(f"\x14S02\x02\x08{chr(10) * (line - 1)}{a} \x02{'':12}")


def test_scb_running_time_starts_the_race():
    d = SwissScoreboardDecoder({"num_lanes": 4})
    assert "dismiss_overlay" not in d.feed(_running("  :  :0.0"))
    updates = d.feed(_running("  :  :0.1"))
    assert updates["dismiss_overlay"] is True
    assert updates["running_time"] == "0.1"
    assert all(updates[f"lane_running{i}"] for i in range(1, 5))
    assert d.feed(_running("00:01:02.3"))["running_time"] == "1:02.3"


def test_scb_lane_mode_line():
    d = SwissScoreboardDecoder({"num_lanes": 8, "scb_line_mode": "lane"})
    d.feed(_running("1.0"))
    updates = d.feed(_net(1, "3", " 2", "58.21"))
    assert (updates["lane_time3"], updates["lane_place3"]) == ("58.21", "2")
    assert updates["lane_running3"] is False


def test_scb_rank_mode_line_and_lane_zero_is_ten():
    d = SwissScoreboardDecoder({"num_lanes": 10, "scb_line_mode": "rank"})
    d.feed(_running("1.0"))
    updates = d.feed(_net(1, "0", "4", "1:02.34"))
    assert (updates["lane_time4"], updates["lane_place4"]) == ("1:02.34", "10")


def test_scb_an_erased_line_was_a_split():
    cfg = {"num_lanes": 8, "touchpad_sides": 2, "scb_line_mode": "lane"}
    d = SwissScoreboardDecoder(cfg)
    d.set_heat_lanes({3})
    d.feed(_running("1.0"))
    d.feed(_net(1, "3", " 1", "28.10"))
    assert d.lane_splits[3] == 1
    updates = d.feed(_clear(1, "3"))
    assert updates["lane_running3"] is True
    assert not d.race_finished()
    d.feed(_net(1, "3", " 1", "58.21"))
    assert d.lane_splits[3] == 2
    assert d.race_finished()


def test_scb_new_race_and_zero_clock_reset():
    d = SwissScoreboardDecoder({"num_lanes": 4, "scb_line_mode": "lane"})
    d.feed(_running("1.0"))
    d.feed(_net(1, "2", " 1", "58.21"))
    assert d.feed(_scb("\x14S02\x02\x081 \x02       0,0"))["lane_time2"] == ""
    d.feed(_running("1.0"))
    d.feed(_net(1, "2", " 1", "58.21"))
    assert d.feed(_running("0.0"))["lane_time2"] == ""


def test_scb_zeroed_line_before_the_race_starts_it():
    """A line ending ` 0.00` before the race is the start."""
    d = SwissScoreboardDecoder({"num_lanes": 4})
    updates = d.feed(_net(1, "1", " 3", "0.00"))
    assert updates["dismiss_overlay"] is True
    assert all(updates[f"lane_running{n}"] for n in range(1, 5))
    updates = d.feed(_net(1, "1", " 3", "58.21"))
    assert (updates["lane_time3"], updates["lane_place3"]) == ("58.21", "1")
    # During the race a zeroed line is an erased split, not a new start.
    updates = d.feed(_net(1, "1", " 3", "0.00"))
    assert updates["lane_running3"] is True and "dismiss_overlay" not in updates


def test_scb_clock_at_zero_undoes_a_zeroed_line_start():
    d = SwissScoreboardDecoder({"num_lanes": 4})
    d.feed(_net(1, "1", " 3", "0.00"))
    assert d.feed(_running("0.0"))["lane_running3"] is False
    assert d.feed(_running("0.1"))["lane_running3"] is True


def test_scb_event_heat_message():
    d = SwissScoreboardDecoder({"num_lanes": 4})
    msg = "\x06\x088" + "\n" * 11 + "X" + "     " + " 12" + "  3"
    assert d.feed(_scb(msg))["event_changed"] == (12, 3)


def test_scb_serial_options():
    cfg = {
        "console_options": {
            "ares21_unt4": {"serial_baud": "19200", "serial_format": "7E1"}
        }
    }
    sc = make_decoder("ares21_unt4", cfg).serial_config
    assert (sc.baud, sc.bytesize, sc.parity) == (19200, 7, "E")


# ── CTS EVT/HT swap (System 6 F870 p.40, Gen7 F1034 p.23) ─────────────────────


def _cts_packet(channel: int, digits: str) -> list[int]:
    """A CTS channel's packet, one digit per slot, ' ' left out."""
    data = [(slot << 4) | (0x0F ^ int(c)) for slot, c in enumerate(digits) if c != " "]
    return [_cts_header(channel), *data]


@pytest.mark.parametrize("swap", ["0C", "0D"])
def test_cts_legacy_reads_event_heat_where_the_timer_puts_it(swap):
    d = make_decoder(
        "cts_sys6", {"console_options": {"cts_sys6": {"cts_event_module": swap}}}
    )
    event_ch, scores_ch = (12, 13) if swap == "0C" else (13, 12)
    scores = d.feed(_cts_packet(scores_ch, "54   61 "))
    assert "event_changed" not in scores and "current_event" not in scores
    got = d.feed(_cts_packet(event_ch, "  3   2 "))
    assert got["event_changed"] == (3, 2)
    # A new score on the other module changes no heat.
    assert "event_changed" not in d.feed(_cts_packet(scores_ch, "55   61 "))


def test_the_evt_ht_swap_shows_on_system_6_and_gen7_only():
    shown = {e.key for e in CONSOLES if "cts_event_module" in e.options}
    assert shown == {
        "cts_sys6",
        "cts_gen7_legacy",
        "cts_gen7_serial",
        "cts_gen7_rs485_legacy",
    }


# ── CTS posted by place: a line holds a place, its lane digit says whose ──────


@pytest.mark.parametrize(
    ("text", "own", "first", "rows", "row"),
    [
        ("", 3, 1, 8, 3),  # no lane digit: the line's own lane
        ("3", 3, 1, 8, 3),
        ("5", 1, 1, 8, 5),  # place order: line 1 holds lane 5
        ("0", 10, 1, 10, 10),  # lane 10 as 0 on its own line
        ("A", 1, 1, 10, 10),
        ("0", 1, 1, 10, 10),  # lane 10 winning, one-digit board
        ("1", 11, 1, 12, 11),  # emulated ten-lane board: lane 11 shows 1
        ("B", 1, 1, 12, 11),
        ("0", 1, 0, 10, 1),  # pool from lane 0: 0 is lane 0, row 1
        ("9", 1, 0, 10, 10),
        ("9", 1, 1, 8, 1),  # no such lane in this pool: keep the line's
        ("E", 2, 1, 8, 2),
    ],
)
def test_line_row(text, own, first, rows, row):
    assert line_row(text, own, first, rows) == row


def _cts_line(channel: int, lane_digit: int, place: int, digits: str) -> list[int]:
    """A lane line with its lane digit in slot 0 (nibble as on the wire)."""
    pkt = _cts_lane(channel, 0x0F ^ place, digits)
    return [pkt[0], (0 << 4) | lane_digit, *pkt[1:]]


def test_cts_posted_by_place_lands_on_each_swimmers_lane():
    d = CTSGen6Decoder({"num_lanes": 4})
    finish = {3: " 10111", 1: " 10222", 4: " 10333", 2: " 10444"}  # lane → time
    for line, (lane, digits) in enumerate(finish.items(), start=1):
        d.feed(_cts_line(line, 0x0F ^ lane, line, digits))
    assert d.get_lane_time(3) == "1:01.11" and d.get_lane_place(3) == "1"
    assert d.get_lane_time(2) == "1:04.44" and d.get_lane_place(2) == "4"
    assert d.race_finished()


def test_cts_lane_order_with_or_without_lane_digits_is_unchanged():
    d = CTSGen6Decoder({"num_lanes": 3})
    d.feed(_cts_lane(1, 0x0F ^ 2, " 10500"))  # no lane digit
    d.feed(_cts_line(2, 0x0F ^ 2, 1, " 10400"))
    assert d.get_lane_time(1) == "1:05.00" and d.get_lane_time(2) == "1:04.00"


# ── CTS test patterns: Self Test, Show Definitions, Gen7 diagnostics ──────────


@pytest.mark.parametrize(
    ("mmsshh", "place", "running", "ok"),
    [
        (" 10234", "1", False, True),
        ("  5999", "12", False, True),  # 59.99 is a swim
        ("      ", "", False, True),  # a blank line is no pattern
        ("888888", "8", False, False),  # Self Test
        ("888888", "8", True, False),
        ("    01", "1", False, False),  # Show Definitions: the module's address
        ("    17", "", False, False),
        ("    03", "", True, True),  # a racing lane's first ticks
        (" PA BC", "n", False, False),  # Gen7 diagnostics
        (" 10234", "E", False, False),
    ],
)
def test_is_swim_line(mmsshh, place, running, ok):
    assert is_swim_line(mmsshh, place, running) is ok


def test_cts_self_test_changes_no_lane_and_holds_no_heat():
    d = CTSGen6Decoder({"num_lanes": 4})
    d.feed(_cts_line(2, 0x0F ^ 2, 1, " 10400"))
    for line in range(1, 5):  # every segment lit: lane 8, place 8, 88:88.88
        assert d.feed(_cts_line(line, 0x0F ^ 8, 8, "888888")) == {}
    assert d.get_lane_time(2) == "1:04.00" and d.get_lane_place(2) == "1"
    assert d.race_finished()


def test_cts_show_definitions_changes_no_lane():
    d = CTSGen6Decoder({"num_lanes": 4})
    for line in range(1, 5):  # lane 0, place = line, its address in the hundredths
        assert d.feed(_cts_line(line, 0x0F ^ 0, line, f"    0{line}")) == {}
    assert all(d.get_lane_time(ln) == "" for ln in range(1, 5))


def test_the_pool_option_shows_on_the_gen7_serial_output_only():
    assert {e.key for e in CONSOLES if "gen7_pool" in e.options} == {"cts_gen7_serial"}


@pytest.mark.parametrize(
    ("key", "validates"),
    [
        ("dak_os2000_rtd", True),
        ("dak_os2000_rtd_omni6000", True),
        ("dak_os2000_udp", True),
        ("cts_gen7_rs485_rtd", False),
        ("cts_sys6", False),
    ],
)
def test_only_the_omnisport_waits_for_validation(key, validates):
    assert make_decoder(key, {"num_lanes": 8}).validates_results is validates
