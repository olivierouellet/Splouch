"""The meet read live from Splash Meet Manager's database server
(server/routes/mm_database.py, docs/architecture/meet-manager-database.md).

Two halves:

* Without a database: what the reader makes of the rows MM's tables give (lanes,
  swimmers, seeds, times, statuses), how the meet file is read with them — a
  reseed, a scratch, a final seeded after its prelims, official results — and how
  the reader behaves: off, during a test session, against another meet, a layout
  it does not know, a connection that drops, a restart.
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
import uuid
from pathlib import Path

import pytest

import paths
import state
from meet_data import build_heats
from meet_parsers.lenex_parser import load_lenex
from routes import mm_database as mmdb
from test_meet_manager_results import _lxf

REPO = Path(__file__).resolve().parent.parent

# The meet file as exported the day before: heat and event ids as Meet Manager
# writes them, its database's own. Heat 1 of event 1 is official already; heat 2
# is not; event 2 is a relay; event 3 has prelims and a final not seeded yet.
MEET = """<?xml version="1.0" encoding="UTF-8"?>
<LENEX version="3.0">
  <MEETS><MEET name="Database Meet" course="SCM">
    <SESSIONS><SESSION date="2026-12-19">
      <EVENTS>
        <EVENT eventid="1001" number="1" name="50 Free">
          <HEATS>
            <HEAT heatid="6001" number="1" daytime="08:30" status="OFFICIAL"/>
            <HEAT heatid="6002" number="2" daytime="08:33" status="UNOFFICIAL"/>
          </HEATS>
        </EVENT>
        <EVENT eventid="1002" number="2" name="4x50 Free Relay">
          <SWIMSTYLE distance="50" relaycount="4" stroke="FREE"/>
          <HEATS><HEAT heatid="6003" number="1" daytime="08:40"/></HEATS>
        </EVENT>
        <EVENT eventid="1003" number="3" round="PRE" name="100 Back">
          <HEATS><HEAT heatid="6004" number="1" daytime="09:00"/></HEATS>
        </EVENT>
        <EVENT eventid="1004" number="3" round="FIN" name="100 Back"/>
      </EVENTS>
    </SESSION></SESSIONS>
    <CLUBS>
      <CLUB name="Aqua Club" code="AQUA">
        <ATHLETES>
          <ATHLETE athleteid="1" lastname="Smith" firstname="Jane">
            <ENTRIES><ENTRY eventid="1001" heatid="6001" lane="3" entrytime="00:00:31.00"/></ENTRIES>
            <RESULTS><RESULT eventid="1001" heatid="6001" lane="3" swimtime="00:00:30.12"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="2" lastname="Doe" firstname="Mary">
            <ENTRIES>
              <ENTRY eventid="1001" heatid="6002" lane="4" entrytime="00:00:29.50"/>
              <ENTRY eventid="1003" heatid="6004" lane="4" entrytime="00:01:10.00"/>
            </ENTRIES>
          </ATHLETE>
        </ATHLETES>
        <RELAYS>
          <RELAY number="1">
            <ENTRIES><ENTRY eventid="1002" heatid="6003" lane="2" entrytime="00:02:00.00"/></ENTRIES>
          </RELAY>
        </RELAYS>
      </CLUB>
    </CLUBS>
  </MEET></MEETS>
</LENEX>"""

INFO = {"name": "Database Meet", "sessions": [{"date": "2026-12-19"}]}


def _swimmer(name, club="AQUA", seed="", course="SCM", swimmers=(), first=None):
    lane = {
        "name": name,
        "club": club,
        "seed_time": seed,
        "entrycourse": course,
        "swimmers": list(swimmers),
    }
    if first is not None:  # what read_meet gives; the hand-built fixtures leave it out
        lane["first"] = first
    return lane


def _heat_db(hid, status="", daytime="", lanes=None, results=None):
    return {
        "heatid": hid,
        "status": status,
        "daytime": daytime,
        "lanes": lanes or {},
        "results": results or {},
    }


def _database():
    """What MM's database holds at first: the file's meet, nothing changed."""
    return {
        "events": {
            "1001": {
                1: _heat_db(
                    "6001",
                    "OFFICIAL",
                    "08:30",
                    {3: _swimmer("Jane Smith", seed="00:00:31.00")},
                    {3: {"time": "00:00:30.12", "status": ""}},
                ),
                2: _heat_db(
                    "6002",
                    "UNOFFICIAL",
                    "08:33",
                    {4: _swimmer("Mary Doe", seed="00:00:29.50")},
                ),
            },
            "1002": {
                1: _heat_db(
                    "6003",
                    "",
                    "08:40",
                    {2: _swimmer("Aqua Club 1", seed="00:02:00.00")},
                ),
            },
            "1003": {
                1: _heat_db(
                    "6004", "", "09:00", {4: _swimmer("Mary Doe", seed="00:01:10.00")}
                ),
            },
        }
    }


def _heat(ev, ht):
    return next(h for h in build_heats() if (h["event"], h["heat"]) == (ev, ht))


def _lane(ev, ht, lane):
    return next(ln for ln in _heat(ev, ht)["lanes"] if ln["lane"] == lane)


def _names(ev, ht):
    return {ln["lane"]: ln["name"] for ln in _heat(ev, ht)["lanes"]}


@pytest.fixture
def meet(monkeypatch, tmp_path):
    """The meet above, loaded from its file, with what is read from the database
    kept in *tmp_path*."""
    monkeypatch.setattr(state, "CONSOLE_TIMES_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "MM_DATABASE_DIR", str(tmp_path / "mm_database"))
    monkeypatch.setattr(state, "_test_session", None)
    monkeypatch.setattr(state, "_test_meet_active", False)
    monkeypatch.setattr(state, "mm_db", {})
    monkeypatch.setattr(state, "mm_db_uid", "")
    monkeypatch.setattr(state, "_active_meet_file", "m.lxf")
    monkeypatch.setattr(mmdb, "send_event_info", lambda: None)
    monkeypatch.setattr(mmdb, "announce_schedule", lambda: None)
    path = tmp_path / "m.lxf"
    path.write_bytes(_lxf(MEET).getvalue())
    state.set_lenex(load_lenex(str(path)), str(path))
    monkeypatch.setattr(state, "_active_meet_uid", state.meet_uid())
    yield str(path)
    state.clear_meet()


def _apply(db):
    return state.set_mm_db(state.meet_uid(), db)


# ── Rows to the snapshot ──────────────────────────────────────────────────────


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
    assert mmdb.wire_time(ms) == wire


def test_the_meet_name_is_read_from_its_values_alone():
    values = "LANEMAX=I;6\nNAME=S;Invitation régionale\nNAMEEN=S;\nCITY=S;Gaspé"
    assert mmdb.meet_name(values) == "Invitation régionale"
    assert mmdb.meet_name("CITY=S;Gaspé") == ""


def _rows(entries=(), relays=(), legs=()):
    heats = [
        (6001, 1001, 1, 5, "08:30"),
        (6002, 1001, 2, 4, "08:33"),
        (6005, 1001, 3, None, None),
        (6006, 1001, 4, 3, None),
        (6099, None, 1, 5, None),  # a heat of no event: left out
    ]
    return mmdb.snapshot_from_rows(heats, list(entries), list(relays), list(legs))


def _entry(hid, lane, ms=30120, status=0, seed=31000, course=2, **who):
    person = (
        who.get("first", "Jane"),
        who.get("last", "Smith"),
        who.get("prefix", ""),
        who.get("code", "AQUA"),
        who.get("short", ""),
        who.get("club", "Aqua Club"),
    )
    return (hid, lane, seed, course, ms, status, *person)


def test_heats_take_the_status_and_time_mm_exports():
    heats = _rows()["events"]["1001"]
    assert {h: (x["heatid"], x["status"], x["daytime"]) for h, x in heats.items()} == {
        1: ("6001", "OFFICIAL", "08:30"),
        2: ("6002", "UNOFFICIAL", "08:33"),
        3: ("6005", "", ""),
        4: ("6006", "RUNNING", ""),
    }
    assert set(_rows()["events"]) == {"1001"}


def test_a_lane_is_who_swims_it():
    heats = _rows(
        [
            _entry(6001, 3),
            _entry(
                6001,
                4,
                first="Lou",
                last="Hoogenband",
                prefix="van den",
                code="",
                short="Aqua",
                club="Aqua Club",
            ),
            _entry(6001, 5, seed=2147483647, course=0, code="", short="", club="Aqua"),
            _entry(6001, 6, seed=0, course=258),
        ]
    )["events"]["1001"][1]["lanes"]
    # The first name rides along, so a board can shorten either part.
    jane, lou = {"first": "Jane"}, {"first": "Lou"}
    assert heats == {
        3: {**_swimmer("Jane Smith", seed="00:00:31.00"), **jane},
        4: {
            **_swimmer("Lou van den Hoogenband", club="Aqua", seed="00:00:31.00"),
            **lou,
        },
        5: {**_swimmer("Jane Smith", club="Aqua", seed="NT", course=""), **jane},
        6: {**_swimmer("Jane Smith"), **jane},  # 258: SCM, a flag the export hides
    }


@pytest.mark.parametrize(
    ("code", "status"), [(6, "WDR"), (12, "SICK"), (99, "RJC"), (3, "DNS")]
)
def test_a_swimmer_who_will_not_swim_leaves_the_lane_empty(code, status):
    heat = _rows([_entry(6001, 3, ms=0, status=code)])["events"]["1001"][1]
    assert heat["lanes"] == {}
    assert heat["results"] == {3: {"time": "", "status": status}}


def test_a_relay_is_its_team_and_its_swimmers():
    relays = [
        (1, 6001, 2, 120000, 2, 118700, 0, "", 1, "AQUA", "", "Aqua Club"),
        (2, 6001, 3, 121000, 2, 0, 0, "Aqua B", 0, "AQUA", "", "Aqua Club"),
    ]
    legs = [
        (1, 2, "Mary", "Doe", ""),
        (1, 1, "Jane", "Smith", ""),
        (1, 0, "Reserve", "Swimmer", ""),  # not a leg
    ]
    lanes = _rows(relays=relays, legs=legs)["events"]["1001"][1]["lanes"]
    assert lanes[2]["name"] == "Aqua Club 1"
    assert lanes[2]["swimmers"] == [
        {"pos": 1, "name": "Jane Smith", "first": "Jane"},
        {"pos": 2, "name": "Mary Doe", "first": "Mary"},
    ]
    assert lanes[3]["name"] == "Aqua B"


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
    heat = _rows([_entry(6001, 3, status=code)])["events"]["1001"][1]
    assert heat["results"][3]["status"] == status


# ── The meet file read with it ────────────────────────────────────────────────


def test_nothing_changes_while_mm_has_what_the_file_has(meet):
    before = build_heats()
    assert _apply(_database())
    assert build_heats() == before


def test_a_reseed_moves_the_swimmers(meet):
    db = _database()
    heat = db["events"]["1001"][2]
    heat["lanes"] = {
        1: heat["lanes"][4],
        4: _swimmer("Léa Lavoie", seed="00:00:30.00"),
    }
    _apply(db)
    assert _names(1, 2) == {1: "Mary Doe", 4: "Léa Lavoie"}
    assert _lane(1, 2, 4)["seed_time"] == "00:00:30.00"


def test_a_scratch_empties_the_lane(meet):
    db = _database()
    db["events"]["1001"][2]["lanes"] = {}
    _apply(db)
    assert _names(1, 2) == {}


def test_a_heat_added_in_mm_appears_with_its_time(meet):
    db = _database()
    db["events"]["1001"][3] = _heat_db(
        "6005", "", "08:36", {5: _swimmer("Léa Lavoie", seed="00:00:33.00")}
    )
    _apply(db)
    assert _names(1, 3) == {5: "Léa Lavoie"}
    assert _heat(1, 3)["time"] == "08:36"


def test_a_heat_time_moved_in_mm_follows(meet):
    db = _database()
    db["events"]["1001"][2]["daytime"] = "08:35"
    _apply(db)
    assert _heat(1, 2)["time"] == "08:35"


def test_a_final_seeded_in_mm_takes_over_from_its_prelims(meet):
    assert state.meet.live_rounds == {3: "prelims"}
    db = _database()
    db["events"]["1004"] = {
        1: _heat_db("6010", "", "11:00", {4: _swimmer("Mary Doe", seed="00:01:09.00")})
    }
    _apply(db)
    assert state.meet.live_rounds == {3: "final"}
    assert _names(3, 1) == {4: "Mary Doe"}
    assert _lane(3, 1, 4)["seed_time"] == "00:01:09.00"


# A 1500 swum in extra heats (Splash): the timed final holds the entries and no
# heat; each heat is swum in an extra-heats event of its own, alternating with
# event 1. MM keeps the heats under the timed final (`swimeventid` 1006).
EXTRA_HEATS = """<?xml version="1.0" encoding="UTF-8"?>
<LENEX version="3.0">
  <MEETS><MEET name="Distance Meet" course="LCM">
    <SESSIONS><SESSION date="2026-12-20" number="1">
      <EVENTS>
        <EVENT eventid="1001" number="1" order="1" name="50 Free">
          <HEATS><HEAT heatid="6001" number="1" daytime="17:00"/></HEATS>
        </EVENT>
        <EVENT eventid="1007" number="4" order="2" round="EXTRAHEATS" preveventid="1006">
          <SWIMSTYLE distance="1500" relaycount="1" stroke="FREE"/>
          <HEATS><HEAT heatid="6007" number="1" daytime="17:15"/></HEATS>
        </EVENT>
        <EVENT eventid="1008" number="4" order="3" round="EXTRAHEATS" preveventid="1006">
          <SWIMSTYLE distance="1500" relaycount="1" stroke="FREE"/>
          <HEATS><HEAT heatid="6008" number="2" daytime="17:58"/></HEATS>
        </EVENT>
      </EVENTS>
    </SESSION>
    <SESSION date="2026-12-21" number="2">
      <EVENTS>
        <EVENT eventid="1006" number="4" order="1" round="TIM" name="1500 Free">
          <SWIMSTYLE distance="1500" relaycount="1" stroke="FREE"/>
        </EVENT>
      </EVENTS>
    </SESSION></SESSIONS>
    <CLUBS>
      <CLUB name="Aqua Club" code="AQUA">
        <ATHLETES>
          <ATHLETE athleteid="1" lastname="Smith" firstname="Jane">
            <ENTRIES><ENTRY eventid="1006" heatid="6007" lane="3" entrytime="00:19:30.00"/></ENTRIES>
          </ATHLETE>
          <ATHLETE athleteid="2" lastname="Doe" firstname="Mary">
            <ENTRIES><ENTRY eventid="1006" heatid="6008" lane="4" entrytime="00:18:10.00"/></ENTRIES>
          </ATHLETE>
        </ATHLETES>
      </CLUB>
    </CLUBS>
  </MEET></MEETS>
</LENEX>"""


def _distance_heats(under=("1006", "1006")):
    """MM's two heats of the 1500, Mary Doe moved to heat 1 and heat 2 official,
    listed under the event ids *under* (MM's `swimeventid`, or the extra-heats
    events a file names)."""
    heats = {
        1: _heat_db(
            "6007",
            "",
            "17:16",
            {
                3: _swimmer("Jane Smith", seed="00:19:30.00", course="LCM"),
                4: _swimmer("Mary Doe", seed="00:18:10.00", course="LCM"),
            },
        ),
        2: _heat_db(
            "6008",
            "OFFICIAL",
            "17:58",
            {5: _swimmer("Léa Lavoie", seed="00:18:40.00", course="LCM")},
            {5: {"time": "00:18:31.20", "status": ""}},
        ),
    }
    events = {}
    for (number, heat), eid in zip(heats.items(), under, strict=True):
        events.setdefault(eid, {})[number] = heat
    return {"events": events}


@pytest.mark.parametrize(
    "under", [("1006", "1006"), ("1007", "1008")], ids=["mm", "extra-heats"]
)
def test_a_distance_event_in_extra_heats_is_read_from_the_database(under):
    file = _lxf(EXTRA_HEATS)
    meet = load_lenex(file, database=_distance_heats(under))
    assert {h: set(lanes) for h, lanes in meet.start_list[4].items()} == {
        1: {3, 4},
        2: {5},
    }
    assert meet.start_list[4][2][5]["name"] == "Léa Lavoie"
    assert meet.heat_times[4] == {1: "17:16", 2: "17:58"}
    assert meet.results[4][2][5]["time"] == "00:18:31.20"
    before = load_lenex(_lxf(EXTRA_HEATS)).start_list[4]  # the file alone
    assert {h: set(lanes) for h, lanes in before.items()} == {1: {3}, 2: {4}}


def test_the_relay_shows_its_legs_and_no_more(meet):
    db = _database()
    legs = [{"pos": p, "name": f"Swimmer {p}", "first": f"S{p}"} for p in range(1, 6)]
    db["events"]["1002"][1]["lanes"][2]["swimmers"] = legs
    _apply(db)
    assert [s["pos"] for s in _lane(2, 1, 2)["swimmers"]] == [1, 2, 3, 4]


def test_the_database_results_reach_the_schedule(meet):
    db = _database()
    db["events"]["1001"][1]["results"] = {3: {"time": "00:00:30.10", "status": ""}}
    heat2 = db["events"]["1001"][2]
    heat2["status"] = "OFFICIAL"
    heat2["results"] = {4: {"time": "00:00:29.90", "status": "DSQ"}}
    db["events"]["1002"][1]["results"] = {2: {"time": "00:01:58.70", "status": ""}}
    assert _apply(db)
    assert _lane(1, 1, 3)["result_time"] == "00:00:30.10"  # corrected after export
    assert _lane(1, 2, 4)["result_status"] == "DSQ"
    assert _heat(1, 2)["official"] is True
    assert _lane(2, 1, 2)["result_time"] == "00:01:58.70"  # the relay, no status
    assert state.meet.results[1][2][4]["status"] == "DSQ"


def test_an_unofficial_heat_shows_no_results(meet):
    db = _database()
    db["events"]["1001"][2]["results"] = {4: {"time": "00:00:29.90", "status": ""}}
    _apply(db)
    assert _lane(1, 2, 4)["result_time"] == ""


def test_a_heat_taken_back_from_official_loses_the_files_results(meet):
    db = _database()
    db["events"]["1001"][1]["status"] = "UNOFFICIAL"
    _apply(db)
    assert _lane(1, 1, 3)["result_time"] == ""
    assert _heat(1, 1)["official"] is False


def test_an_event_the_database_does_not_hold_keeps_the_files(meet):
    db = _database()
    del db["events"]["1001"]
    _apply(db)
    assert _lane(1, 1, 3)["result_time"] == "00:00:30.12"
    assert _names(1, 2) == {4: "Mary Doe"}


def test_nothing_changes_twice(meet):
    assert _apply(_database())
    assert not _apply(copy.deepcopy(_database()))


def test_a_reexported_meet_file_keeps_the_database(meet):
    db = _database()
    db["events"]["1001"][2]["lanes"] = {}
    _apply(db)
    state.set_lenex(load_lenex(meet), meet)  # an upload on /mm or the drop box
    assert _names(1, 2) == {}


def test_another_meet_never_gets_it(meet, tmp_path):
    db = _database()
    db["events"]["1001"][2]["lanes"] = {}
    _apply(db)
    other = tmp_path / "other.lxf"
    other.write_bytes(_lxf(MEET.replace("Database Meet", "Another Meet")).getvalue())
    state.set_lenex(load_lenex(str(other)), str(other))
    assert _names(1, 2) == {4: "Mary Doe"}


def test_a_test_sessions_meet_never_gets_it(meet):
    db = _database()
    db["events"]["1001"][2]["lanes"] = {}
    _apply(db)
    state.set_lenex(load_lenex(meet))  # no path: a test session's start lists
    assert _names(1, 2) == {4: "Mary Doe"}


def test_it_survives_a_restart(meet, tmp_path):
    uid = state.meet_uid()
    db = _database()
    db["events"]["1001"][2]["lanes"] = {}
    _apply(db)
    assert os.path.exists(tmp_path / "mm_database" / f"{uid}.json")
    state.mm_db, state.mm_db_uid = {}, ""  # what a reboot forgets
    state.set_lenex(load_lenex(meet), meet)  # and what it does
    assert _names(1, 2) == {}
    assert state.mm_db == db


def test_a_test_session_writes_nothing(meet, monkeypatch, tmp_path):
    monkeypatch.setattr(state, "_test_session", "replay.serial")
    _apply(_database())
    assert not os.path.exists(tmp_path / "mm_database")


def test_a_deleted_meet_forgets_it(meet, tmp_path):
    uid = state.meet_uid()
    _apply(_database())
    state.discard_mm_db()
    assert not os.path.exists(tmp_path / "mm_database" / f"{uid}.json")
    assert state.mm_db == {}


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
        self.meet_info = INFO
        self.db = _database()
        self.official(2, "00:00:29.90")
        self.marker = 100
        self.down = False
        self.layout = None  # a column missing, when set
        self.reads = 0
        self.connects = 0
        monkeypatch.setattr(mmdb, "check_schema", self._check)
        monkeypatch.setattr(mmdb, "read_marker", self._marker)
        monkeypatch.setattr(mmdb, "read_meet", self._meet)

    def official(self, heat, time):
        """Event 1's *heat* made official, Mary Doe in lane 4 at *time*."""
        self.db = copy.deepcopy(self.db)
        h = self.db["events"]["1001"][heat]
        h["status"] = "OFFICIAL"
        h["results"] = {4: {"time": time, "status": ""}}

    def connect(self, cfg):
        self.connects += 1
        if self.down:
            raise OSError("connection refused")
        return _Conn()

    def _check(self, conn):
        if self.layout:
            raise mmdb.NotRecognised(self.layout)
        return "20260901"

    def _marker(self, conn):
        if self.down:
            raise OSError("server closed the connection unexpectedly")
        return self.marker

    def _meet(self, conn):
        self.reads += 1
        return self.meet_info, self.db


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


def test_it_reads_the_loaded_meets_results(reader, server):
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
    server.meet_info = {"name": "Another Meet", "sessions": [{"date": "2026-12-19"}]}
    assert reader.poll() is None
    assert reader.status["state"] == "other_meet"
    assert reader.status["meet"] == "Another Meet"
    assert _lane(1, 2, 4)["result_time"] == ""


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
    server.official(2, "00:00:29.80")
    reader.poll()
    assert server.reads == 2
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.80"


def test_it_reads_again_once_a_minute_anyway(reader, server, clock):
    reader.poll()
    clock.now += mmdb.FULL_READ_SECONDS
    reader.poll()
    assert server.reads == 2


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
    server.official(2, "00:00:29.70")
    clock.now += mmdb.RETRY_SECONDS[-1]
    reader.poll()
    assert reader.status["state"] == "connected"
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.70"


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

# MM 11's own column types, for the columns read and a few beside them.
LAYOUT = """
CREATE TABLE bsglobal (name varchar(50) NOT NULL DEFAULT '' PRIMARY KEY, data text);
CREATE TABLE bsmessage (bsmessageid serial PRIMARY KEY, created timestamp,
                        data varchar(2048));
CREATE TABLE swimsession (swimsessionid integer PRIMARY KEY, name varchar(100),
                          startdate timestamp, daytime timestamp);
CREATE TABLE swimevent (swimeventid integer PRIMARY KEY, eventnumber smallint,
                        round smallint, swimsessionid integer, officialat timestamp);
CREATE TABLE heat (heatid integer PRIMARY KEY, swimeventid integer,
                   heatnumber smallint, racestatus smallint, daytime timestamp);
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
INSERT INTO bsglobal VALUES
  ('MEETVALUES', E'LANEMAX=I;6\\nNAME=S;Database Meet\\nCITY=S;Somewhere'),
  ('BSDB_DDL_VERSION_APPLICATION', '20260901'),
  ('SETTINGS_LiveResults', E'ESwrAppPassword=not-for-splouch');
INSERT INTO bsmessage (created, data) VALUES (now(), 'xTBSNotificationMessage;HEAT;0;3;6001');
INSERT INTO swimsession VALUES (1058, 'Session 1', '2026-12-19', '1800-01-01 08:30');
INSERT INTO swimevent VALUES (1001, 1, 1, 1058, '1000-01-01 09:23:56'),
                             (1002, 2, 1, 1058, NULL);
INSERT INTO heat VALUES (6001, 1001, 1, 5, '1000-01-01 08:29:59.999998'),
                        (6002, 1001, 2, 4, '1000-01-01 08:33:00'),
                        (6003, 1002, 1, 5, '1000-01-01 08:40:00.000002'),
                        (6004, 1002, 2, NULL, '1000-01-01 00:00:00');
INSERT INTO club VALUES (1, 'AQUA', '', 'Aqua Club', 'not@for.splouch');
INSERT INTO athlete VALUES (1, 1, 'Jane', 'Smith', '', '2010-01-01'),
                           (2, 1, 'Mary', 'Doe', '', '2011-01-01');
INSERT INTO swimresult VALUES (1, 1, 6001, 3, 31000, 2, 30120, 0, 30150),
                              (2, 2, 6002, 4, 29500, 2, 29900, 0, 29910);
INSERT INTO relay VALUES (1, 1, '', 1, 6003, 2, 120000, 2, 118700, 2, 118650);
INSERT INTO relayposition VALUES (1, 2, 2), (1, 1, 1);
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
    assert mmdb.check_schema(conn) == "20260901"
    assert isinstance(mmdb.read_marker(conn), int)
    meet_info, db = mmdb.read_meet(conn)
    assert meet_info == INFO
    assert state.uid_from_meet_info(meet_info) == state.uid_from_meet_info(
        load_lenex(_lxf(MEET)).meet_info
    )
    relay = _swimmer(
        "Aqua Club 1",
        seed="00:02:00.00",
        swimmers=[
            {"pos": 1, "name": "Jane Smith", "first": "Jane"},
            {"pos": 2, "name": "Mary Doe", "first": "Mary"},
        ],
    )
    assert db == {
        "events": {
            "1001": {
                1: _heat_db(
                    "6001",
                    "OFFICIAL",
                    "08:30",  # 08:29:59.999998, to the minute as MM exports it
                    {3: _swimmer("Jane Smith", seed="00:00:31.00", first="Jane")},
                    {3: {"time": "00:00:30.12", "status": ""}},
                ),
                2: _heat_db(
                    "6002",
                    "UNOFFICIAL",
                    "08:33",
                    {4: _swimmer("Mary Doe", seed="00:00:29.50", first="Mary")},
                    {4: {"time": "00:00:29.90", "status": ""}},
                ),
            },
            "1002": {
                1: _heat_db(
                    "6003",
                    "OFFICIAL",
                    "08:40",
                    {2: relay},
                    {2: {"time": "00:01:58.70", "status": "DSQ"}},
                ),
                2: _heat_db("6004"),  # midnight: a heat with no time
            },
        }
    }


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
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            admin.execute("UPDATE heat SET racestatus = 5")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            admin.execute("SELECT * FROM swimevent")  # not a table it reads
    finally:
        admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
