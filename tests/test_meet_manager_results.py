"""Seed, console and official times on the Schedule (docs/app.md `S-22`, `S-23`).

A lane carries up to three times: the seed from the meet file, the console's
provisional finish, and the result Splash Meet Manager validated, which arrives
when the operator uploads the meet file again on `/mm`
(docs/architecture/meet-manager-results.md). These tests guard each leg:

* the Lenex parser keeps results only from heats Meet Manager calls `OFFICIAL`
  or `SEEDED` — an `INOFFICIAL` heat's results are the console's own times;
* the Pi remembers console times across a restart, one appended line per heat;
* both servers serve the same lane fields, and agree on a fully official heat;
* a same-meet upload refreshes results without touching the heat that is live.
"""

import asyncio
import io
import json
import os
import zipfile

import pytest

import cloud_server as cs
import state
from meet_data import build_heats, results_summary
from meet_parsers.lenex_parser import load_lenex
from routes import meet as meet_routes, settings as settings_routes
from splouch_times import heat_official, lane_times, wire_time


def _lxf(xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("meet.lef", xml.encode("utf-8"))
    buf.seek(0)
    return buf


# Splash's layout (Lenex 3.0): heats carry a status and a heatid; each result sits
# under the athlete or relay that swam it.
SPLASH = """<?xml version="1.0" encoding="UTF-8"?>
<LENEX xmlns="lenex/3.0" version="3.0">
  <MEETS><MEET name="Results Meet" course="SCM">
    <SESSIONS><SESSION date="2026-10-06">
      <EVENTS>
        <EVENT eventid="10" number="1" name="50 Free">
          <HEATS>
            <HEAT heatid="101" number="1" status="OFFICIAL"/>
            <HEAT heatid="102" number="2" status="INOFFICIAL"/>
            <HEAT heatid="103" number="3"/>
            <HEAT heatid="104" number="4" status="SEEDED"/>
          </HEATS>
        </EVENT>
        <EVENT eventid="20" number="2" name="4x50 Free Relay">
          <HEATS><HEAT heatid="201" number="1" status="OFFICIAL"/></HEATS>
        </EVENT>
      </EVENTS>
    </SESSION></SESSIONS>
    <CLUBS>
      <CLUB name="Aqua Club" shortname="AQUA">
        <ATHLETES>
          <ATHLETE athleteid="1" lastname="Smith" firstname="Jane">
            <ENTRIES><ENTRY eventid="10" heatid="101" lane="3" entrytime="00:00:31.00"/></ENTRIES>
            <RESULTS><RESULT eventid="10" heatid="101" lane="3" swimtime="00:00:30.12"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="2" lastname="Doe" firstname="Mary">
            <ENTRIES><ENTRY eventid="10" heatid="101" lane="4" entrytime="00:00:29.50"/></ENTRIES>
            <RESULTS><RESULT eventid="10" heatid="101" lane="4" swimtime="00:00:30.80" status="DSQ"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="3" lastname="Roy" firstname="Julie">
            <ENTRIES><ENTRY eventid="10" heatid="101" lane="5" entrytime="NT"/></ENTRIES>
            <RESULTS><RESULT eventid="10" heatid="101" lane="5" swimtime="NT" status="DNS"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="4" lastname="Côté" firstname="Marie">
            <ENTRIES><ENTRY eventid="10" heatid="102" lane="3" entrytime="00:00:33.00"/></ENTRIES>
            <RESULTS><RESULT eventid="10" heatid="102" lane="3" swimtime="00:00:32.00"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="5" lastname="Lavoie" firstname="Léa">
            <ENTRIES><ENTRY eventid="10" heatid="103" lane="3" entrytime="00:00:34.00"/></ENTRIES>
            <RESULTS><RESULT eventid="10" heatid="103" lane="3" swimtime="00:00:33.50"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="6" lastname="Gagné" firstname="Lou">
            <ENTRIES><ENTRY eventid="10" heatid="104" lane="3" entrytime="00:00:35.00"/></ENTRIES>
            <RESULTS><RESULT eventid="10" heatid="104" lane="3" swimtime="00:00:34.40"/></RESULTS>
          </ATHLETE>
        </ATHLETES>
        <RELAYS>
          <RELAY number="1">
            <ENTRIES><ENTRY eventid="20" heatid="201" lane="2" entrytime="00:02:00.00"/></ENTRIES>
            <RESULTS><RESULT eventid="20" heatid="201" lane="2" swimtime="00:01:58.70"/></RESULTS>
          </RELAY>
        </RELAYS>
      </CLUB>
    </CLUBS>
  </MEET></MEETS>
</LENEX>"""


@pytest.fixture
def splash():
    return load_lenex(_lxf(SPLASH))


# ── The parser ────────────────────────────────────────────────────────────────


def test_an_official_heat_keeps_its_results(splash):
    heat = splash.results[1][1]
    assert heat[3] == {"time": "00:00:30.12", "status": ""}
    # A status rides with the time the officials kept, if any.
    assert heat[4] == {"time": "00:00:30.80", "status": "DSQ"}
    assert heat[5] == {"time": "", "status": "DNS"}


@pytest.mark.parametrize(
    ("written", "read"),
    [
        # Splash's own codes, beside Lenex 3.0's (docs/architecture/meet-manager-database.md):
        ("OTL", "OTL"),  # over the event's time limit: not a finish
        ("RJC", "RJC"),  # rejected: not a finish
        ("ADV", ""),  # a caution: the swim still counts
        ("EXH", ""),  # an exhibition swim is a finish
        ("XYZ", ""),  # a code nobody knows reads as a finish
    ],
)
def test_which_statuses_are_not_a_finish(written, read):
    xml = SPLASH.replace('status="DSQ"', f'status="{written}"')
    assert load_lenex(_lxf(xml)).results[1][1][4] == {
        "time": "00:00:30.80",
        "status": read,
    }


def test_an_unofficial_heat_and_a_heat_without_status_keep_none(splash):
    """`INOFFICIAL` results are the console's own times, which the Pi already has;
    a heat with no status at all is not trusted either."""
    assert 2 not in splash.results[1]
    assert 3 not in splash.results[1]


def test_a_seeded_heat_keeps_its_results(splash):
    assert splash.results[1][4][3]["time"] == "00:00:34.40"


def test_a_relay_result_is_read(splash):
    assert splash.results[2][1][2]["time"] == "00:01:58.70"


def test_a_start_list_without_results_has_none():
    xml = SPLASH.replace("<RESULTS>", "<!--").replace("</RESULTS>", "-->")
    assert load_lenex(_lxf(xml)).results == {}


# ── The shared lane fields ────────────────────────────────────────────────────


def test_every_time_travels_in_one_form():
    assert wire_time("58.21") == "00:00:58.21"
    assert wire_time("1:02.34") == "00:01:02.34"
    assert wire_time("00:01:02.34") == "00:01:02.34"
    assert wire_time("NT") == ""


def test_the_delta_is_official_minus_seed():
    t = lane_times("00:00:31.00", "00:00:30.15", {"time": "00:00:30.12", "status": ""})
    assert t["console_time"] == "00:00:30.15"
    assert t["result_delta_seconds"] == -0.88
    assert t["result_delta_better"] is True


@pytest.mark.parametrize(
    ("seed", "result"),
    [
        ("NT", {"time": "00:00:30.12", "status": ""}),  # no seed
        ("00:00:31.00", {"time": "00:00:30.80", "status": "DSQ"}),  # not a finish
        ("00:00:31.00", None),  # not official yet
    ],
)
def test_no_delta_without_a_seed_a_finish_and_a_result(seed, result):
    assert lane_times(seed, "", result)["result_delta_seconds"] is None


def test_a_heat_is_official_once_every_swum_lane_is():
    done = {"name": "A", "result_time": "00:00:30.00", "result_status": ""}
    dsq = {"name": "B", "result_time": "", "result_status": "DSQ"}
    empty = {"name": "", "result_time": "", "result_status": ""}
    pending = {"name": "C", "result_time": "", "result_status": ""}
    assert heat_official([done, dsq, empty])
    assert not heat_official([done, pending])
    assert not heat_official([empty])


# ── The Pi ────────────────────────────────────────────────────────────────────


@pytest.fixture
def pi_meet(monkeypatch, tmp_path, splash):
    monkeypatch.setattr(state, "CONSOLE_TIMES_DIR", str(tmp_path))
    monkeypatch.setattr(state, "_test_session", None)
    monkeypatch.setattr(state, "_test_meet_active", False)
    state.set_lenex(splash)
    yield
    state.clear_meet()


def test_the_pi_serves_all_three_times(pi_meet):
    state.record_console_heat(1, 1, {3: "00:00:30.15"})
    heat = build_heats()[0]
    lane3 = next(lane for lane in heat["lanes"] if lane["lane"] == 3)
    assert lane3["seed_time"] == "00:00:31.00"
    assert lane3["console_time"] == "00:00:30.15"
    assert lane3["result_time"] == "00:00:30.12"
    assert heat["official"] is True
    unofficial = build_heats()[1]
    assert unofficial["official"] is False
    assert unofficial["lanes"][0]["result_time"] == ""


def test_console_times_survive_a_restart(pi_meet, splash):
    state.record_console_heat(1, 2, {3: "00:00:32.10"})
    state.record_console_heat(1, 2, {3: "00:00:32.05"})  # the heat swum again
    state.console_times = {}
    state.set_lenex(splash)  # what a boot does
    assert state.console_times == {(1, 2, ""): {3: "00:00:32.05"}}


def test_a_torn_line_is_skipped(pi_meet, splash, tmp_path):
    state.record_console_heat(1, 2, {3: "00:00:32.10"})
    with open(tmp_path / (state.meet_uid() + ".jsonl"), "a") as f:
        f.write('{"event": 1, "he')
    state.set_lenex(splash)
    assert state.console_times == {(1, 2, ""): {3: "00:00:32.10"}}


def test_a_test_replay_is_not_written_to_the_meet(pi_meet, monkeypatch, tmp_path):
    monkeypatch.setattr(state, "_test_session", "replay.serial")
    state.record_console_heat(1, 2, {3: "00:00:32.10"})
    assert state.console_times[(1, 2, "")] == {3: "00:00:32.10"}
    assert os.listdir(tmp_path) == []


def test_another_meet_starts_with_no_console_times(pi_meet):
    state.record_console_heat(1, 2, {3: "00:00:32.10"})
    state.set_lenex(load_lenex(_lxf(SPLASH.replace("Results Meet", "Other Meet"))))
    assert state.console_times == {}


class _Upload:
    """What `save_upload` reads of a Starlette UploadFile."""

    def __init__(self, data, filename):
        self.file = io.BytesIO(data)
        self.filename = filename


def test_a_same_meet_upload_keeps_the_live_heat(pi_meet, monkeypatch, tmp_path):
    """The file lands while a heat may be swimming: results refresh, the live
    board's snapshot and the console times stay."""
    meet_dir = tmp_path / "meet"
    meet_dir.mkdir()
    start_list = SPLASH.replace('status="OFFICIAL"', 'status="INOFFICIAL"')
    (meet_dir / "m.lxf").write_bytes(_lxf(start_list).getvalue())
    monkeypatch.setattr(state, "MEET_FOLDER", str(meet_dir))
    monkeypatch.setattr(state, "_active_meet_file", "m.lxf")
    state.set_lenex(load_lenex(str(meet_dir / "m.lxf")))
    monkeypatch.setattr(state, "_active_meet_uid", state.meet_uid())
    state.record_console_heat(1, 1, {3: "00:00:30.15"})
    live = {"event": "1", "heat": "2", "lanes": []}
    monkeypatch.setattr(state, "_last_results_snapshot", live)
    emitted = []
    monkeypatch.setattr(settings_routes, "send_event_info", lambda: None)
    monkeypatch.setattr(
        settings_routes, "announce_schedule", lambda: emitted.append("schedule")
    )

    upload = _Upload(_lxf(SPLASH).getvalue(), "m.lxf")
    out = settings_routes._meet_update_file(upload)

    assert out["ok"] is True
    assert state._last_results_snapshot is live
    assert state.console_times[(1, 1, "")] == {3: "00:00:30.15"}
    assert emitted == ["schedule"]
    summary = out["summary"]
    assert {"event": 1, "heat": 1} in summary["official_heats"]
    assert [s["status"] for s in summary["statuses"]] == ["DSQ", "DNS"]
    assert summary["corrected"] == [
        {
            "event": 1,
            "heat": 1,
            "lane": 3,
            "name": "Jane Smith",
            "console_time": "00:00:30.15",
            "result_time": "00:00:30.12",
        }
    ]


def test_a_summary_reports_only_what_changed(pi_meet):
    heats = build_heats()
    assert results_summary(heats, heats) == {
        "official_heats": [],
        "statuses": [],
        "corrected": [],
    }


def test_the_mm_page_needs_the_mm_role():
    route = next(
        r for r in meet_routes.router.routes if getattr(r, "path", "") == "/mm"
    )
    assert "mm" in [
        getattr(d.dependency, "role", None) for d in getattr(route, "dependencies", [])
    ]


# ── The cloud ─────────────────────────────────────────────────────────────────


def _snapshot(ev, ht, lanes):
    return {
        "event": str(ev),
        "heat": str(ht),
        "lanes": [{"channel": ch, "time": t} for ch, t in lanes.items()],
    }


def test_the_cloud_keeps_console_times_from_results_frames(monkeypatch):
    meet = {"last_results": {}, "console_times": {}}
    stored = {}
    monkeypatch.setattr(cs, "_meets", {"m1": meet})
    monkeypatch.setattr(cs, "_relay_sids", {"sid": "m1"})

    async def broadcast(*a, **k):
        return None

    monkeypatch.setattr(cs.manager, "broadcast", broadcast)
    monkeypatch.setattr(
        cs.cloud_meetstore, "update", lambda mid, **f: stored.update({mid: f})
    )
    asyncio.run(cs._forward("sid", "results_snapshot", _snapshot(1, 1, {3: "30.15"})))
    assert meet["console_times"] == {"1": {"1": {"3": "00:00:30.15"}}}
    assert stored["m1"] == {"console_times": meet["console_times"]}


def test_the_cloud_serves_what_the_pi_serves(pi_meet, monkeypatch):
    """The relay's `schedule_snapshot` plus the cloud's console times give the
    same lanes the Pi's `/schedule.json` does."""
    import relay

    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    state.record_console_heat(1, 1, {3: "00:00:30.15"})
    console = cs._merge_console_times({}, _snapshot(1, 1, {3: "30.15"}))
    sched = json.loads(json.dumps(sent))  # through the wire

    pi = build_heats()
    cloud = cs._build_heats_json(sched, console)
    keys = (
        "console_time",
        "result_time",
        "result_status",
        "result_delta_seconds",
        "result_delta_better",
    )
    assert [h["official"] for h in cloud] == [h["official"] for h in pi]
    for c, p in zip(cloud, pi, strict=True):
        for cl, pl in zip(c["lanes"], p["lanes"], strict=True):
            assert {k: cl[k] for k in keys} == {k: pl[k] for k in keys}


# ── A disqualified swim's times, hidden (Settings → Meet Setup) ──────────────


def test_a_hidden_dq_carries_its_status_alone():
    dsq = {"time": "00:00:30.80", "status": "DSQ"}
    shown = lane_times("00:00:29.50", "00:00:30.81", dsq)
    assert (shown["console_time"], shown["result_time"]) == (
        "00:00:30.81",
        "00:00:30.80",
    )
    hidden = lane_times("00:00:29.50", "00:00:30.81", dsq, hide_dq=True)
    assert (hidden["console_time"], hidden["result_time"]) == ("", "")
    assert hidden["result_status"] == "DSQ"
    # Another status, or a finish, is not a DQ: nothing is hidden.
    dnf = lane_times("", "00:00:41.00", {"time": "", "status": "DNF"}, hide_dq=True)
    assert dnf["console_time"] == "00:00:41.00"
    done = lane_times("", "00:00:30.15", {"time": "00:00:30.12", "status": ""}, True)
    assert (done["console_time"], done["result_time"]) == ("00:00:30.15", "00:00:30.12")


def test_the_pi_and_the_cloud_hide_a_dq_alike(pi_meet, monkeypatch):
    """Lane 4 of heat 1 is a DSQ: hidden on the Pi's `/schedule.json`, and on the
    cloud's from the `dq_hide_times` the relay sends with the schedule."""
    import relay

    monkeypatch.setitem(state.settings, "dq_hide_times", True)
    sent = {}
    monkeypatch.setattr(relay, "_local_only", lambda: False)
    monkeypatch.setattr(relay, "_send_schedule_data", lambda c, d: sent.update(d))
    relay.send_schedule()
    state.record_console_heat(1, 1, {3: "00:00:30.15", 4: "00:00:30.81"})
    console = cs._merge_console_times({}, _snapshot(1, 1, {3: "30.15", 4: "30.81"}))
    sched = json.loads(json.dumps(sent))
    assert sched["dq_hide_times"] is True
    for heat in (build_heats()[0], cs._build_heats_json(sched, console)[0]):
        lanes = {lane["lane"]: lane for lane in heat["lanes"]}
        assert (lanes[4]["console_time"], lanes[4]["result_time"]) == ("", "")
        assert lanes[4]["result_status"] == "DSQ"
        assert lanes[3]["console_time"] == "00:00:30.15"
        assert heat["official"] is True


def test_the_meet_page_stores_the_dq_box(pi_meet, monkeypatch):
    """Ticked or not, the box is stored and every Schedule told to re-fetch."""
    import relay
    from test_round_settings import _post

    monkeypatch.setitem(state.settings, "dq_hide_times", False)
    monkeypatch.setattr(relay, "send_schedule", lambda clear=False: None)
    emitted = _post({"dq_times_submit": "1", "dq_hide_times": "1"}, monkeypatch)
    assert state.settings["dq_hide_times"] is True
    assert ("/schedule", "schedule_update") in emitted
    _post({"dq_times_submit": "1"}, monkeypatch)
    assert state.settings["dq_hide_times"] is False


# ── Meet Manager's DQ on the Results screens (docs/api.md §5.2) ──────────────


def _finished(sort="lane"):
    """Heat 1 of event 1 as the console finished it: lane 4, disqualified in Meet
    Manager, touched first; lane 3 second; lane 6, in no meet file, third."""
    return {
        "event": "1",
        "heat": "1",
        "round": "",
        "sort": sort,
        "lanes": [
            {"channel": 3, "place": "2", "place_int": 2, "time": "30.15",
             "delta": "x", "delta_seconds": -0.85, "delta_better": True},
            {"channel": 4, "place": "1", "place_int": 1, "time": "30.11",
             "delta": "y", "delta_seconds": 0.61, "delta_better": False},
            {"channel": 6, "place": "3", "place_int": 3, "time": "31.00",
             "delta": "", "delta_seconds": None, "delta_better": None},
        ],
    }  # fmt: skip


def test_a_dq_has_no_place_and_the_rest_move_up(pi_meet, monkeypatch):
    import meet_data

    monkeypatch.setitem(state.settings, "dq_hide_times", False)
    shown = {r["channel"]: r for r in meet_data.results_shown(_finished())["lanes"]}
    assert shown[4]["status"] == "DSQ"
    assert (shown[4]["place"], shown[4]["place_int"]) == ("", 99)
    assert shown[4]["time"] == "30.11" and shown[4]["delta_seconds"] is None
    assert (shown[3]["place"], shown[6]["place"]) == ("1", "2")
    assert "status" not in shown[3]
    monkeypatch.setitem(state.settings, "dq_hide_times", True)
    shown = meet_data.results_shown(_finished("place"))["lanes"]
    assert [r["channel"] for r in shown] == [3, 6, 4]
    assert shown[2]["time"] == ""


def test_the_console_s_snapshot_is_left_as_it_was(pi_meet):
    """Worked out each time it is sent, so a later change of mind in Meet Manager
    starts again from the console's places."""
    import meet_data

    snap = _finished()
    meet_data.results_shown(snap)
    assert snap == _finished()
    other = {**_finished(), "heat": "2"}  # no DQ there: sent as it is
    assert meet_data.results_shown(other) is other


def test_a_dq_entered_after_the_finish_is_sent_again(pi_meet, monkeypatch):
    import meet_data

    sent = []
    monkeypatch.setattr(meet_data.bus, "emit", lambda ns, ev, d=None: sent.append(ev))
    monkeypatch.setattr(meet_data.relay, "relay_emit", lambda ev, d: None)
    monkeypatch.setattr(state, "_last_results_snapshot", _finished())
    monkeypatch.setattr(meet_data, "_results_sent", {})
    meet_data.send_results_if_changed()
    assert sent.count("results_snapshot") == 1
    meet_data.send_results_if_changed()  # nothing new for that heat
    assert sent.count("results_snapshot") == 1
    monkeypatch.setitem(state.settings, "dq_hide_times", True)
    meet_data.meet_changed()  # the DQ box, or a reload: the time goes
    assert sent.count("results_snapshot") == 2
