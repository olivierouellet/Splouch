"""The meet read live from Splash Meet Manager's database server
(server/routes/mm_database.py, server/meet_parsers/mm_export.py,
docs/architecture/meet-manager-database.md).

Three parts:

* Rows to Lenex: what `mm_export.document` writes for the rows MM's tables give,
  read back by the meet file's own parser: lanes, swimmers, seeds, times,
  statuses, rounds, extra heats, finals, sessions and the meet's details.
* The meet from the database: the loaded meet as MM has it — a reseed, a
  scratch, an event or a session added after the export, official results —
  and when the file stands in for it; how the reader behaves: off, during a test
  session, against another meet, a layout it does not know, a connection that
  drops, a restart.
* Against a real PostgreSQL (`TEST_DATABASE_URL`, skipped without one): the
  queries on a small database in MM's own layout, and the read-only role script
  `docs/admin.md` gives the operator.

The database here is made up, in the layout of a real MM 11 capture; no capture
is in the repository, since one holds real swimmers and MM's settings.
"""

import asyncio
import copy
import os
import re
import time
import uuid
from pathlib import Path

import pytest

import paths
import state
from meet_data import build_heats
from meet_parsers import mm_export
from meet_parsers.lenex_parser import load_lenex, read_lenex
from routes import mm_database as mmdb
from test_meet_manager_results import _lxf

REPO = Path(__file__).resolve().parent.parent

# The meet file as Meet Manager exported it the day before, from the database
# `_tables` gives: heat and event ids are the database's own. Heat 1 of event 1
# is official already; heat 2 is not; event 2 is a relay; event 3 has prelims
# and a final not seeded yet.
MEET = """<?xml version="1.0" encoding="UTF-8"?>
<LENEX version="3.0">
  <MEETS><MEET name="Database Meet" city="Somewhere" course="SCM">
    <POOL lanemax="6"/>
    <SESSIONS><SESSION number="1" date="2026-12-19" daytime="08:30">
      <EVENTS>
        <EVENT eventid="1001" number="1" round="TIM" gender="F" status="SEEDED">
          <SWIMSTYLE distance="50" relaycount="1" stroke="FREE"/>
          <HEATS>
            <HEAT heatid="6001" number="1" daytime="08:30" status="OFFICIAL"/>
            <HEAT heatid="6002" number="2" daytime="08:33" status="UNOFFICIAL"/>
          </HEATS>
        </EVENT>
        <EVENT eventid="1002" number="2" round="TIM" gender="F" status="SEEDED">
          <SWIMSTYLE distance="50" relaycount="4" stroke="FREE"/>
          <HEATS><HEAT heatid="6003" number="1" daytime="08:40"/></HEATS>
        </EVENT>
        <EVENT eventid="1003" number="3" round="PRE" gender="F" status="SEEDED">
          <SWIMSTYLE distance="100" relaycount="1" stroke="BACK"/>
          <HEATS><HEAT heatid="6004" number="1" daytime="09:00"/></HEATS>
        </EVENT>
        <EVENT eventid="1004" number="3" round="FIN" gender="F" preveventid="1003">
          <SWIMSTYLE distance="100" relaycount="1" stroke="BACK"/>
        </EVENT>
      </EVENTS>
    </SESSION></SESSIONS>
    <CLUBS>
      <CLUB name="Aqua Club" code="AQUA">
        <ATHLETES>
          <ATHLETE athleteid="1" lastname="Smith" firstname="Jane">
            <ENTRIES><ENTRY eventid="1001" heatid="6001" lane="3" entrytime="00:00:31.00" entrycourse="SCM"/></ENTRIES>
            <RESULTS><RESULT eventid="1001" heatid="6001" lane="3" swimtime="00:00:30.12"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="2" lastname="Doe" firstname="Mary">
            <ENTRIES>
              <ENTRY eventid="1001" heatid="6002" lane="4" entrytime="00:00:29.50" entrycourse="SCM"/>
              <ENTRY eventid="1003" heatid="6004" lane="4" entrytime="00:01:10.00" entrycourse="SCM"/>
            </ENTRIES>
            <RESULTS>
              <RESULT eventid="1001" heatid="6002" lane="4" swimtime="NT"/>
              <RESULT eventid="1003" heatid="6004" lane="4" swimtime="NT"/>
            </RESULTS>
          </ATHLETE>
        </ATHLETES>
        <RELAYS>
          <RELAY relayid="1" number="1">
            <ENTRIES><ENTRY eventid="1002" heatid="6003" lane="2" entrytime="00:02:00.00" entrycourse="SCM"/></ENTRIES>
            <RESULTS><RESULT eventid="1002" heatid="6003" lane="2" swimtime="NT"/></RESULTS>
          </RELAY>
        </RELAYS>
      </CLUB>
    </CLUBS>
  </MEET></MEETS>
</LENEX>"""

INFO = {"name": "Database Meet", "sessions": [{"date": "2026-12-19"}]}


def _session(sid=1058, number=1, date="2026-12-19", **more):
    return {
        "swimsessionid": sid,
        "sessionnumber": number,
        "name": "",
        "date": date,
        "daytime": "08:30",
        "endtime": None,
        "warmupfrom": None,
        "warmupuntil": None,
        "course": 0,
        "lanemin": 0,
        "lanemax": 0,
        **more,
    }


def _event(eid, number, distance, stroke=1, sortcode=1, **more):
    return {
        "swimeventid": eid,
        "eventnumber": number,
        "round": 1,
        "gender": 2,
        "sortcode": sortcode,
        "preveventid": -1,
        "swimsessionid": 1058,
        "distance": distance,
        "relaycount": 1,
        "stroke": stroke,
        "stylename": "",
        "stylecode": "",
        "styleuid": 0,
        **more,
    }


def _heat(hid, eid, number, status=None, daytime=None, **more):
    return {
        "heatid": hid,
        "swimeventid": eid,
        "seedeventid": None,
        "heatnumber": number,
        "racestatus": status,
        "daytime": daytime,
        "agegroupid": None,
        "finalcode": "",
        **more,
    }


def _swim(hid, lane, athlete, seed, ms=0, status=0, course=2):
    return {
        "heatid": hid,
        "lane": lane,
        "athleteid": athlete,
        "entrytime": seed,
        "entrycourse": course,
        "swimtime": ms,
        "resultstatus": status,
    }


def _team(rid, hid, lane, seed, ms=0, status=0, name="", number=1, club=1):
    return {
        "relayid": rid,
        "clubid": club,
        "name": name,
        "teamnumber": number,
        "heatid": hid,
        "lane": lane,
        "entrytime": seed,
        "entrycourse": 2,
        "swimtime": ms,
        "resultstatus": status,
    }


def _athlete(aid, first, last, prefix="", club=1):
    return {
        "athleteid": aid,
        "clubid": club,
        "firstname": first,
        "lastname": last,
        "nameprefix": prefix,
    }


def _tables():
    """What MM's database holds at first: the file's meet, nothing changed."""
    return {
        "meetvalues": "LANEMAX=I;6\nNAME=S;Database Meet\nCITY=S;Somewhere\nCOURSE=I;2",
        "sessions": [_session()],
        "events": [
            _event(1001, 1, 50, sortcode=1),
            _event(1002, 2, 50, sortcode=2, relaycount=4),
            _event(1003, 3, 100, stroke=2, sortcode=3, round=2),
            _event(1004, 3, 100, stroke=2, sortcode=4, round=9, preveventid=1003),
        ],
        "agegroups": [],
        "heats": [
            _heat(6001, 1001, 1, 5, "08:30"),
            _heat(6002, 1001, 2, 4, "08:33"),
            _heat(6003, 1002, 1, None, "08:40"),
            _heat(6004, 1003, 1, None, "09:00"),
        ],
        "entries": [
            _swim(6001, 3, 1, 31000, 30120),
            _swim(6002, 4, 2, 29500),
            _swim(6004, 4, 2, 70000),
        ],
        "relays": [_team(1, 6003, 2, 120000)],
        "legs": [],
        "athletes": [_athlete(1, "Jane", "Smith"), _athlete(2, "Mary", "Doe")],
        "clubs": [{"clubid": 1, "code": "AQUA", "shortname": "", "name": "Aqua Club"}],
    }


def _read(tables):
    return read_lenex(mm_export.document(tables))


def _row(rows, **match):
    return next(r for r in rows if all(r[k] == v for k, v in match.items()))


# ── Rows to Lenex ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("ms", "wire"),
    [
        (30120, "00:00:30.12"),
        (140110, "00:02:20.11"),
        (812510, "00:13:32.51"),
        (3723459, "01:02:03.45"),  # thousandths are dropped, not rounded
        (0, ""),
        (None, ""),
        (2147483647, ""),  # MM's "no entry time"
    ],
)
def test_times_travel_as_the_meet_file_writes_them(ms, wire):
    assert mm_export.wire_time(ms) == wire


def test_the_meet_values_are_read_without_their_type():
    values = "LANEMAX=I;6\nNAME=S;Invitation régionale\nNAMEEN=S;\nCITY=S;Gaspé"
    assert mm_export.meet_name(values) == "Invitation régionale"
    assert mm_export.meet_values(values)["LANEMAX"] == "6"
    assert mm_export.meet_name("CITY=S;Gaspé") == ""


def test_the_database_reads_as_mms_own_export():
    """The check the design rests on: the document written from the database
    and the export MM made of it at the same moment read the same."""
    assert _read(_tables()) == load_lenex(_lxf(MEET))


def _lanes(tables, event=1, heat=1):
    return _read(tables).start_list[event][heat]


def test_a_lane_is_who_swims_it():
    tables = _tables()
    tables["athletes"] += [
        _athlete(3, "Lou", "Hoogenband", prefix="van den", club=2),
        _athlete(4, "Léa", "Lavoie", club=3),
        _athlete(5, "Zoé", "Roy", club=None),
    ]
    tables["clubs"] += [
        {"clubid": 2, "code": "", "shortname": "Aqua", "name": "Aqua Club"},
        {"clubid": 3, "code": "", "shortname": "", "name": "Aqua"},
    ]
    tables["entries"] += [
        _swim(6001, 4, 3, 31000),
        _swim(6001, 5, 4, 2147483647, course=0),
        _swim(6001, 6, 5, 0, course=258),
    ]
    lanes = _lanes(tables)
    assert {n: (x["name"], x["first"], x["club"]) for n, x in lanes.items()} == {
        3: ("Jane Smith", "Jane", "AQUA"),
        4: ("Lou van den Hoogenband", "Lou", "Aqua"),
        5: ("Léa Lavoie", "Léa", "Aqua"),
        6: ("Zoé Roy", "Zoé", ""),  # in no club MM knows
    }
    assert {n: x["seed_time"] for n, x in lanes.items()} == {
        3: "00:00:31.00",
        4: "00:00:31.00",
        5: "NT",
        6: "",
    }


def test_a_seed_in_another_course_says_so():
    tables = _tables()
    _row(tables["entries"], heatid=6001)["entrycourse"] = 257  # LCM, and MM's flag
    assert _lanes(tables)[3]["seed_course"] == "LCM"


@pytest.mark.parametrize(
    ("code", "status"), [(6, "WDR"), (12, "SICK"), (99, "RJC"), (3, "DNS")]
)
def test_a_swimmer_who_will_not_swim_leaves_the_lane_empty(code, status):
    tables = _tables()
    entry = _row(tables["entries"], heatid=6001)
    entry["swimtime"], entry["resultstatus"] = 0, code
    meet = _read(tables)
    assert meet.start_list[1][1] == {}
    assert meet.results[1][1] == {3: {"time": "", "status": status}}


def test_a_relay_is_its_team_and_its_swimmers():
    tables = _tables()
    tables["athletes"] += [_athlete(n, f"S{n}", "Swimmer") for n in range(3, 7)]
    tables["relays"] += [_team(2, 6003, 3, 121000, name="Aqua B", number=0)]
    tables["legs"] = [
        {"relayid": 1, "relaynumber": 2, "athleteid": 2},
        {"relayid": 1, "relaynumber": 1, "athleteid": 1},
        {"relayid": 1, "relaynumber": 0, "athleteid": 3},  # not a leg
        *({"relayid": 2, "relaynumber": n - 2, "athleteid": n} for n in range(3, 7)),
        {"relayid": 2, "relaynumber": 5, "athleteid": 1},  # past the four legs
    ]
    lanes = _lanes(tables, event=2)
    assert lanes[2]["name"] == "Aqua Club 1"
    assert lanes[2]["swimmers"] == [
        {"pos": 1, "name": "Jane Smith", "first": "Jane"},
        {"pos": 2, "name": "Mary Doe", "first": "Mary"},
    ]
    assert lanes[3]["name"] == "Aqua B"
    assert [s["pos"] for s in lanes[3]["swimmers"]] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (0, ""),
        (1, ""),  # EXH: a finish
        (2, "DSQ"),
        (3, "DNS"),
        (4, "DNF"),
        (5, "DSQ"),  # unsportsmanlike conduct: Lenex `DSQ` too
        (6, "WDR"),
        (7, "DSQ"),  # 7 to 11: Swiss disqualifications and reductions
        (8, "DSQ"),
        (9, "DSQ"),
        (10, "DSQ"),
        (11, "DSQ"),
        (12, "SICK"),
        (13, "OTL"),
        (14, ""),  # ADV, a caution: the swim counts
        (99, "RJC"),
        (42, ""),  # a code nobody knows reads as a finish, as in the parser
        (None, ""),
    ],
)
def test_every_result_status_reads_as_the_meet_file_would(code, status):
    tables = _tables()
    _row(tables["entries"], heatid=6001)["resultstatus"] = code
    assert _read(tables).results[1][1][3]["status"] == status


def _attrs(root, tag):
    return [el.attrib for el in root.iter(tag)]


@pytest.mark.parametrize(
    ("racestatus", "lenex"),
    [(None, None), (2, "SEEDED"), (3, "RUNNING"), (4, "UNOFFICIAL"), (5, "OFFICIAL")],
)
def test_heats_take_the_status_mm_exports(racestatus, lenex):
    tables = _tables()
    _row(tables["heats"], heatid=6002)["racestatus"] = racestatus
    heat = _attrs(mm_export.document(tables), "HEAT")[1]
    assert heat["heatid"] == "6002"
    assert heat.get("status") == lenex


def test_an_event_is_official_once_every_heat_with_swimmers_is():
    tables = _tables()
    events = {e["eventid"]: e.get("status") for e in _attrs(_doc(tables), "EVENT")}
    assert events == {
        "1001": "SEEDED",
        "1002": "SEEDED",
        "1003": "SEEDED",
        "1004": None,
    }
    _row(tables["heats"], heatid=6002)["racestatus"] = 5
    tables["heats"].append(_heat(6005, 1001, 3, 3))  # empty, and running
    assert _attrs(_doc(tables), "EVENT")[0]["status"] == "OFFICIAL"


def _doc(tables):
    return mm_export.document(tables)


@pytest.mark.parametrize(
    ("code", "lenex"),
    [
        (1, "TIM"),
        (2, "PRE"),
        (3, "SOP"),
        (4, "QUA"),
        (5, "SOQ"),
        (6, "SEM"),
        (7, "SOS"),
        (8, "FHT"),
        (9, "FIN"),
        (17, "TIMETRIAL"),
        (18, "EXTRAHEATS"),
        (0, None),
    ],
)
def test_rounds_take_mms_codes(code, lenex):
    tables = _tables()
    _row(tables["events"], swimeventid=1001)["round"] = code
    assert _attrs(_doc(tables), "EVENT")[0].get("round") == lenex


@pytest.mark.parametrize("code", [10, 11, 12, 16])
def test_a_round_nobody_swims_is_left_out(code):
    """A ceremony, a break, MM's `ROUND2` to `ROUND6`: MM's export leaves them
    out, heats and all."""
    tables = _tables()
    tables["events"].append(_event(1009, 9, 0, sortcode=5, round=code))
    tables["heats"].append(_heat(6009, 1009, 1))
    root = _doc(tables)
    assert "1009" not in {e["eventid"] for e in _attrs(root, "EVENT")}
    assert "6009" not in {h["heatid"] for h in _attrs(root, "HEAT")}


def test_an_event_is_named_from_its_style():
    tables = _tables()
    tables["events"].append(
        _event(
            1010,
            10,
            0,
            stroke=0,
            sortcode=6,
            gender=3,
            stylename="Petit chien",
            stylecode="pc",
            styleuid=501,
        )
    )
    tables["heats"].append(_heat(6010, 1010, 1))
    names = _read(tables).event_names
    assert names[1] == "Women's 50 Freestyle"
    assert names[2] == "Women's 4x50 Freestyle Relay"
    assert names[10] == "Mixed Petit chien"
    style = _attrs(_doc(tables), "SWIMSTYLE")[-1]
    assert (style["code"], style["swimstyleid"]) == ("pc", "501")


def test_an_age_group_mm_made_up_is_left_out():
    tables = _tables()
    tables["agegroups"] = [
        {"agegroupid": 1, "swimeventid": 1001, "agemin": -1, "agemax": -1, "name": ""},
        {"agegroupid": 2, "swimeventid": 1002, "agemin": 11, "agemax": 12, "name": ""},
    ]
    root = _doc(tables)
    assert [g["agegroupid"] for g in _attrs(root, "AGEGROUP")] == ["2"]
    assert _read(tables).event_names[2] == "Women's 11-12 4x50 Freestyle Relay"


def test_a_final_per_age_group_and_a_b_final():
    """Event 3's final seeded in MM: an A and a B final for the 11-12s, and the
    13-14s' only final, which MM marks `F` and exports with no letter."""
    tables = _tables()
    tables["agegroups"] = [
        {"agegroupid": 11, "swimeventid": 1004, "agemin": 11, "agemax": 12, "name": ""},
        {"agegroupid": 13, "swimeventid": 1004, "agemin": 13, "agemax": 14, "name": ""},
    ]
    tables["heats"] += [
        _heat(6011, 1004, 1, agegroupid=13, finalcode="F"),
        _heat(6012, 1004, 2, agegroupid=11, finalcode="B"),
        _heat(6013, 1004, 3, agegroupid=11, finalcode="A"),
    ]
    tables["entries"] += [_swim(h, 4, 2, 70000) for h in (6011, 6012, 6013)]
    final = next(r for r in _read(tables).rounds if r["kind"] == "final")
    assert final["live"]
    assert final["heat_ages"] == {1: "13-14", 2: "11-12", 3: "11-12"}
    assert final["heat_finals"] == {2: "B", 3: "A"}


def test_extra_heats_are_swum_in_their_own_events():
    """A 1500 swum in extra heats (Splash): MM keeps both heats under the timed
    final, each swum in an extra-heats event of its own (`seedeventid`), between
    the heats of event 1 in the first session; the timed final is in the next."""
    tables = _tables()
    tables["sessions"].append(_session(1059, 2, "2026-12-20"))
    tables["events"] += [
        _event(1006, 4, 1500, sortcode=1, swimsessionid=1059),
        _event(1007, 4, 1500, sortcode=5, round=18, preveventid=1006),
        _event(1008, 4, 1500, sortcode=6, round=18, preveventid=1006),
    ]
    tables["heats"] += [
        _heat(6007, 1006, 1, None, "17:15", seedeventid=1007),
        _heat(6008, 1006, 2, 5, "17:58", seedeventid=1008),
    ]
    tables["entries"] += [
        _swim(6007, 3, 1, 1170000),
        _swim(6008, 4, 2, 1090000, 1111200),
    ]
    root = _doc(tables)
    under = {
        e.get("eventid"): [h.get("heatid") for h in e.iter("HEAT")]
        for e in root.iter("EVENT")
    }
    assert (under["1006"], under["1007"], under["1008"]) == ([], ["6007"], ["6008"])
    meet = read_lenex(root)
    assert {h: set(lanes) for h, lanes in meet.start_list[4].items()} == {
        1: {3},
        2: {4},
    }
    assert meet.heat_times[4] == {1: "17:15", 2: "17:58"}
    assert meet.results[4][2][4]["time"] == "00:18:31.20"
    assert not meet.warnings
    session = next(s for s in meet.meet_info["sessions"] if s["number"] == 1)
    assert 4 in session["events"]  # where its first heat is swum


def test_the_meet_and_its_sessions_as_mm_keeps_them():
    tables = _tables()
    tables["meetvalues"] = (
        "NAME=S;Database Meet\nCITY=S;Somewhere\nNATION=S;CAN\nCOURSE=I;1\n"
        "TIMING=I;3\nDEADLINE=D;20261210000000000\nFACILITYNAME=S;Aquatic Centre\n"
        "LANEMIN=I;0\nLANEMAX=I;8"
    )
    tables["sessions"] = [
        _session(
            name="Saturday morning",
            daytime="09:30",
            endtime="12:00",
            warmupfrom="08:00",
            warmupuntil="09:15",
            course=2,
            lanemin=1,
            lanemax=6,
        )
    ]
    info = _read(tables).meet_info
    assert {k: info[k] for k in ("city", "nation", "timing", "deadline", "pool")} == {
        "city": "Somewhere",
        "nation": "CAN",
        "timing": "MANUAL1",
        "deadline": "2026-12-10",
        "pool": "Aquatic Centre",
    }
    assert info["course"] == "LCM"
    assert info["lanes_lenex"] == [1, 8]  # lane 0 nowhere: the pool starts at 1
    assert info["sessions"][0] == {
        "number": 1,
        "name": "Saturday morning",
        "date": "2026-12-19",
        "daytime": "09:30",
        "endtime": "12:00",
        "warmupfrom": "08:00",
        "warmupuntil": "09:15",
        "events": [1, 2, 3],
    }


def test_an_event_in_no_session_still_reaches_the_board():
    tables = _tables()
    tables["events"].append(_event(1020, 20, 50, swimsessionid=None))
    tables["heats"].append(_heat(6020, 1020, 1))
    tables["entries"].append(_swim(6020, 1, 1, 31000))
    assert _read(tables).start_list[20][1][1]["name"] == "Jane Smith"


def test_an_unseeded_entry_or_a_heat_of_no_event_is_left_out():
    tables = _tables()
    tables["heats"].append(_heat(6099, None, 1, 5))
    tables["entries"] += [_swim(6099, 1, 1, 31000), _swim(0, 0, 1, 31000)]
    tables["relays"].append(_team(9, 0, 0, 120000))
    meet = _read(tables)
    assert meet == load_lenex(_lxf(MEET))


# ── The meet from the database ────────────────────────────────────────────────


def _heat_of(ev, ht):
    return next(h for h in build_heats() if (h["event"], h["heat"]) == (ev, ht))


def _lane(ev, ht, lane):
    return next(ln for ln in _heat_of(ev, ht)["lanes"] if ln["lane"] == lane)


def _names(ev, ht):
    return {ln["lane"]: ln["name"] for ln in _heat_of(ev, ht)["lanes"]}


@pytest.fixture
def meet(monkeypatch, tmp_path):
    """The meet above, loaded from its file, with what is read from the database
    kept in *tmp_path*."""
    monkeypatch.setattr(state, "CONSOLE_TIMES_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "MM_DATABASE_DIR", str(tmp_path / "mm_database"))
    monkeypatch.setattr(state, "_test_session", None)
    monkeypatch.setattr(state, "_test_meet_active", False)
    monkeypatch.setattr(state, "mm_db", b"")
    monkeypatch.setattr(state, "mm_db_uid", "")
    monkeypatch.setattr(state, "mm_db_read_at", 0.0)
    monkeypatch.setattr(state, "_active_meet_file", "m.lxf")
    monkeypatch.setattr(mmdb, "send_event_info", lambda: None)
    monkeypatch.setattr(mmdb, "announce_schedule", lambda: None)
    monkeypatch.setattr(mmdb.relay, "update_metadata", lambda: None)
    path = tmp_path / "m.lxf"
    path.write_bytes(_lxf(MEET).getvalue())
    state.set_lenex(load_lenex(str(path)), str(path))
    monkeypatch.setattr(state, "_active_meet_uid", state.meet_uid())
    yield str(path)
    state.clear_meet()


def _apply(tables):
    return state.set_mm_db(state.meet_uid(), mm_export.document(tables))


def test_nothing_changes_while_mm_has_what_the_file_has(meet):
    before = build_heats()
    assert _apply(_tables())
    assert state.meet.uid == state._active_meet_uid  # the database's, shown
    assert build_heats() == before


def test_a_reseed_moves_the_swimmers(meet):
    tables = _tables()
    tables["athletes"].append(_athlete(3, "Léa", "Lavoie"))
    _row(tables["entries"], heatid=6002)["lane"] = 1
    tables["entries"].append(_swim(6002, 4, 3, 30000))
    _apply(tables)
    assert _names(1, 2) == {1: "Mary Doe", 4: "Léa Lavoie"}
    assert _lane(1, 2, 4)["seed_time"] == "00:00:30.00"


def test_a_scratch_empties_the_lane(meet):
    tables = _tables()
    _row(tables["entries"], heatid=6002)["resultstatus"] = 6
    _apply(tables)
    assert _names(1, 2) == {}


def test_a_heat_added_in_mm_appears_with_its_time(meet):
    tables = _tables()
    tables["athletes"].append(_athlete(3, "Léa", "Lavoie"))
    tables["heats"].append(_heat(6005, 1001, 3, None, "08:36"))
    tables["entries"].append(_swim(6005, 5, 3, 33000))
    _apply(tables)
    assert _names(1, 3) == {5: "Léa Lavoie"}
    assert _heat_of(1, 3)["time"] == "08:36"


def test_a_heat_time_moved_in_mm_follows(meet):
    tables = _tables()
    _row(tables["heats"], heatid=6002)["daytime"] = "08:35"
    _apply(tables)
    assert _heat_of(1, 2)["time"] == "08:35"


def test_a_final_seeded_in_mm_takes_over_from_its_prelims(meet):
    assert state.meet.live_rounds == {3: "prelims"}
    tables = _tables()
    tables["heats"].append(_heat(6010, 1004, 1, None, "11:00"))
    tables["entries"].append(_swim(6010, 4, 2, 69000))
    _apply(tables)
    assert state.meet.live_rounds == {3: "final"}
    assert _names(3, 1) == {4: "Mary Doe"}
    assert _lane(3, 1, 4)["seed_time"] == "00:01:09.00"


def test_an_event_added_in_mm_reaches_the_schedule(meet):
    """What the file never had: a swim-off for event 3's prelims, with the two
    tied swimmers, and an event of its own."""
    tables = _tables()
    tables["athletes"].append(_athlete(3, "Léa", "Lavoie"))
    tables["events"] += [
        _event(1011, 3, 100, stroke=2, sortcode=5, round=3, preveventid=1003),
        _event(1012, 12, 200, stroke=5, sortcode=6),
    ]
    tables["heats"] += [_heat(6011, 1011, 1, None, "09:30"), _heat(6012, 1012, 1)]
    tables["entries"] += [
        _swim(6011, 3, 2, 70100),
        _swim(6011, 4, 3, 70100),
        _swim(6012, 2, 1, 160000),
    ]
    _apply(tables)
    assert state.meet.live_rounds == {3: "swimoff"}
    assert _names(3, 1) == {3: "Mary Doe", 4: "Léa Lavoie"}
    assert state.meet.event_names[12] == "Women's 200 Medley"
    assert _names(12, 1) == {2: "Jane Smith"}


def test_a_session_added_in_mm_is_still_the_same_meet(meet):
    uid = state.meet_uid()
    tables = _tables()
    tables["sessions"].append(_session(1059, 2, "2026-12-20", daytime="16:00"))
    tables["events"].append(_event(1013, 13, 400, sortcode=1, swimsessionid=1059))
    tables["heats"].append(_heat(6013, 1013, 1, None, "16:00"))
    tables["entries"].append(_swim(6013, 3, 1, 300000))
    info = mm_export.meet_info(tables)
    assert state.uid_from_meet_info(info) != uid  # its own would be another
    assert state.database_meet_uid(info) == uid
    _apply(tables)
    assert state.meet_uid() == uid
    assert [s["date"] for s in state.meet.meet_info["sessions"]] == [
        "2026-12-19",
        "2026-12-20",
    ]
    assert _names(13, 1) == {3: "Jane Smith"}


@pytest.mark.parametrize(
    "info",
    [
        {"name": "Another Meet", "sessions": [{"date": "2026-12-19"}]},
        {"name": "Database Meet", "sessions": [{"date": "2026-12-20"}]},
    ],
    ids=["name", "a session date gone"],
)
def test_another_meet_keeps_its_own_uid(meet, info):
    assert state.database_meet_uid(info) == state.uid_from_meet_info(info)
    assert state.database_meet_uid(info) != state.meet_uid()


def test_the_meet_details_mm_does_not_keep_come_from_the_file(meet, tmp_path):
    path = tmp_path / "m.lxf"
    path.write_bytes(
        _lxf(
            MEET.replace(
                '<POOL lanemax="6"/>',
                '<FACILITY name="Aquatic Centre" city="Somewhere"/><POOL lanemax="6"/>',
            ).replace('course="SCM">', 'course="SCM" organizer="Aqua Club">')
        ).getvalue()
    )
    state.set_lenex(load_lenex(str(path)), str(path))
    _apply(_tables())
    assert state.meet.uid
    assert state.meet.meet_info["organizer"] == "Aqua Club"
    assert state.meet.meet_info["pool"] == "Aquatic Centre"


def test_the_database_results_reach_the_schedule(meet):
    tables = _tables()
    _row(tables["entries"], heatid=6001)["swimtime"] = 30100
    _row(tables["heats"], heatid=6002)["racestatus"] = 5
    _row(tables["entries"], heatid=6002).update(swimtime=29900, resultstatus=2)
    _row(tables["heats"], heatid=6003)["racestatus"] = 5
    tables["relays"][0]["swimtime"] = 118700
    assert _apply(tables)
    assert _lane(1, 1, 3)["result_time"] == "00:00:30.10"  # corrected after export
    assert _lane(1, 2, 4)["result_status"] == "DSQ"
    assert _heat_of(1, 2)["official"] is True
    assert _lane(2, 1, 2)["result_time"] == "00:01:58.70"  # the relay, no status
    assert state.meet.results[1][2][4]["status"] == "DSQ"


def test_an_unofficial_heat_shows_no_results(meet):
    tables = _tables()
    _row(tables["entries"], heatid=6002)["swimtime"] = 29900
    _apply(tables)
    assert _lane(1, 2, 4)["result_time"] == ""


def test_a_heat_taken_back_from_official_loses_its_results(meet):
    tables = _tables()
    _row(tables["heats"], heatid=6001)["racestatus"] = 4
    _apply(tables)
    assert _lane(1, 1, 3)["result_time"] == ""
    assert _heat_of(1, 1)["official"] is False


def test_nothing_changes_twice(meet):
    assert _apply(_tables())
    assert not _apply(copy.deepcopy(_tables()))


def _empty_heat_2():
    tables = _tables()
    _row(tables["entries"], heatid=6002)["resultstatus"] = 6
    return tables


def test_a_reexported_meet_file_keeps_the_database(meet):
    """A re-export or a drop box file landing while the database is read is no
    newer than it."""
    _apply(_empty_heat_2())
    os.utime(meet, (time.time() + 5, time.time() + 5))
    state.set_lenex(load_lenex(meet), meet)  # an upload on /mm or the drop box
    assert _names(1, 2) == {}


def test_a_newer_file_shows_until_the_database_is_read_again(meet, monkeypatch):
    """MM's PC asleep since 10:00, and a file exported at 10:30: the file is the
    newest the Pi has. Once the database answers again, it is the meet."""
    _apply(_empty_heat_2())
    monkeypatch.setattr(state, "mm_db_read_at", time.time() - 3600)
    os.utime(meet, (time.time() - 1800, time.time() - 1800))
    state.set_lenex(load_lenex(meet), meet)
    assert _names(1, 2) == {4: "Mary Doe"}
    assert state.meet_uid() == state._active_meet_uid
    assert state.confirm_mm_db(state.meet_uid())
    assert _names(1, 2) == {}
    assert not state.confirm_mm_db(state.meet_uid())  # once


def test_another_meet_never_gets_it(meet, tmp_path):
    _apply(_empty_heat_2())
    other = tmp_path / "other.lxf"
    other.write_bytes(_lxf(MEET.replace("Database Meet", "Another Meet")).getvalue())
    state.set_lenex(load_lenex(str(other)), str(other))
    assert _names(1, 2) == {4: "Mary Doe"}


def test_a_test_sessions_meet_never_gets_it(meet):
    _apply(_empty_heat_2())
    state.set_lenex(load_lenex(meet))  # no path: a test session's start lists
    assert _names(1, 2) == {4: "Mary Doe"}


def test_it_survives_a_restart(meet, tmp_path):
    uid = state.meet_uid()
    _apply(_empty_heat_2())
    saved = tmp_path / "mm_database" / f"{uid}.lef"
    assert load_lenex(str(saved)) == _read(_empty_heat_2())  # a meet file too
    document = state.mm_db
    state.mm_db, state.mm_db_uid = b"", ""  # what a reboot forgets
    state.set_lenex(load_lenex(meet), meet)  # and what it does
    assert _names(1, 2) == {}
    assert state.mm_db == document


def test_a_test_session_writes_nothing(meet, monkeypatch, tmp_path):
    monkeypatch.setattr(state, "_test_session", "replay.serial")
    _apply(_tables())
    assert not os.path.exists(tmp_path / "mm_database")


def test_a_deleted_meet_forgets_it(meet, tmp_path):
    uid = state.meet_uid()
    _apply(_tables())
    state.discard_mm_db()
    assert not os.path.exists(tmp_path / "mm_database" / f"{uid}.lef")
    assert state.mm_db == b""


# ── The reader ────────────────────────────────────────────────────────────────


class _Conn:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _Server:
    """A stand-in for MM's PostgreSQL: what each query would return, and a way to
    make it fail."""

    def __init__(self, monkeypatch):
        self.tables = _tables()
        self.official(2, 29900)
        self.marker = 100
        self.down = False
        self.layout = None  # a column missing, when set
        self.reads = 0
        self.connects = 0
        monkeypatch.setattr(mmdb, "check_schema", self._check)
        monkeypatch.setattr(mmdb, "read_marker", self._marker)
        monkeypatch.setattr(mmdb, "read_meet", self._meet)

    def official(self, heat, ms):
        """Event 1's *heat* made official, Mary Doe in lane 4 at *ms*."""
        self.tables = copy.deepcopy(self.tables)
        _row(self.tables["heats"], heatnumber=heat, swimeventid=1001)["racestatus"] = 5
        _row(self.tables["entries"], heatid=6000 + heat)["swimtime"] = ms

    def rename(self, name):
        self.tables = copy.deepcopy(self.tables)
        self.tables["meetvalues"] = f"NAME=S;{name}"

    def connect(self, cfg):
        self.connects += 1
        if self.down:
            raise OSError("connection refused")
        return _Conn()

    def _check(self, conn):
        if self.layout:
            raise mmdb.NotRecognised(self.layout)
        return "20260901", frozenset()

    def _marker(self, conn):
        if self.down:
            raise OSError("server closed the connection unexpectedly")
        return self.marker

    def _meet(self, conn, optional=frozenset()):
        self.reads += 1
        return self.tables


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def server(meet, monkeypatch):
    for key, value in {
        "mm_db_enabled": True,
        "mm_db_host": "mm-pc",
        "mm_db_name": "databasemeet",
        "mm_db_user": "splouch",
        "mm_db_password": "secret-password",
    }.items():
        monkeypatch.setitem(state.settings, key, value)
    return _Server(monkeypatch)


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def reader(server, clock):
    return mmdb.Reader(connect=server.connect, clock=clock)


def test_it_reads_the_loaded_meet(reader, server):
    summary = reader.poll()
    assert summary["official_heats"] == [{"event": 1, "heat": 2}]
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.90"
    assert reader.status["state"] == "connected"
    assert reader.status["version"] == "20260901"


def test_it_does_not_start_while_off(reader, server, monkeypatch):
    monkeypatch.setitem(state.settings, "mm_db_enabled", False)
    assert reader.poll() is None
    assert server.connects == 0
    assert reader.status["state"] == "off"


def test_it_waits_out_a_test_session(reader, server, monkeypatch):
    monkeypatch.setattr(state, "_test_session", "replay.serial")
    reader.poll()
    assert server.connects == 0
    assert reader.status["state"] == "test"


def test_it_waits_for_a_meet(reader, server, monkeypatch):
    monkeypatch.setattr(state, "_active_meet_file", "")
    reader.poll()
    assert server.connects == 0
    assert reader.status["state"] == "no_meet"


def test_another_meets_database_is_refused(reader, server):
    server.rename("Another Meet")
    assert reader.poll() is None
    assert reader.status["state"] == "other_meet"
    assert reader.status["meet"] == "Another Meet"
    assert _lane(1, 2, 4)["result_time"] == ""
    assert state.mm_db == b""


def test_a_layout_it_does_not_know_stops_it(reader, server):
    server.layout = "swimresult.resultstatus"
    reader.poll()
    assert reader.status["state"] == "unrecognised"
    assert reader.status["detail"] == "swimresult.resultstatus"
    assert server.reads == 0


def test_it_reads_again_only_when_mm_changed_something(reader, server, clock):
    reader.poll()
    reader.poll()
    assert server.reads == 1
    server.marker = 101
    server.official(2, 29800)
    reader.poll()
    assert server.reads == 2
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.80"


def test_it_reads_again_once_a_minute_anyway(reader, server, clock):
    reader.poll()
    clock.now += mmdb.FULL_READ_SECONDS
    reader.poll()
    assert server.reads == 2


def test_each_poll_confirms_what_was_read(reader, server, monkeypatch):
    reader.poll()
    monkeypatch.setattr(state, "mm_db_read_at", 0.0)
    assert reader.poll() is None  # nothing to rebuild
    assert state.mm_db_read_at > 0


def test_a_lost_connection_keeps_the_last_results(reader, server, clock):
    reader.poll()
    server.down = True
    reader.poll()
    assert reader.status["state"] == "unreachable"
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.90"
    # It waits before asking again, longer each time.
    reader.poll()
    assert server.connects == 1
    clock.now += mmdb.RETRY_SECONDS[0]
    reader.poll()
    assert server.connects == 2
    clock.now += mmdb.RETRY_SECONDS[0]
    reader.poll()
    assert server.connects == 2
    # Back, with a new result.
    server.down = False
    server.official(2, 29700)
    clock.now += mmdb.RETRY_SECONDS[-1]
    reader.poll()
    assert reader.status["state"] == "connected"
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.70"


def test_a_file_uploaded_while_mm_is_away_shows_until_it_is_back(
    reader, server, clock, meet, monkeypatch
):
    reader.poll()
    server.down = True
    reader.poll()
    # An hour without MM, and a file exported meanwhile, with heat 2 unofficial.
    monkeypatch.setattr(state, "mm_db_read_at", time.time() - 3600)
    state.set_lenex(load_lenex(meet), meet)
    assert _lane(1, 2, 4)["result_time"] == ""
    server.down = False
    clock.now += mmdb.RETRY_SECONDS[-1]
    summary = reader.poll()  # nothing changed in MM: the read confirms it
    assert summary is not None
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.90"


def test_a_session_added_in_mm_reaches_the_clouds_picker(reader, server, monkeypatch):
    sent = []
    monkeypatch.setattr(mmdb.relay, "update_metadata", lambda: sent.append(1))
    reader.poll()
    assert sent == []  # the file's days
    server.marker = 101
    server.tables = copy.deepcopy(server.tables)
    server.tables["sessions"].append(_session(1059, 2, "2026-12-20"))
    reader.poll()
    assert sent == [1]


def test_mm_page_and_settings_get_the_status_as_text(reader, server, monkeypatch):
    monkeypatch.setattr(mmdb, "reader", reader)
    reader.poll()
    shown = mmdb.status()
    assert shown["state"] == "connected"
    assert re.fullmatch(r"\d\d:\d\d:\d\d", shown["since"])
    assert re.fullmatch(r"\d\d:\d\d:\d\d", shown["changed"])
    assert shown["summary"]["official_heats"] == [{"event": 1, "heat": 2}]


# ── Settings ──────────────────────────────────────────────────────────────────


def _save(**fields):
    body = mmdb.Connection(**fields)
    return asyncio.run(mmdb.route_mm_database_save(None, body))  # ty: ignore[invalid-argument-type]


@pytest.fixture
def saved(monkeypatch):
    monkeypatch.setattr(state, "settings", dict(state.settings))
    monkeypatch.setattr(state, "save_settings_async", _noop)
    monkeypatch.setattr(mmdb.reader, "status", {"state": "off"})
    return state.settings


async def _noop():
    return None


GOOD = {
    "enabled": True,
    "host": "192.168.1.20",
    "port": 5432,
    "database": "databasemeet",
    "user": "splouch",
    "password": "secret-password",
}


def test_the_password_is_saved_and_never_sent_back(saved):
    shown = _save(**GOOD)
    assert saved["mm_db_password"] == "secret-password"
    assert "secret-password" not in repr(shown)
    assert shown["password_set"] is True
    assert "secret-password" not in repr(mmdb.view())


def test_a_blank_password_keeps_the_saved_one(saved):
    _save(**GOOD)
    _save(**{**GOOD, "password": "", "host": "mm-pc.local"})
    assert saved["mm_db_password"] == "secret-password"
    assert saved["mm_db_host"] == "mm-pc.local"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host", ""),
        ("host", "pc; rm -rf"),
        ("port", 0),
        ("port", 70000),
        ("database", "Meet 2026"),  # MM's names are lowercase, no spaces
        ("database", "2026meet"),
        ("user", ""),
        ("password", "x" * 200),
        ("password", "tab\there"),
    ],
)
def test_settings_it_cannot_use_are_refused(saved, field, value):
    out = _save(**{**GOOD, field: value})
    assert out.status_code == 400
    assert field.encode() in out.body
    assert not saved.get("mm_db_enabled")


def test_the_settings_never_go_through_the_generic_form():
    from routes.settings import _NOT_SWEPT

    assert {k for k in state.settings if k.startswith("mm_db_")} <= _NOT_SWEPT


def test_test_connection_reports_the_meet(server, meet):
    out = mmdb.test_connection(mmdb.config(), connect=server.connect)
    assert out == {
        "ok": True,
        "version": "20260901",
        "meet": "Database Meet",
        "same_meet": True,
    }
    server.down = True
    out = mmdb.test_connection(mmdb.config(), connect=server.connect)
    assert out["error"] == "unreachable"


# ── Against PostgreSQL ────────────────────────────────────────────────────────

# MM 11's own column types, for the columns read and a few beside them, holding
# `_tables()`. `split` is a table the reader has no use for.
LAYOUT = """
CREATE TABLE bsglobal (name varchar(50) NOT NULL DEFAULT '' PRIMARY KEY, data text);
CREATE TABLE bsmessage (bsmessageid serial PRIMARY KEY, created timestamp,
                        data varchar(2048));
CREATE TABLE swimsession (swimsessionid integer PRIMARY KEY, sessionnumber smallint,
                          name varchar(100), startdate timestamp, daytime timestamp,
                          course smallint, lanemin smallint, lanemax smallint);
CREATE TABLE swimstyle (swimstyleid integer PRIMARY KEY, distance integer,
                        relaycount smallint, stroke smallint, technique smallint,
                        name varchar(50), code varchar(10), uniqueid integer);
CREATE TABLE swimevent (swimeventid integer PRIMARY KEY, eventnumber smallint,
                        round smallint, gender smallint, sortcode integer,
                        preveventid integer, swimsessionid integer,
                        swimstyleid integer, daytime timestamp, officialat timestamp);
CREATE TABLE agegroup (agegroupid integer PRIMARY KEY, swimeventid integer,
                       sortcode integer, agemin smallint, agemax smallint,
                       gender smallint, name varchar(50));
CREATE TABLE heat (heatid integer PRIMARY KEY, swimeventid integer,
                   seedeventid integer, heatnumber smallint, racestatus smallint,
                   daytime timestamp, agegroupid integer, finalcode varchar(1),
                   sortcode integer);
CREATE TABLE club (clubid integer PRIMARY KEY, code varchar(10), shortname varchar(20),
                   name varchar(60), contactemail varchar(80));
CREATE TABLE athlete (athleteid integer PRIMARY KEY, clubid integer,
                      firstname varchar(30), lastname varchar(50),
                      nameprefix varchar(20), birthdate timestamp);
CREATE TABLE swimresult (swimresultid integer PRIMARY KEY, athleteid integer,
                         heatid integer, lane smallint, entrytime integer,
                         entrycourse smallint, swimtime integer,
                         resultstatus smallint, padtime integer);
CREATE TABLE relay (relayid integer PRIMARY KEY, clubid integer, name varchar(30),
                    teamnumber smallint, heatid integer, lane smallint,
                    entrytime integer, entrycourse smallint, swimtime integer,
                    resultstatus smallint, padtime integer);
CREATE TABLE relayposition (relayid integer, athleteid integer, relaynumber smallint);
CREATE TABLE split (splitid integer PRIMARY KEY, swimresultid integer,
                    distance integer, swimtime integer);
INSERT INTO bsglobal VALUES
  ('MEETVALUES', E'LANEMAX=I;6\\nNAME=S;Database Meet\\nCITY=S;Somewhere\\nCOURSE=I;2'),
  ('BSDB_DDL_VERSION_APPLICATION', '20260901'),
  ('SETTINGS_LiveResults', E'ESwrAppPassword=not-for-splouch');
INSERT INTO bsmessage (created, data) VALUES (now(), 'xTBSNotificationMessage;HEAT;0;3;6001');
INSERT INTO swimsession VALUES (1058, 1, '', '2026-12-19', '1800-01-01 08:30', 0, 0, 0);
INSERT INTO swimstyle VALUES (1, 50, 1, 1, 0, '', '', 0), (2, 50, 4, 1, 0, '', '', 0),
                             (3, 100, 1, 2, 0, '', '', 0);
INSERT INTO swimevent VALUES (1001, 1, 1, 2, 1, -1, 1058, 1, NULL, '1000-01-01 09:23:56'),
                             (1002, 2, 1, 2, 2, -1, 1058, 2, NULL, NULL),
                             (1003, 3, 2, 2, 3, -1, 1058, 3, NULL, NULL),
                             (1004, 3, 9, 2, 4, 1003, 1058, 3, NULL, NULL),
                             (1005, 0, 11, 0, 5, -1, 1058, NULL, NULL, NULL);
INSERT INTO agegroup VALUES (1, 1001, 1, -1, -1, 2, '');
INSERT INTO heat VALUES (6001, 1001, NULL, 1, 5, '1000-01-01 08:29:59.999998', NULL, '', 1),
                        (6002, 1001, NULL, 2, 4, '1000-01-01 08:33:00', NULL, '', 2),
                        (6003, 1002, NULL, 1, NULL, '1000-01-01 08:40:00.000002', NULL, '', 1),
                        (6004, 1003, NULL, 1, NULL, '1000-01-01 09:00:00', NULL, '', 1);
INSERT INTO club VALUES (1, 'AQUA', '', 'Aqua Club', 'not@for.splouch');
INSERT INTO athlete VALUES (1, 1, 'Jane', 'Smith', '', '2010-01-01'),
                           (2, 1, 'Mary', 'Doe', '', '2011-01-01');
INSERT INTO swimresult VALUES (1, 1, 6001, 3, 31000, 2, 30120, 0, 30150),
                              (2, 2, 6002, 4, 29500, 2, 0, 0, 0),
                              (3, 2, 6004, 4, 70000, 2, 0, 0, 0),
                              (4, 1, 0, 0, 33000, 2, 0, 0, 0);
INSERT INTO relay VALUES (1, 1, '', 1, 6003, 2, 120000, 2, 0, 0, 0);
"""


@pytest.fixture
def mm_pg():
    """A connection to a schema of its own in the test database, laid out as
    MM's, and dropped after."""
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set (see CONTRIBUTING.md)")
    import psycopg
    from psycopg import sql

    schema = "mm_" + uuid.uuid4().hex[:8]
    admin = psycopg.connect(url, autocommit=True)
    admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    admin.execute(sql.SQL("SET search_path = {}").format(sql.Identifier(schema)))
    for statement in LAYOUT.split(";\n"):
        if statement.strip():
            admin.execute(statement)
    conn = psycopg.connect(
        url,
        autocommit=True,
        options=f"-c search_path={schema} -c default_transaction_read_only=on",
    )
    yield conn, admin, schema
    conn.close()
    admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
    admin.close()


def test_the_queries_read_mms_layout(mm_pg):
    conn, _admin, _schema = mm_pg
    version, optional = mmdb.check_schema(conn)
    assert (version, optional) == ("20260901", frozenset())
    assert isinstance(mmdb.read_marker(conn), int)
    tables = mmdb.read_meet(conn, optional)
    assert mm_export.meet_info(tables) == INFO
    # 08:29:59.999998, to the minute as MM exports it
    assert _row(tables["heats"], heatid=6001)["daytime"] == "08:30"
    assert _row(tables["sessions"], swimsessionid=1058)["date"] == "2026-12-19"
    assert [e["athleteid"] for e in tables["entries"]] == [1, 2, 2]  # seeded only
    assert _read(tables) == load_lenex(_lxf(MEET))


def test_a_session_time_is_read_when_the_layout_has_it(mm_pg):
    conn, admin, _schema = mm_pg
    admin.execute("ALTER TABLE swimsession ADD COLUMN endtime timestamp")
    admin.execute("UPDATE swimsession SET endtime = '1800-01-01 11:59:59.999'")
    _version, optional = mmdb.check_schema(conn)
    assert optional == {"swimsession.endtime"}
    tables = mmdb.read_meet(conn, optional)
    assert tables["sessions"][0]["endtime"] == "12:00"
    assert tables["sessions"][0]["warmupfrom"] is None


def test_a_renamed_column_is_not_recognised(mm_pg):
    conn, admin, _schema = mm_pg
    admin.execute("ALTER TABLE swimresult RENAME COLUMN resultstatus TO status")
    with pytest.raises(mmdb.NotRecognised, match="swimresult.resultstatus"):
        mmdb.check_schema(conn)


def test_the_reader_cannot_write(mm_pg):
    import psycopg

    conn, _admin, _schema = mm_pg
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        conn.execute("UPDATE heat SET racestatus = 5")


def _role_script():
    """The per-database grants `docs/admin.md` gives, as written there."""
    text = (REPO / "docs" / "admin.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```sql\n(.*?)```", text, re.DOTALL)
    return next(b for b in blocks if "GRANT SELECT" in b)


def test_the_role_script_grants_every_table_the_reader_reads():
    granted = re.search(r"GRANT SELECT ON (.*?) TO", _role_script(), re.DOTALL)
    assert granted
    assert {t.strip() for t in granted.group(1).split(",")} == set(mmdb.SCHEMA)


def test_the_role_script_gives_a_login_that_reads_and_cannot_write(mm_pg):
    import psycopg
    from psycopg import sql

    _conn, admin, schema = mm_pg
    role = "splouch_" + uuid.uuid4().hex[:8]
    database = admin.execute("SELECT current_database()").fetchone()[0]
    script = (
        _role_script()
        .replace("splouch", role)
        .replace("<meet database>", database)
        .replace("public", schema)
    )
    admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
    try:
        for statement in script.split(";"):
            code = "\n".join(
                ln for ln in statement.splitlines() if not ln.strip().startswith("--")
            )
            if code.strip():
                admin.execute(code)
        with admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            assert admin.execute("SELECT count(*) FROM athlete").fetchone()[0] == 2
            for table in mmdb.SCHEMA:  # every table the reader reads
                admin.execute(
                    sql.SQL("SELECT * FROM {} LIMIT 1").format(sql.Identifier(table))
                )
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            admin.execute("UPDATE heat SET racestatus = 5")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            admin.execute("SELECT * FROM split")  # not a table it reads
    finally:
        admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
