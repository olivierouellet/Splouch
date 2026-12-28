"""A prelim and its final under one event number, lane 0, and swimmers who will not swim.

Splash numbers a final like its prelim (the 2026 Union Pacifique invitational:
event 15 is the prelims on Saturday morning and the final that evening), and the
console only ever sends the number. The parser used to read the second EVENT
over the first and crashed on the first entry of a heat the second did not have.
"""

import io
import json
import re
import zipfile

import pytest

import cloud_server as cs
import state
from meet_data import (
    _build_results_snapshot,
    _get_next_heats,
    board_name,
    build_heats,
    heat_order,
    heat_step,
    phone_parts,
    results_summary,
    send_event_info,
)
from meet_parsers.lenex_parser import age_band, load_lenex


def _lxf(xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("meet.lef", xml.encode("utf-8"))
    buf.seek(0)
    return buf


# Prelims in two heats on Saturday morning, the final in one heat that evening;
# its seeding is `{final}`. Lane 0 is a lane in this pool.
MEET = """<?xml version="1.0" encoding="UTF-8"?>
<LENEX xmlns="lenex/3.0" version="3.0">
  <MEETS><MEET name="Rounds Meet" course="SCM">
    <SESSIONS>
      <SESSION number="1" date="2026-11-07" daytime="08:30">
        <EVENTS>
          <EVENT eventid="1337" number="15" round="PRE" name="100 Free">
            <SWIMSTYLE distance="100" stroke="FREE"/>
            <HEATS>
              <HEAT heatid="1" number="1" daytime="09:00" status="OFFICIAL"/>
              <HEAT heatid="2" number="2" daytime="09:04" status="OFFICIAL"/>
            </HEATS>
          </EVENT>
          <EVENT eventid="1060" number="1" round="TIM" name="50 Free">
            <HEATS><HEAT heatid="3" number="1" status="SEEDED"/></HEATS>
          </EVENT>
        </EVENTS>
      </SESSION>
      <SESSION number="2" date="2026-11-07" daytime="16:00">
        <EVENTS>
          <EVENT eventid="1439" number="15" round="FIN" preveventid="1337" name="100 Free">
            <SWIMSTYLE distance="100" stroke="FREE"/>
            <HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"/></HEATS>
          </EVENT>
        </EVENTS>
      </SESSION>
    </SESSIONS>
    <CLUBS>
      <CLUB name="Aqua Club" shortname="AQUA">
        <ATHLETES>
          <ATHLETE athleteid="1" lastname="Smith" firstname="Jane">
            <ENTRIES>
              <ENTRY eventid="1337" heatid="1" lane="0" entrytime="00:01:01.00"/>
              {final}
            </ENTRIES>
            <RESULTS>
              <RESULT eventid="1337" heatid="1" lane="0" swimtime="00:01:00.50"/>
            </RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="2" lastname="Doe" firstname="Mary">
            <ENTRIES>
              <ENTRY eventid="1337" heatid="2" lane="3" entrytime="00:01:02.00"/>
              <ENTRY eventid="1060" heatid="3" lane="4" status="WDR"/>
            </ENTRIES>
          </ATHLETE>
          <ATHLETE athleteid="3" lastname="Roy" firstname="Julie">
            <ENTRIES>
              <ENTRY eventid="1337" heatid="2" lane="4" status="DNS"/>
              <ENTRY eventid="1060" heatid="3" lane="5" status="EXH"/>
            </ENTRIES>
          </ATHLETE>
        </ATHLETES>
        <RELAYS>
          <RELAY number="1">
            <ENTRIES><ENTRY eventid="1060" heatid="3" lane="6" status="WDR"/></ENTRIES>
          </RELAY>
        </RELAYS>
      </CLUB>
    </CLUBS>
  </MEET></MEETS>
</LENEX>"""

FINAL_SEEDED = '<ENTRY eventid="1439" heatid="9" lane="4" entrytime="00:01:00.50"/>'


def _meet(final=""):
    return load_lenex(_lxf(MEET.replace("{final}", final)))


@pytest.fixture
def prelims():
    """Saturday morning: the final is not seeded yet."""
    return _meet()


@pytest.fixture
def finals():
    """Re-exported after the prelims: the final is seeded."""
    return _meet(FINAL_SEEDED)


# ── The parser ────────────────────────────────────────────────────────────────


def test_an_unseeded_final_leaves_the_prelims_live(prelims):
    assert prelims.live_rounds == {15: "prelims"}
    assert prelims.event_rounds[15] == "prelims"
    assert sorted(prelims.start_list[15]) == [1, 2]
    assert prelims.heat_times[15] == {1: "09:00", 2: "09:04"}
    assert prelims.results[15][1][0]["time"] == "00:01:00.50"


def test_a_seeded_final_takes_over_the_number(finals):
    assert finals.live_rounds == {15: "final"}
    assert finals.event_rounds[15] == "final"
    assert finals.start_list[15] == {
        1: {
            4: {
                "name": "Jane Smith",
                "first": "Jane",
                "club": "AQUA",
                "seed_time": "00:01:00.50",
                "seed_course": "",
                "swimmers": [],
            }
        }
    }
    assert finals.heat_times[15] == {1: "16:10"}
    assert 15 not in finals.results  # the prelims' results are not the final's


def test_a_session_lists_a_shared_number_by_its_live_round(prelims, finals):
    assert [s["events"] for s in prelims.meet_info["sessions"]] == [[15, 1], []]
    assert [s["events"] for s in finals.meet_info["sessions"]] == [[1], [15]]


def test_a_number_with_one_round_is_not_in_live_rounds(finals):
    assert 1 not in finals.live_rounds
    assert finals.event_rounds[1] == "timed_final"


def test_lane_0_is_a_lane(prelims):
    assert prelims.start_list[15][1][0]["name"] == "Jane Smith"
    assert 0 in prelims.results[15][1]


def test_a_swimmer_who_will_not_swim_leaves_the_lane_empty(prelims):
    """Withdrawn (`WDR`) and declared non-starters (`DNS`) are left out, swimmer
    or relay; an exhibition swim (`EXH`) is still a swim."""
    assert sorted(prelims.start_list[15][2]) == [3]
    assert sorted(prelims.start_list[1][1]) == [5]


def test_the_crash_this_was(finals):
    """The first entry of the prelims' heat 2, which the final does not have, used
    to raise KeyError: the final had replaced the event's heats."""
    assert finals.start_list[15][1][4]["name"] == "Jane Smith"


def test_every_round_is_kept_in_running_order(finals):
    assert [
        (r["event"], r["round"], r["live"], r["date"], sorted(r["start_list"]))
        for r in finals.rounds
    ] == [
        (15, "prelims", False, "2026-11-07", [1, 2]),
        (1, "", True, "2026-11-07", [1]),
        (15, "final", True, "2026-11-07", [1]),
    ]
    assert finals.rounds[0]["results"][1][0]["time"] == "00:01:00.50"


def test_two_rounds_of_one_kind_still_differ():
    """An odd file: one number, two timed finals. Each keeps its own identity."""
    xml = MEET.replace("{final}", FINAL_SEEDED).replace('"FIN"', '"PRE"')
    data = load_lenex(_lxf(xml))
    assert [r["round"] for r in data.rounds if r["event"] == 15] == [
        "prelims",
        "prelims-2",
    ]


# ── Console times ─────────────────────────────────────────────────────────────


def _heat(heats, ev, ht, rnd=None):
    return next(
        h
        for h in heats
        if (h["event"], h["heat"]) == (ev, ht) and rnd in (None, h["round"])
    )


@pytest.fixture
def pi(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "CONSOLE_TIMES_DIR", str(tmp_path))
    monkeypatch.setattr(state, "_test_session", None)
    monkeypatch.setattr(state, "_test_meet_active", False)
    yield tmp_path
    state.clear_meet()


def test_a_final_does_not_show_its_prelim_heats_times(pi, prelims, finals):
    state.set_lenex(prelims)
    state.record_console_heat(15, 1, {0: "00:01:00.48"})
    assert _heat(build_heats(), 15, 1)["lanes"][0]["console_time"] == "00:01:00.48"

    state.set_lenex(finals)  # the re-export, between sessions
    assert _heat(build_heats(), 15, 1)["lanes"][0]["console_time"] == ""
    # Kept, and shown on the prelims' own card (`S-24`).
    assert state.console_times == {(15, 1, "prelims"): {0: "00:01:00.48"}}


def test_a_rounds_console_times_survive_a_restart(pi, finals):
    state.set_lenex(finals)
    state.record_console_heat(15, 1, {4: "00:00:59.90"})
    state.record_console_heat(1, 1, {5: "00:00:30.00"})
    lines = [
        json.loads(line)
        for line in (pi / (state.meet_uid() + ".jsonl")).read_text().splitlines()
    ]
    assert [line.get("round") for line in lines] == ["final", None]
    state.console_times = {}
    state.set_lenex(finals)
    assert state.console_times == {
        (15, 1, "final"): {4: "00:00:59.90"},
        (1, 1, ""): {5: "00:00:30.00"},
    }


def test_a_summary_does_not_compare_a_final_with_its_prelims(pi, prelims):
    """The prelims' heat 1 was official already; the final's heat 1 just became."""
    state.set_lenex(prelims)
    before = build_heats()
    swum = MEET.replace('daytime="16:10" status="SEEDED"', 'status="OFFICIAL"')
    result = '<RESULT eventid="1439" heatid="9" lane="4" swimtime="00:00:59.95"/>'
    state.set_lenex(load_lenex(_lxf(swum.replace("{final}", FINAL_SEEDED + result))))
    after = build_heats()
    assert results_summary(before, after)["official_heats"] == []
    assert results_summary(before, after, moved={15})["official_heats"] == [
        {"event": 15, "heat": 1}
    ]


# ── The cloud ─────────────────────────────────────────────────────────────────


def test_the_cloud_keeps_a_rounds_console_times_apart(pi, monkeypatch, finals):
    import relay

    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    state.set_lenex(finals)
    relay.send_schedule()
    sched = json.loads(json.dumps(sent))  # through the wire
    assert sched["rounds"] == {"15": "final"}

    snap = {"event": "15", "heat": "1", "lanes": [{"channel": 4, "time": "59.90"}]}
    console = cs._merge_console_times(
        {"15": {"1": {"4": "00:01:00.48"}}}, snap, sched["rounds"]
    )
    assert console["15/final"] == {"1": {"4": "00:00:59.90"}}
    lane = _heat(cs._build_heats_json(sched, console), 15, 1)["lanes"][0]
    assert lane["console_time"] == "00:00:59.90"
    # An older Pi's meet, with no `rounds`: keyed by the number, as before.
    assert cs._merge_console_times({}, snap) == {"15": {"1": {"4": "00:00:59.90"}}}


# ── The Schedule (docs/app.md `S-24`) ─────────────────────────────────────────


def test_a_client_that_did_not_ask_gets_the_live_round_only(pi, finals):
    state.set_lenex(finals)
    assert [(h["event"], h["heat"], h["round"]) for h in build_heats()] == [
        (1, 1, ""),
        (15, 1, "final"),
    ]


def test_every_round_in_running_order_when_asked(pi, prelims, finals):
    state.set_lenex(prelims)
    state.record_console_heat(15, 1, {0: "00:01:00.48"})
    state.set_lenex(finals)
    heats = build_heats(all_rounds=True)
    assert [(h["event"], h["heat"], h["round"]) for h in heats] == [
        (15, 1, "prelims"),
        (15, 2, "prelims"),
        (1, 1, ""),
        (15, 1, "final"),
    ]
    prelim = _heat(heats, 15, 1, "prelims")["lanes"][0]
    assert prelim["console_time"] == "00:01:00.48"
    assert prelim["result_time"] == "00:01:00.50"
    assert _heat(heats, 15, 1, "final")["time"] == "16:10"


def test_a_shared_number_always_names_its_round_to_a_phone(pi, monkeypatch, finals):
    """Two cards must not read the same, whatever Settings hides (`S-24`)."""
    monkeypatch.setitem(state.settings, "round_names_phone", [])
    state.set_lenex(finals)
    heats = build_heats(all_rounds=True)
    assert _heat(heats, 15, 1, "prelims")["event_name_parts"]["round"] == "prelims"
    assert _heat(heats, 15, 1, "final")["event_name_parts"]["round"] == "final"
    assert _heat(heats, 1, 1)["event_name_parts"]["round"] == ""


def test_the_live_frames_name_the_round(pi, monkeypatch, finals):
    state.set_lenex(finals)
    monkeypatch.setattr(state._decoder, "last_event_sent", (15, 1))
    sent = []
    monkeypatch.setattr("meet_data.bus.emit", lambda ns, ev, d: sent.append(d))
    monkeypatch.setattr("meet_data.relay.relay_emit", lambda ev, d: None)
    send_event_info()
    assert sent[0]["current_round"] == "final"
    assert _build_results_snapshot()["round"] == "final"
    assert [h["round"] for h in _get_next_heats(1, 1)] == ["final"]
    monkeypatch.setattr(state._decoder, "last_event_sent", (1, 1))
    assert _build_results_snapshot()["round"] == ""


def test_the_cloud_serves_every_round_as_the_pi_does(pi, monkeypatch, prelims, finals):
    import relay

    state.set_lenex(prelims)
    state.record_console_heat(15, 1, {0: "00:01:00.48"})
    state.set_lenex(finals)
    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    sched = json.loads(json.dumps(sent))  # through the wire
    # The cloud heard the prelims' heat while they were live.
    console = cs._merge_console_times(
        {},
        {"event": "15", "heat": "1", "lanes": [{"channel": 0, "time": "1:00.48"}]},
        {"15": "prelims"},
    )

    def shape(heats):
        return [
            (
                h["event"],
                h["heat"],
                h["round"],
                h["event_name"],
                h["event_name_parts"],
                h["time"],
                h["age"],
                h["seeded"],
                h["official"],
                [
                    (
                        lane["lane"],
                        lane["name"],
                        lane["console_time"],
                        lane["result_time"],
                    )
                    for lane in h["lanes"]
                ],
            )
            for h in heats
        ]

    for all_rounds in (False, True):
        assert shape(cs._build_heats_json(sched, console, all_rounds)) == shape(
            build_heats(all_rounds)
        )


def test_an_older_pis_schedule_still_serves(pi):
    """No `order` or `other_rounds`: every round asked for is the live one."""
    sched = {
        "events": [[3, [1]]],
        "names": {"3": "50 Free"},
        "start_list": {"3": {"1": {"4": {"name": "A", "club": "C"}}}},
    }
    heats = cs._build_heats_json(sched, {}, all_rounds=True)
    assert [(h["event"], h["heat"], h["round"]) for h in heats] == [(3, 1, "")]


# ── Running order beyond the Schedule ─────────────────────────────────────────


def test_next_heat_follows_the_sessions(pi, finals):
    """The Pi's Next heat walks the file's order: the final swims after the
    morning's events, not between 14 and 16."""
    state.set_lenex(finals)
    assert heat_order() == [(1, 1), (15, 1)]
    assert heat_step(1, 1) == (15, 1)
    assert heat_step(15, 1) is None


def test_notifications_count_heats_in_session_order(pi, monkeypatch, finals):
    """The cloud's heats-before count (`N-05`) walks `events`, which the relay
    sends in running order, each number dated by its live round's session."""
    import cloud_follows
    import relay

    state.set_lenex(finals)
    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    sched = json.loads(json.dumps(sent))
    heats = cloud_follows.build_heats(sched, 0)
    assert [(h.event, h.heat, h.index) for h in heats] == [(1, 1, 0), (15, 1, 1)]
    assert sched["dates"]["15"] == "2026-11-07"


# ── Heat labels (docs/app.md `S-25`) ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("agemin", "agemax", "band"),
    [
        ("13", "14", "13-14"),
        ("-1", "7", "≤7"),
        ("17", "-1", "17+"),
        ("8", "8", "8"),
        ("-1", "-1", ""),
        (None, None, ""),
        # A band that leaves nobody out says nothing (`excludes_nobody`)…
        ("-1", "84", ""),
        ("0", "99", ""),
        ("5", "-1", ""),
        # …and a junior or a Masters one still does.
        ("-1", "23", "≤23"),
        ("7", "-1", "7+"),
        ("80", "84", "80-84"),
        ("85", "-1", "85+"),
    ],
)
def test_an_age_group_reads_as_a_band(agemin, agemax, band):
    assert age_band(agemin, agemax) == band


def _timed_final_by_age(*groups):
    """Event 1 with no name, so its name is built from its SWIMSTYLE and the span
    of these (agemin, agemax) AGEGROUPs."""
    ages = "".join(
        f'<AGEGROUP agegroupid="{70 + i}" agemin="{lo}" agemax="{hi}"/>'
        for i, (lo, hi) in enumerate(groups)
    )
    xml = MEET.replace(
        '<EVENT eventid="1060" number="1" round="TIM" name="50 Free">',
        '<EVENT eventid="1060" number="1" round="TIM">'
        '<SWIMSTYLE distance="50" stroke="FREE"/>'
        f"<AGEGROUPS>{ages}</AGEGROUPS>",
    )
    return load_lenex(_lxf(xml.replace("{final}", "")))


def test_an_event_open_to_every_age_names_none(pi):
    """Groups from `≤10` up to `17-84` are everyone, not `84 & Under`: the band
    the TVs and phones showed on every event of a meet."""
    state.set_lenex(_timed_final_by_age(("-1", "10"), ("11", "16"), ("17", "84")))
    assert state.parse_event_name(state.meet.event_names[1], "")["age"] == ""
    state.set_lenex(_timed_final_by_age(("-1", "10"), ("11", "12")))
    assert state.parse_event_name(state.meet.event_names[1], "")["age"] == "≤12"


def _finals_by_age():
    """The final split by age, one heat per group, as Splash seeds it."""
    xml = MEET.replace(
        '<HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"/></HEATS>',
        '<AGEGROUPS><AGEGROUP agegroupid="91" agemin="11" agemax="12"/>'
        '<AGEGROUP agegroupid="92" agemin="17" agemax="-1"/></AGEGROUPS>'
        '<HEATS><HEAT heatid="9" number="1" agegroupid="91" status="SEEDED"/>'
        '<HEAT heatid="10" number="2" agegroupid="92" status="SEEDED"/></HEATS>',
    )
    return load_lenex(_lxf(xml.replace("{final}", FINAL_SEEDED)))


def test_a_finals_heat_names_its_age_group(pi):
    state.set_lenex(_finals_by_age())
    heats = build_heats(all_rounds=True)
    assert [h["age"] for h in heats if h["round"] == "final"] == ["11-12", "17+"]
    assert _heat(heats, 15, 1, "prelims")["age"] == ""


def test_an_unseeded_round_says_so(pi, prelims, finals):
    state.set_lenex(prelims)
    heats = build_heats(all_rounds=True)
    assert _heat(heats, 15, 1, "final")["seeded"] is False
    assert _heat(heats, 15, 1, "prelims")["seeded"] is True
    state.set_lenex(finals)
    assert _heat(build_heats(all_rounds=True), 15, 1, "final")["seeded"] is True


def test_the_cloud_serves_the_heat_labels(pi, monkeypatch):
    import relay

    state.set_lenex(_finals_by_age())
    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    sched = json.loads(json.dumps(sent))
    for all_rounds in (False, True):
        cloud = cs._build_heats_json(sched, {}, all_rounds)
        pi_heats = build_heats(all_rounds)
        assert [(h["age"], h["seeded"]) for h in cloud] == [
            (h["age"], h["seeded"]) for h in pi_heats
        ]


def test_the_live_frames_name_the_heats_age_group(pi, monkeypatch):
    """On the board, in Results and in Next heats the name is the heat's: heat 2
    of an open final is the 17+ (docs/api.md §5.1)."""
    state.set_lenex(_finals_by_age())
    monkeypatch.setattr(state._decoder, "last_event_sent", (15, 2))
    sent = []
    monkeypatch.setattr("meet_data.bus.emit", lambda ns, ev, d: sent.append(d))
    monkeypatch.setattr("meet_data.relay.relay_emit", lambda ev, d: None)
    send_event_info()
    assert sent[0]["event_name_parts"]["age"] == "17+"
    assert "17+" in sent[0]["event_name"]
    assert _build_results_snapshot()["event_name_parts"]["age"] == "17+"
    nxt = _get_next_heats(1, 1)
    assert [h["event_name_parts"]["age"] for h in nxt] == ["11-12", "17+"]
    assert "11-12" in nxt[0]["event_name"]
    # A heat with no age group of its own keeps the event's name.
    monkeypatch.setattr(state._decoder, "last_event_sent", (1, 1))
    assert _build_results_snapshot()["event_name_parts"]["age"] == ""


def test_the_schedule_puts_a_heats_age_in_its_name(pi):
    """The Schedule composes a finals heat as `M 17+ Fi`, the age in the name's age
    slot like a timed final's `M ≤10` (`S-25`); `age` stays beside it for the
    screen reader and for a client that adds it only when the name lacks it."""
    state.set_lenex(_finals_by_age())
    heat = _heat(build_heats(), 15, 2)
    assert heat["age"] == "17+"
    assert heat["event_name_parts"]["age"] == "17+"
    # The phones' box hides it in both.
    state.settings["heat_age_phone"] = False
    try:
        heat = _heat(build_heats(), 15, 2)
    finally:
        state.settings.pop("heat_age_phone")
    assert (heat["age"], heat["event_name_parts"]["age"]) == ("", "")


@pytest.mark.parametrize(
    ("pool", "lanes"),
    [
        ('<POOL name="Centre" lanemin="0" lanemax="9"/>', [0, 9]),
        ('<POOL lanemax="9"/>', [0, 9]),
        ('<POOL lanemin="1" lanemax="9"/>', [1, 9]),
        ('<POOL name="Centre"/>', None),
        ('<POOL lanemax="x"/>', None),
        ('<POOL lanemin="3" lanemax="8"/>', None),
        ("", None),
    ],
)
def test_the_files_pool_lanes(pool, lanes):
    """Settings checks its lanes against these (Settings → Meet). The meet seeds
    lane 0, which a POOL without `lanemin` counts as its first lane."""
    xml = MEET.replace('course="SCM">', f'course="SCM">{pool}').replace("{final}", "")
    assert load_lenex(_lxf(xml)).meet_info.get("lanes_lenex") == lanes


def test_a_pool_without_lane_0_starts_at_lane_1():
    """No `lanemin` and no swim in lane 0: lanes 1 to `lanemax`."""
    xml = MEET.replace('course="SCM">', 'course="SCM"><POOL lanemax="8"/>')
    xml = xml.replace('lane="0"', 'lane="1"').replace("{final}", "")
    assert load_lenex(_lxf(xml)).meet_info["lanes_lenex"] == [1, 8]


@pytest.mark.parametrize("audience", ["board", "phone"])
def test_settings_can_keep_the_heats_age_out_of_the_name(pi, monkeypatch, audience):
    """Settings → Displays and Settings → Phones, one box each: the board decides
    `event_name`, the phones `event_name_parts` (docs/api.md §5.1)."""
    from meet_data import get_event_name_display, get_event_name_parts

    state.set_lenex(_finals_by_age())
    monkeypatch.setitem(state.settings, f"heat_age_{audience}", False)
    board, phone = get_event_name_display(15, 2), get_event_name_parts(15, 2)
    assert ("17+" in board) is (audience == "phone")
    assert (phone["age"] == "17+") is (audience == "board")
    # The Schedule's `age` (`S-25`) is the phones': their box hides it too, on
    # the Pi and through the cloud.
    assert (_heat(build_heats(), 15, 2)["age"] == "17+") is (audience == "board")
    import relay

    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    cloud = cs._build_heats_json(json.loads(json.dumps(sent)), {}, True)
    assert [h["age"] for h in cloud] == [h["age"] for h in build_heats(True)]


@pytest.mark.parametrize("audience", ["board", "phone"])
def test_settings_can_keep_the_gender_out_of_the_name(pi, monkeypatch, audience):
    """Everywhere the audience reads a name: live, and on the Schedule."""
    from meet_data import get_event_name_display, get_event_name_parts

    xml = MEET.replace('name="100 Free"', 'name="100 Free Girls"').replace(
        "{final}", FINAL_SEEDED
    )
    state.set_lenex(load_lenex(_lxf(xml)))
    monkeypatch.setitem(state.settings, "locale", "en")
    monkeypatch.setitem(state.settings, f"name_gender_{audience}", False)
    board, phone = get_event_name_display(15, 1), get_event_name_parts(15, 1)
    heat = _heat(build_heats(), 15, 1)
    assert ("Girls" in board) is (audience == "phone")
    assert ("Girls" in heat["event_name"]) is (audience == "phone")
    assert (phone["gender"] == "girls") is (audience == "board")
    assert (heat["event_name_parts"]["gender"] == "girls") is (audience == "board")
    assert phone["stroke"] == "freestyle"


@pytest.mark.parametrize(
    ("style", "distance"),
    [
        ('distance="50" relaycount="4"', 200),
        ('distance="100" relaycount="1"', 100),
        ('distance="100"', 100),
        ('distance="50" relaycount="x"', None),
    ],
)
def test_a_relay_swims_every_leg(style, distance):
    """Lenex gives a relay's distance per leg: a 4x50 is 200 m of lengths to
    count (`expected_splits`), not the first swimmer's 50."""
    xml = MEET.replace(
        '<SWIMSTYLE distance="100" stroke="FREE"/>',
        f'<SWIMSTYLE {style} stroke="FREE"/>',
    ).replace("{final}", "")
    assert load_lenex(_lxf(xml)).event_distances.get(15) == distance


# ── Session headings (docs/app.md `S-26`) and a seed's course (`S-27`) ─────────


def _named_sessions(final=FINAL_SEEDED):
    xml = MEET.replace(
        '<SESSION number="1" date="2026-11-07"',
        '<SESSION number="1" name="Samedi am" date="2026-11-07"',
    )
    return load_lenex(_lxf(xml.replace("{final}", final)))


def test_each_heat_names_its_session(pi, monkeypatch):
    import relay

    state.set_lenex(_named_sessions())
    heats = build_heats(all_rounds=True)
    assert [
        (h["event"], h["round"], h["session"], h["session_name"]) for h in heats
    ] == [
        (15, "prelims", 1, "Samedi am"),
        (15, "prelims", 1, "Samedi am"),
        (1, "", 1, "Samedi am"),
        (15, "final", 2, ""),
    ]
    # The cloud serves the same, live rounds and the others alike.
    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    sched = json.loads(json.dumps(sent))
    for all_rounds in (False, True):
        cloud = cs._build_heats_json(sched, {}, all_rounds)
        assert [(h["session"], h["session_name"]) for h in cloud] == [
            (h["session"], h["session_name"]) for h in build_heats(all_rounds)
        ]


def test_the_meet_preview_heads_each_session(pi):
    """/meet draws the Schedule's headings (`S-26`), and names each session in its
    header: the file's name, else the numbered word."""
    import re

    from starlette.requests import Request

    import app as pi_app
    from routes.meet import route_meet

    state.set_lenex(_named_sessions())
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/meet",
            "query_string": b"",
            "headers": [],
            "session": {},
            "app": pi_app.app,
            "router": pi_app.app.router,
        }
    )
    html = route_meet(request).body.decode()
    headings = re.findall(r'<h2 class="session-heading[^"]*"[^>]*>([^<]*)</h2>', html)
    assert headings == ["Samedi am", "Session 2"]
    assert "Samedi am: 2026-11-07" in html


def _meet_preview_html():
    from starlette.requests import Request

    import app as pi_app
    from routes.meet import route_meet

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/meet",
            "query_string": b"",
            "headers": [],
            "session": {},
            "app": pi_app.app,
            "router": pi_app.app.router,
        }
    )
    return route_meet(request).body.decode()


def test_the_meet_preview_says_who_runs_the_meet_and_where(pi):
    """The organizer, a host club that is someone else, and the pool: its name,
    length and lanes on one line."""
    data = _named_sessions()
    data.meet_info.update(
        organizer="Swimming Canada",
        hostclub="Aqua Club",
        pool="Centre aquatique",
        lanes_lenex=[0, 9],
    )
    state.set_lenex(data)
    html = _meet_preview_html()
    assert "Organizer: Swimming Canada" in html
    assert "Host: Aqua Club" in html
    for part in (
        "<span>Centre aquatique</span>",
        "<span>25 m</span>",
        "<span>10 lanes</span>",
    ):
        assert part in html

    data.meet_info["hostclub"] = "Swimming Canada"  # the same club: said once
    state.set_lenex(data)
    assert "Host:" not in _meet_preview_html()


def test_the_meet_preview_prints_the_sessions_picked(pi):
    """A box on each session's line in the header, under the print button, and
    each session's heading and events tagged with it; the first heading starts
    no new page."""
    import re

    state.set_lenex(_named_sessions())
    html = _meet_preview_html()
    lines = re.findall(
        r'data-session="(\d+)"><span>([^<:]*).*?data-print-session="(\d+)"', html
    )
    assert [(n, box) for n, _, box in lines] == [("1", "1"), ("2", "2")]
    assert lines[0][1] == "Samedi am"  # the box is on the session's own line
    headings = re.findall(
        r'<h2 class="session-heading([^"]*)" data-session="(\d+)"', html
    )
    assert headings == [(" session-first", "1"), ("", "2")]
    assert 'class="ev-group" data-session="2"' in html


def test_one_session_has_nothing_to_pick():
    from routes.meet import print_sessions

    rounds = [{"session": 0, "session_name": ""}, {"session": 1, "session_name": ""}]
    assert print_sessions(rounds, {"session": "Séance"}) == [(1, "Séance 1")]


def test_the_meet_preview_gives_a_multi_day_hytek_meets_dates(pi):
    """A Hy-Tek file over several days has no sessions, only its first and last
    day: the header gives those."""
    data = _named_sessions()
    data.meet_info.update(sessions=[], dates=["2026-06-01", "2026-06-03"])
    state.set_lenex(data)
    assert "2026-06-01 – 2026-06-03" in _meet_preview_html()


@pytest.mark.parametrize(
    ("info", "details"),
    [
        ({"pool_length_lenex": 50, "course": "LCM", "lanes_lenex": [1, 8]}, ["50 m", "8 lanes"]),
        ({"pool_length_lenex": 25, "course": "SCY"}, ["25 yd"]),
        ({"pool_length_lenex": 0, "course": "OPEN"}, []),
    ],
)  # fmt: skip
def test_the_pools_length_and_lanes(info, details):
    from routes.meet import pool_details

    assert pool_details(info, {}) == details


def test_an_older_pi_sends_no_session():
    """A snapshot from before `sessions`: no heading, rather than an error."""
    sched = {
        "events": [[3, [1]]],
        "names": {"3": "50 Free"},
        "start_list": {"3": {"1": {"4": {"name": "A", "seed_time": "00:00:30.00"}}}},
    }
    heat = cs._build_heats_json(sched)[0]
    assert (heat["session"], heat["session_name"]) == (0, "")
    assert heat["lanes"][0]["seed_course"] == ""


def test_the_cloud_puts_a_heats_age_in_its_name():
    """Through the cloud too, a finals heat composes `M 13-14 Fi` (`S-25`); a heat
    with no age of its own keeps the round's parts."""
    parts = {"raw": "Men's 50 Free", "dist": "50", "stroke": "freestyle",
             "relay": False, "gender": "men", "age": "", "age_key": "",
             "round": "final"}  # fmt: skip
    sched = {
        "events": [[3, [1, 2]]],
        "names": {"3": "50 Free"},
        "name_parts": {"3": parts},
        "ages": {"3": {"1": "13-14"}},
        "start_list": {"3": {"1": {}, "2": {}}},
    }
    heats = cs._build_heats_json(sched)
    assert (heats[0]["age"], heats[0]["event_name_parts"]["age"]) == ("13-14", "13-14")
    assert heats[1]["event_name_parts"] == parts


def test_a_seed_from_another_course_has_no_gap(pi, monkeypatch):
    """A long-course seed at a short-course meet: shown, but nothing measured
    against it — on the Schedule, through the cloud, or on the board."""
    import relay
    from meet_data import get_lane_seed_time

    xml = MEET.replace(
        'lane="0" entrytime="00:01:01.00"/>',
        'lane="0" entrytime="00:01:01.00" entrycourse="LCM"/>',
    ).replace(
        'lane="3" entrytime="00:01:02.00"/>',
        'lane="3" entrytime="00:01:02.00" entrycourse="SCM"/>',
    )
    state.set_lenex(load_lenex(_lxf(xml.replace("{final}", ""))))
    long_course = _heat(build_heats(), 15, 1)["lanes"][0]
    assert long_course["seed_course"] == "LCM"
    assert long_course["result_time"] == "00:01:00.50"
    assert long_course["result_delta_seconds"] is None
    # The meet's own course is no course to mention.
    assert _heat(build_heats(), 15, 2)["lanes"][0]["seed_course"] == ""
    assert get_lane_seed_time(15, 1, 0) == ""
    assert get_lane_seed_time(15, 2, 3) == "00:01:02.00"

    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    cloud = cs._build_heats_json(json.loads(json.dumps(sent)))
    lane = next(h for h in cloud if (h["event"], h["heat"]) == (15, 1))["lanes"][0]
    assert (lane["seed_course"], lane["result_delta_seconds"]) == ("LCM", None)


def test_the_meet_preview_shows_a_heats_age_and_seeds_without_hours(pi):
    """/meet and /full_schedule draw a heat's own age group (`S-25`); /meet draws
    a seed without its leading `00:`, as the Schedule does (`S-22`), with its course
    when it is another (`S-27`), and keeps the prelims once the final is seeded
    (`S-24`)."""
    from starlette.requests import Request

    import app as pi_app
    from routes.meet import route_full_schedule, route_meet

    xml = MEET.replace(
        '<HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"/></HEATS>',
        '<AGEGROUPS><AGEGROUP agegroupid="7" agemin="13" agemax="14"/></AGEGROUPS>'
        '<HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"'
        ' agegroupid="7"/></HEATS>',
    ).replace("{final}", FINAL_SEEDED)
    xml = xml.replace(
        'entrytime="00:01:02.00"', 'entrytime="00:01:02.00" entrycourse="LCM"'
    )
    state.set_lenex(load_lenex(_lxf(xml)))

    def page(route, path):
        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "query_string": b"",
            "headers": [],
            "session": {},
            "app": pi_app.app,
            "router": pi_app.app.router,
        }
        return route(Request(scope)).body.decode()

    meet = page(route_meet, "/meet")
    assert '<span class="heat-age">13-14</span>' in meet
    assert "<td>01:00.50</td>" in meet
    assert "00:01:00.50" not in meet
    assert "Prelims" in meet and "Jane Smith" in meet.split("Final")[0]
    # A seed from another course carries it on the printed page (`S-27`).
    assert "<td>01:02.00 LCM</td>" in meet
    assert "Final · 13-14</div>" in page(route_full_schedule, "/full_schedule")

    state.settings["heat_age_board"] = False
    try:
        assert "heat-age" not in page(route_meet, "/meet").split("</style>")[-1]
    finally:
        state.settings.pop("heat_age_board")


def test_the_meet_preview_says_a_final_is_not_seeded_yet(pi, prelims):
    """A round no swimmer is in yet says so on /meet (`S-25`), as the Schedule does:
    its heats still show, with their times, each saying so in place of its lanes."""
    from starlette.requests import Request

    import app as pi_app
    from routes.meet import route_meet

    state.set_lenex(prelims)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/meet",
        "query_string": b"",
        "headers": [],
        "session": {},
        "app": pi_app.app,
        "router": pi_app.app.router,
    }
    html = route_meet(Request(scope)).body.decode()
    groups = re.split(r'<div class="ev-group"[^>]*>', html)[1:]
    assert len(groups) == 3  # the prelims, the timed final, the final
    final = groups[-1]
    assert final.count('class="heat-card"') == 1
    assert '<span class="heat-time">16:10</span>' in final
    assert '<p class="not-seeded heat-not-seeded">Not seeded yet</p>' in final
    assert "<table>" not in final
    assert "not-seeded" not in groups[0]


def test_the_meet_preview_shows_what_settings_hide(pi):
    """/meet is the officials' copy: a heat's age group, the round and the gender
    show whatever the board and phone boxes say."""
    from starlette.requests import Request

    import app as pi_app
    from routes.meet import route_meet

    xml = MEET.replace(
        '<HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"/></HEATS>',
        '<AGEGROUPS><AGEGROUP agegroupid="7" agemin="13" agemax="14"/></AGEGROUPS>'
        '<HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"'
        ' agegroupid="7"/></HEATS>',
    ).replace("{final}", FINAL_SEEDED)
    assert 'agegroupid="7"/>' in xml
    state.set_lenex(load_lenex(_lxf(xml)))
    hidden = {
        "heat_age_board": False,
        "heat_age_phone": False,
        "round_names_board": [],
        "round_names_phone": [],
        "name_gender_board": False,
        "name_gender_phone": False,
    }
    saved = {k: state.settings.get(k) for k in hidden}
    state.settings.update(hidden)
    try:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/meet",
            "query_string": b"",
            "headers": [],
            "session": {},
            "app": pi_app.app,
            "router": pi_app.app.router,
        }
        html = route_meet(Request(scope)).body.decode()
    finally:
        for k, v in saved.items():
            if v is None:
                state.settings.pop(k, None)
            else:
                state.settings[k] = v
    assert '<span class="heat-age">13-14</span>' in html
    assert "Prelims" in html and "Final" in html


def _a_and_b_finals():
    """The final split into an A and a B final for one age group, and a single
    final (Splash's `F`) for the other, as Splash seeds them."""
    xml = MEET.replace(
        '<HEATS><HEAT heatid="9" number="1" daytime="16:10" status="SEEDED"/></HEATS>',
        '<AGEGROUPS><AGEGROUP agegroupid="91" agemin="13" agemax="14"/>'
        '<AGEGROUP agegroupid="92" agemin="15" agemax="-1"/></AGEGROUPS>'
        '<HEATS><HEAT heatid="9" number="1" agegroupid="91" final="A" status="SEEDED"/>'
        '<HEAT heatid="10" number="2" agegroupid="91" final="b" status="SEEDED"/>'
        '<HEAT heatid="11" number="3" agegroupid="92" final="F" status="SEEDED"/>'
        "</HEATS>",
    )
    return load_lenex(_lxf(xml.replace("{final}", FINAL_SEEDED)))


def test_an_a_and_a_b_final_are_named_apart():
    data = _a_and_b_finals()
    final = next(r for r in data.rounds if r["kind"] == "final")
    assert final["heat_finals"] == {1: "A", 2: "B"}
    # Only a final has an A and a B.
    assert all(r["heat_finals"] == {} for r in data.rounds if r["kind"] != "final")


def test_the_live_frames_name_an_a_or_b_final(pi, monkeypatch):
    """The round slot is the heat's: `Final B` for heat 2, the plain `Final` for
    a group's only final (docs/api.md §5.1 `round`)."""
    state.set_lenex(_a_and_b_finals())
    sent = []
    monkeypatch.setattr("meet_data.bus.emit", lambda ns, ev, d: sent.append(d))
    monkeypatch.setattr("meet_data.relay.relay_emit", lambda ev, d: None)
    for heat, round_key, word in [(1, "final_a", "Final A"), (2, "final_b", "Final B"),
                                  (3, "final", "Final")]:  # fmt: skip
        monkeypatch.setattr(state._decoder, "last_event_sent", (15, heat))
        send_event_info()
        assert sent[-1]["event_name_parts"]["round"] == round_key
        assert sent[-1]["event_name"].endswith(word)
        assert _build_results_snapshot()["event_name_parts"]["round"] == round_key


def test_a_hidden_final_hides_its_letter_too(pi, monkeypatch):
    """The letter is the round word's: an audience not shown `final` is not shown
    `Final B` either."""
    state.set_lenex(_a_and_b_finals())
    monkeypatch.setitem(state.settings, "round_names_board", ["prelims"])
    monkeypatch.setitem(state.settings, "round_names_phone", ["prelims"])
    monkeypatch.setattr(state._decoder, "last_event_sent", (15, 2))
    snap = _build_results_snapshot()
    # A number with two rounds always names its round to a phone (`S-24`).
    assert snap["event_name_parts"]["round"] == "final_b"
    assert "Final" not in snap["event_name"]


def test_the_schedule_and_the_cloud_name_an_a_or_b_final(pi, monkeypatch):
    import relay

    state.set_lenex(_a_and_b_finals())
    heats = build_heats()
    assert [h["event_name_parts"]["round"] for h in heats if h["event"] == 15] == [
        "final_a",
        "final_b",
        "final",
    ]
    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    sched = json.loads(json.dumps(sent))
    for all_rounds in (False, True):
        cloud = cs._build_heats_json(sched, {}, all_rounds)
        assert [h["event_name_parts"] for h in cloud] == [
            h["event_name_parts"] for h in build_heats(all_rounds)
        ]


def test_an_older_pi_sends_no_finals():
    """A snapshot from before `finals`: the round's parts, rather than an error."""
    parts = {"raw": "Men's 50 Free", "dist": "50", "stroke": "freestyle",
             "relay": False, "gender": "men", "age": "", "age_key": "",
             "round": "final"}  # fmt: skip
    sched = {
        "events": [[3, [1]]],
        "names": {"3": "50 Free"},
        "name_parts": {"3": parts},
        "start_list": {"3": {"1": {}}},
    }
    assert cs._build_heats_json(sched)[0]["event_name_parts"] == parts


def test_the_meet_preview_names_an_a_or_b_final(pi):
    from starlette.requests import Request

    import app as pi_app
    from routes.meet import route_full_schedule, route_meet

    state.set_lenex(_a_and_b_finals())

    def page(route, path):
        scope = {"type": "http", "method": "GET", "path": path, "query_string": b"",
                 "headers": [], "session": {}, "app": pi_app.app,
                 "router": pi_app.app.router}  # fmt: skip
        return route(Request(scope)).body.decode()

    meet = page(route_meet, "/meet")
    assert '<span class="heat-age">Final A</span>' in meet
    assert '<span class="heat-age">Final B</span>' in meet
    full = page(route_full_schedule, "/full_schedule")
    assert "Final B · 13-14</div>" in full
    assert "Final · 15+</div>" in full


@pytest.mark.parametrize("audience", ["board", "phone"])
def test_the_age_box_hides_the_events_band_too(pi, monkeypatch, audience):
    """Unticked, *Age group* takes the event's band out of that audience's name,
    not only a heat's own (docs/api.md §5.1), and leaves the other's alone."""
    state.set_lenex(_timed_final_by_age(("-1", "10"), ("11", "12")))
    raw = state.meet.event_names[1]
    other = "phone" if audience == "board" else "board"
    monkeypatch.setitem(state.settings, f"heat_age_{audience}", False)
    monkeypatch.setitem(state.settings, f"heat_age_{other}", True)
    shown = {"board": board_name(raw, ""), "phone": phone_parts(raw, "")}
    assert ("≤12" in str(shown[audience])) is False
    assert "≤12" in str(shown[other])
