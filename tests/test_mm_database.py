"""Official results read live from Splash Meet Manager's database server
(server/routes/mm_database.py, docs/architecture/meet-manager-database.md).

Two halves:

* Without a database: what the reader makes of the rows MM's tables give (times,
  statuses, official heats), how those results sit on top of the meet file's, and
  how the reader behaves — off, during a test session, against another meet, a
  layout it does not know, a connection that drops, a restart.
* Against a real PostgreSQL (`TEST_DATABASE_URL`, skipped without one): the
  queries on a small database in MM's own layout, and the read-only role script
  `docs/admin.md` gives the operator.

The database here is made up, in the layout of a real MM 11 capture; no capture
is in the repository, since one holds real swimmers and MM's settings.
"""

import asyncio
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

# The meet file: heat ids as Meet Manager writes them, its database's own. Heat 1
# is official in the file; heat 2 is not yet; event 2 is a relay.
MEET = """<?xml version="1.0" encoding="UTF-8"?>
<LENEX version="3.0">
  <MEETS><MEET name="Database Meet" course="SCM">
    <SESSIONS><SESSION date="2026-12-19">
      <EVENTS>
        <EVENT eventid="1001" number="1" name="50 Free">
          <HEATS>
            <HEAT heatid="6001" number="1" status="OFFICIAL"/>
            <HEAT heatid="6002" number="2" status="UNOFFICIAL"/>
          </HEATS>
        </EVENT>
        <EVENT eventid="1002" number="2" name="4x50 Free Relay">
          <HEATS><HEAT heatid="6003" number="1"/></HEATS>
        </EVENT>
      </EVENTS>
    </SESSION></SESSIONS>
    <CLUBS>
      <CLUB name="Aqua Club" shortname="AQUA">
        <ATHLETES>
          <ATHLETE athleteid="1" lastname="Smith" firstname="Jane">
            <ENTRIES><ENTRY eventid="1001" heatid="6001" lane="3" entrytime="00:00:31.00"/></ENTRIES>
            <RESULTS><RESULT eventid="1001" heatid="6001" lane="3" swimtime="00:00:30.12"/></RESULTS>
          </ATHLETE>
          <ATHLETE athleteid="2" lastname="Doe" firstname="Mary">
            <ENTRIES><ENTRY eventid="1001" heatid="6002" lane="4" entrytime="00:00:29.50"/></ENTRIES>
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


def _heat(ev, ht):
    return next(h for h in build_heats() if (h["event"], h["heat"]) == (ev, ht))


def _lane(ev, ht, lane):
    return next(ln for ln in _heat(ev, ht)["lanes"] if ln["lane"] == lane)


@pytest.fixture
def meet(monkeypatch, tmp_path):
    """The meet above, loaded, with the database's results kept in *tmp_path*."""
    monkeypatch.setattr(state, "CONSOLE_TIMES_DIR", str(tmp_path))
    monkeypatch.setattr(paths, "MM_DATABASE_DIR", str(tmp_path / "mm_database"))
    monkeypatch.setattr(state, "_test_session", None)
    monkeypatch.setattr(state, "_test_meet_active", False)
    monkeypatch.setattr(state, "mm_db_heats", {})
    monkeypatch.setattr(state, "mm_db_uid", "")
    monkeypatch.setattr(state, "_active_meet_file", "m.lxf")
    monkeypatch.setattr(mmdb, "send_event_info", lambda: None)
    monkeypatch.setattr(mmdb, "announce_schedule", lambda: None)
    data = load_lenex(_lxf(MEET))
    state.set_lenex(data)
    monkeypatch.setattr(state, "_active_meet_uid", state.meet_uid())
    yield data
    state.clear_meet()


# ── Rows to results ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("ms", "wire"),
    [
        (30120, "00:00:30.12"),
        (140110, "00:02:20.11"),
        (812510, "00:13:32.51"),
        (3723459, "01:02:03.45"),  # thousandths are dropped, not rounded
        (0, ""),
        (None, ""),
    ],
)
def test_times_travel_as_the_meet_file_writes_them(ms, wire):
    assert mmdb.wire_time(ms) == wire


def test_the_meet_name_is_read_from_its_values_alone():
    values = "LANEMAX=I;6\nNAME=S;Invitation régionale\nNAMEEN=S;\nCITY=S;Gaspé"
    assert mmdb.meet_name(values) == "Invitation régionale"
    assert mmdb.meet_name("CITY=S;Gaspé") == ""


def test_only_official_heats_bring_results():
    """And those with no status, as the Lenex parser reads MM's export of them."""
    heats = mmdb.results_from_rows(
        [(6001, 5), (6002, 4), (6003, None), (6004, 3), (6005, None)],
        [
            (6001, 3, 30120, 0),
            (6001, 4, 30800, 2),
            (6001, 5, 0, 3),
            (6002, 4, 29900, 0),
            (6005, 2, 31000, 0),
        ],
    )
    assert heats == {
        "6001": {
            3: {"time": "00:00:30.12", "status": ""},
            4: {"time": "00:00:30.80", "status": "DSQ"},
            5: {"time": "", "status": "DNS"},
        },
        "6002": None,  # unofficial
        "6003": {},  # no status, no results yet
        "6004": None,  # running
        "6005": {2: {"time": "00:00:31.00", "status": ""}},  # timed by hand
    }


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
        (12, "SICK"),
        (13, "OTL"),
        (14, ""),  # ADV, a caution: the swim counts
        (99, "RJC"),
        (42, ""),  # a code nobody knows reads as a finish, as in the parser
        (None, ""),
    ],
)
def test_every_result_status_reads_as_the_meet_file_would(code, status):
    heats = mmdb.results_from_rows([(1, 5)], [(1, 3, 30120, code)])
    assert heats["1"][3]["status"] == status


# ── On top of the meet file ───────────────────────────────────────────────────


def test_the_database_results_reach_the_schedule(meet):
    assert state.set_mm_db_results(
        state.meet_uid(),
        {
            "6001": {3: {"time": "00:00:30.10", "status": ""}},
            "6002": {4: {"time": "00:00:29.90", "status": "DSQ"}},
            "6003": {2: {"time": "00:01:58.70", "status": ""}},
        },
    )
    assert _lane(1, 1, 3)["result_time"] == "00:00:30.10"  # corrected after export
    assert _lane(1, 2, 4)["result_status"] == "DSQ"
    assert _heat(1, 2)["official"] is True
    assert _lane(2, 1, 2)["result_time"] == "00:01:58.70"  # the relay
    assert state.meet.results[1][2][4]["status"] == "DSQ"


def test_a_heat_taken_back_from_official_loses_the_files_results(meet):
    state.set_mm_db_results(state.meet_uid(), {"6001": None})
    assert _lane(1, 1, 3)["result_time"] == ""
    assert _heat(1, 1)["official"] is False


def test_a_heat_the_database_does_not_hold_keeps_the_files(meet):
    state.set_mm_db_results(state.meet_uid(), {"6002": None})
    assert _lane(1, 1, 3)["result_time"] == "00:00:30.12"


def test_nothing_changes_twice(meet):
    heats = {"6001": {3: {"time": "00:00:30.10", "status": ""}}}
    assert state.set_mm_db_results(state.meet_uid(), heats)
    assert not state.set_mm_db_results(state.meet_uid(), dict(heats))


def test_a_reexported_meet_file_keeps_the_database_results(meet):
    state.set_mm_db_results(
        state.meet_uid(), {"6002": {4: {"time": "00:00:29.90", "status": ""}}}
    )
    state.set_lenex(load_lenex(_lxf(MEET)))  # an upload on /mm or the drop box
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.90"


def test_another_meet_never_gets_them(meet):
    state.set_mm_db_results(
        state.meet_uid(), {"6002": {4: {"time": "00:00:29.90", "status": ""}}}
    )
    other = MEET.replace("Database Meet", "Another Meet")
    state.set_lenex(load_lenex(_lxf(other)))
    assert _lane(1, 2, 4)["result_time"] == ""


def test_the_results_survive_a_restart(meet, tmp_path):
    uid = state.meet_uid()
    state.set_mm_db_results(uid, {"6002": {4: {"time": "00:00:29.90", "status": ""}}})
    assert os.path.exists(tmp_path / "mm_database" / f"{uid}.json")
    state.mm_db_heats, state.mm_db_uid = {}, ""  # what a reboot forgets
    state.set_lenex(load_lenex(_lxf(MEET)))  # and what it does
    assert _lane(1, 2, 4)["result_time"] == "00:00:29.90"


def test_a_test_session_writes_nothing(meet, monkeypatch, tmp_path):
    monkeypatch.setattr(state, "_test_session", "replay.serial")
    state.set_mm_db_results(state.meet_uid(), {"6001": None})
    assert not os.path.exists(tmp_path / "mm_database")


def test_a_deleted_meet_forgets_them(meet, tmp_path):
    uid = state.meet_uid()
    state.set_mm_db_results(uid, {"6001": None})
    state.discard_mm_db_results()
    assert not os.path.exists(tmp_path / "mm_database" / f"{uid}.json")
    assert state.mm_db_heats == {}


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
        self.heats = {"6002": {4: {"time": "00:00:29.90", "status": ""}}}
        self.marker = 100
        self.down = False
        self.layout = None  # a column missing, when set
        self.reads = 0
        self.connects = 0
        monkeypatch.setattr(mmdb, "check_schema", self._check)
        monkeypatch.setattr(mmdb, "read_marker", self._marker)
        monkeypatch.setattr(mmdb, "read_meet", self._meet)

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
        return self.meet_info, self.heats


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
    assert reader.status == {
        **reader.status,
        "state": "other_meet",
        "meet": "Another Meet",
    }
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
    server.heats = {"6002": {4: {"time": "00:00:29.80", "status": ""}}}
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
    server.heats = {"6002": {4: {"time": "00:00:29.70", "status": ""}}}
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
CREATE TABLE swimresult (swimresultid integer PRIMARY KEY, athleteid integer,
                         heatid integer, lane smallint, swimtime integer,
                         resultstatus smallint, padtime integer);
CREATE TABLE relay (relayid integer PRIMARY KEY, clubid integer, heatid integer,
                    lane smallint, swimtime integer, resultstatus smallint,
                    padtime integer);
INSERT INTO bsglobal VALUES
  ('MEETVALUES', E'LANEMAX=I;6\\nNAME=S;Database Meet\\nCITY=S;Somewhere'),
  ('BSDB_DDL_VERSION_APPLICATION', '20260901'),
  ('SETTINGS_LiveResults', E'ESwrAppPassword=not-for-splouch');
INSERT INTO bsmessage (created, data) VALUES (now(), 'xTBSNotificationMessage;HEAT;0;3;6001');
INSERT INTO swimsession VALUES (1058, 'Session 1', '2026-12-19', '1800-01-01 08:30');
INSERT INTO swimevent VALUES (1001, 1, 1, 1058, '1000-01-01 09:23:56'),
                             (1002, 2, 1, 1058, NULL);
INSERT INTO heat VALUES (6001, 1001, 1, 5, NULL), (6002, 1001, 2, 4, NULL),
                        (6003, 1002, 1, 5, NULL);
INSERT INTO swimresult VALUES (1, 1, 6001, 3, 30120, 0, 30150),
                              (2, 2, 6002, 4, 29900, 0, 29910);
INSERT INTO relay VALUES (1, 1, 6003, 2, 118700, 2, 118650);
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
    meet_info, heats = mmdb.read_meet(conn)
    assert meet_info == INFO
    assert state.uid_from_meet_info(meet_info) == state.uid_from_meet_info(
        load_lenex(_lxf(MEET)).meet_info
    )
    assert heats == {
        "6001": {3: {"time": "00:00:30.12", "status": ""}},
        "6002": None,
        "6003": {2: {"time": "00:01:58.70", "status": "DSQ"}},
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
            assert admin.execute("SELECT count(*) FROM swimresult").fetchone()[0] == 2
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            admin.execute("UPDATE heat SET racestatus = 5")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            admin.execute("SELECT * FROM swimevent")  # not a table it reads
    finally:
        admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
