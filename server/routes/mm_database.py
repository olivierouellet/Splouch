"""The meet read live from Splash Meet Manager's database server
(docs/architecture/meet-manager-database.md).

A site that runs Meet Manager (MM) on PostgreSQL keeps each meet in a database of
its own, and MM's clients see each other's changes at once. The server Pi reads
the same database, so what the desk does in MM reaches every screen within a few
seconds, with nobody exporting a file: the whole meet, its sessions, events,
rounds, age groups and heats, who swims in each lane, and the official results.

The tables are written as the Lenex document MM would export
(`meet_parsers/mm_export.py`) and read by the meet file's own parser, so every
rule a file follows holds for the database too. The meet file loaded in Settings
names the meet and stands in for the database whenever it cannot be read.

Read-only, and careful with MM's server:
* MM's own tables, on a login that can only `SELECT` them (`docs/admin.md` gives the
  script). Every transaction is read-only and every statement has a timeout.
* One cheap query a poll, `max(bsmessageid)`: `bsmessage` is where MM's clients
  tell each other what changed, so the meet is read again only when it moves, or
  once a minute.
* The tables and columns it reads are checked on each connection. A layout it
  does not know stops it with a message on `/mm`: it never guesses.
* Only the loaded meet: the database's meet name and session dates must be the
  loaded meet file's (`state.database_meet_uid`), as an upload on `/mm` must.

What it read is kept by `state.set_mm_db`, on disk too, so the boards keep it
through a restart or a lost connection.
"""

import contextlib
import re
import threading
import time
import traceback

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

import relay
import state
from meet_data import announce_schedule, build_heats, results_summary, send_event_info
from meet_parsers import mm_export
from routes.settings import _update_lock
from web import require_login

router = APIRouter()

POLL_SECONDS = 5
# The meet is read again this often even when `bsmessage` has not moved: MM
# prunes that table, and a missed notification must not hide a change for long.
FULL_READ_SECONDS = 60
CONNECT_TIMEOUT_SECONDS = 5
STATEMENT_TIMEOUT_MS = 3000
# After a failed connection, wait this long before the next try, doubling up to
# the last: a PC asleep is not asked every 5 s all afternoon.
RETRY_SECONDS = (5, 10, 20, 40, 60)

# What the reader needs, table → columns. MM 11 (DDL 20260901); a layout without
# any of these is not one it knows.
SCHEMA = {
    "bsglobal": {"name", "data"},
    "bsmessage": {"bsmessageid"},
    "swimsession": {
        "swimsessionid",
        "sessionnumber",
        "name",
        "startdate",
        "daytime",
        "course",
        "lanemin",
        "lanemax",
    },
    "swimevent": {
        "swimeventid",
        "eventnumber",
        "round",
        "gender",
        "sortcode",
        "preveventid",
        "swimsessionid",
        "swimstyleid",
    },
    "swimstyle": {
        "swimstyleid",
        "distance",
        "relaycount",
        "stroke",
        "name",
        "code",
        "uniqueid",
    },
    "agegroup": {"agegroupid", "swimeventid", "agemin", "agemax", "name"},
    "heat": {
        "heatid",
        "swimeventid",
        "seedeventid",
        "heatnumber",
        "racestatus",
        "daytime",
        "agegroupid",
        "finalcode",
    },
    "swimresult": {
        "heatid",
        "lane",
        "athleteid",
        "entrytime",
        "entrycourse",
        "swimtime",
        "resultstatus",
    },
    "relay": {
        "relayid",
        "heatid",
        "lane",
        "clubid",
        "name",
        "teamnumber",
        "entrytime",
        "entrycourse",
        "swimtime",
        "resultstatus",
    },
    "relayposition": {"relayid", "relaynumber", "athleteid"},
    "athlete": {"athleteid", "clubid", "firstname", "lastname", "nameprefix"},
    "club": {"clubid", "code", "shortname", "name"},
}
# Read when the layout has them, and none otherwise: a session's end and warm-up
# times, which the captures did not name as columns.
OPTIONAL = {"swimsession": {"endtime", "warmupfrom", "warmupuntil"}}

# MM's database names (its *Open Meet from Server* rule), a host name or address,
# and a PostgreSQL login name.
DATABASE_NAME = re.compile(r"[a-z][a-z0-9]{0,62}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.:\-]{0,252})")
USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,62}")
MAX_PASSWORD = 128


class NotRecognised(Exception):
    """The database is not a Meet Manager meet in a layout this reader knows."""


# ── The database ──────────────────────────────────────────────────────────────


def connect(cfg):
    """A connection to MM's database, read-only for its whole life."""
    import psycopg  # here: only a Pi that turns this on ever pays for the import

    return psycopg.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname=cfg["database"],
        user=cfg["user"],
        password=cfg["password"],
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        application_name="splouch",
        options=(
            "-c default_transaction_read_only=on"
            f" -c statement_timeout={STATEMENT_TIMEOUT_MS}"
        ),
        autocommit=True,
    )


def check_schema(conn):
    """`(version, optional)`: the layout version, once the tables and columns the
    reader needs are all there, and which of `OPTIONAL` it has, as
    `{"table.column"}`. `NotRecognised` naming the first one missing otherwise."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = ANY(%s)",
            (list(SCHEMA),),
        )
        found = {}
        for table, column in cur.fetchall():
            found.setdefault(table, set()).add(column)
        for table, columns in SCHEMA.items():
            missing = sorted(columns - found.get(table, set()))
            if missing:
                raise NotRecognised(f"{table}.{missing[0]}")
        cur.execute(
            "SELECT data FROM bsglobal WHERE name = %s",
            ("BSDB_DDL_VERSION_APPLICATION",),
        )
        row = cur.fetchone()
    optional = {
        f"{table}.{column}"
        for table, columns in OPTIONAL.items()
        for column in columns
        if column in found.get(table, set())
    }
    return ((row[0] or "").strip() if row else ""), frozenset(optional)


def read_marker(conn):
    """`max(bsmessageid)`: it moves whenever an MM client changes something."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT max(bsmessageid) FROM bsmessage")
        return cur.fetchone()[0]


def _clock(column):
    """A time of day as `HH:MM`, NULL for none. MM keeps one like
    08:47:59.999998 on a dummy date and exports it to the nearest minute;
    midnight is no time, which it leaves out."""
    return (
        f"CASE WHEN {column}::time <> time '00:00' THEN"
        f" to_char({column} + interval '30 seconds', 'HH24:MI') END"
    )


def _session_clock(column, optional):
    if f"swimsession.{column}" in optional:
        return f"{_clock(column)} AS {column}"
    return f"NULL AS {column}"


def read_meet(conn, optional=frozenset()):
    """The meet's tables, as `mm_export.document` takes them, from one snapshot.
    *optional* is `check_schema`'s."""
    from psycopg.rows import dict_row

    def rows(cur, query, *args):
        cur.execute(query, args or None)
        return cur.fetchall()

    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        found = rows(cur, "SELECT data FROM bsglobal WHERE name = %s", "MEETVALUES")
        tables = {"meetvalues": found[0]["data"] if found else ""}
        tables["sessions"] = rows(
            cur,
            "SELECT swimsessionid, sessionnumber, name,"
            " to_char(startdate, 'YYYY-MM-DD') AS date,"
            f" {_clock('daytime')} AS daytime,"
            f" {_session_clock('endtime', optional)},"
            f" {_session_clock('warmupfrom', optional)},"
            f" {_session_clock('warmupuntil', optional)},"
            " course, lanemin, lanemax FROM swimsession",
        )
        tables["events"] = rows(
            cur,
            "SELECT e.swimeventid, e.eventnumber, e.round, e.gender, e.sortcode,"
            " e.preveventid, e.swimsessionid, s.distance, s.relaycount, s.stroke,"
            " s.name AS stylename, s.code AS stylecode, s.uniqueid AS styleuid"
            " FROM swimevent e LEFT JOIN swimstyle s ON s.swimstyleid = e.swimstyleid",
        )
        tables["agegroups"] = rows(
            cur, "SELECT agegroupid, swimeventid, agemin, agemax, name FROM agegroup"
        )
        tables["heats"] = rows(
            cur,
            "SELECT heatid, swimeventid, seedeventid, heatnumber, racestatus,"
            f" {_clock('daytime')} AS daytime, agegroupid, finalcode FROM heat",
        )
        # Seeded swims only: an entry with no heat (one withdrawn before seeding,
        # a reserve for a final) is in no lane.
        tables["entries"] = rows(
            cur,
            "SELECT heatid, lane, athleteid, entrytime, entrycourse, swimtime,"
            " resultstatus FROM swimresult WHERE heatid > 0",
        )
        tables["relays"] = rows(
            cur,
            "SELECT relayid, clubid, name, teamnumber, heatid, lane, entrytime,"
            " entrycourse, swimtime, resultstatus FROM relay",
        )
        tables["legs"] = rows(
            cur, "SELECT relayid, relaynumber, athleteid FROM relayposition"
        )
        tables["athletes"] = rows(
            cur,
            "SELECT athleteid, clubid, firstname, lastname, nameprefix FROM athlete",
        )
        tables["clubs"] = rows(cur, "SELECT clubid, code, shortname, name FROM club")
    return tables


# ── The reader ────────────────────────────────────────────────────────────────


def config():
    """The connection settings, as `connect` takes them."""
    s = state.settings
    return {
        "enabled": bool(s.get("mm_db_enabled")),
        "host": s.get("mm_db_host", ""),
        "port": int(s.get("mm_db_port") or 5432),
        "database": s.get("mm_db_name", ""),
        "user": s.get("mm_db_user", ""),
        "password": s.get("mm_db_password", ""),
    }


class Reader:
    """One connection and what it last saw. `poll` is one look; `_watch` calls it
    every `POLL_SECONDS` on its own thread."""

    def __init__(self, connect=connect, clock=time.monotonic):
        self._connect = connect
        self._clock = clock
        self._lock = threading.Lock()
        self.conn = None
        self.marker = None
        self.read_at = None  # `clock` time of the last full read
        self.read_for = ""  # the loaded meet's `meet_uid` at that read
        self.matched = ""  # that meet's uid, when the database held it
        self.optional = frozenset()  # `check_schema`'s optional columns
        self.failures = 0
        self.retry_at = 0.0
        # What `/mm` and Settings show: `state` is off, no_meet, test, connected,
        # unreachable, unrecognised or other_meet; `since` and `changed` are
        # wall-clock times, `detail` the server's own words for a failure.
        self.status = {"state": "off"}

    def reset(self):
        """Drop the connection and start afresh: the settings changed."""
        with self._lock:
            self._close()
            self.failures, self.retry_at, self.marker, self.read_at = 0, 0.0, None, None
            self.status = {"state": "off"}
            self.matched, self.optional = "", frozenset()

    def _close(self):
        if self.conn is not None:
            with contextlib.suppress(Exception):
                self.conn.close()
        self.conn = None

    def _say(self, kind, **more):
        if self.status.get("state") != kind:
            self.status = {"state": kind, "since": time.time(), **more}
        else:
            self.status = {**self.status, **more}

    def poll(self):
        with self._lock:
            return self._poll()

    def _poll(self):
        cfg = config()
        if not cfg["enabled"]:
            self._close()
            self._say("off")
            return None
        # A test session swaps in its own meet; the database's is not it.
        if state._test_session is not None or state._test_meet_active:
            self._say("test")
            return None
        if not state._active_meet_file or not state._lenex_path:
            self._close()
            self._say("no_meet")
            return None
        if self.conn is None or self.conn.closed:
            if self._clock() < self.retry_at:
                return None
            try:
                self.conn = self._connect(cfg)
                version, self.optional = check_schema(self.conn)
            except NotRecognised as e:
                self._close()
                self._fail("unrecognised", str(e))
                return None
            except Exception as e:
                self._close()
                self._fail("unreachable", _first_line(e))
                return None
            self.failures, self.marker, self.read_at = 0, None, None
            self.status = {
                "state": "connected",
                "since": time.time(),
                "database": cfg["database"],
                "version": version,
            }
        try:
            return self._read()
        except NotRecognised as e:
            self._close()
            self._fail("unrecognised", str(e))
        except Exception as e:
            # Not ours to judge: the connection goes, and the next poll reconnects
            # and checks the layout again.
            self._close()
            self._fail("unreachable", _first_line(e))
        return None

    def _fail(self, kind, detail):
        self.failures += 1
        wait = RETRY_SECONDS[min(self.failures, len(RETRY_SECONDS)) - 1]
        self.retry_at = self._clock() + wait
        self._say(kind, detail=detail)
        print(f"[mm_database] {kind}: {detail}", flush=True)

    def _read(self):
        marker = read_marker(self.conn)
        fresh = (
            self.read_at is not None
            and self._clock() - self.read_at < FULL_READ_SECONDS
            and self.read_for == state._active_meet_uid
        )
        if fresh and marker == self.marker:
            # Nothing changed: what was read last is still MM's, as of now.
            if self.matched and self.matched == state._active_meet_uid:
                return apply(self.matched, None, self)
            return None
        tables = read_meet(self.conn, self.optional)
        self.marker, self.read_at = marker, self._clock()
        self.read_for = state._active_meet_uid
        meet_info = mm_export.meet_info(tables)
        uid = state.database_meet_uid(meet_info)
        if uid != state._active_meet_uid:
            self.matched = ""
            self._say("other_meet", meet=meet_info["name"])
            return None
        self.matched = uid
        if self.status.get("state") != "connected":
            self._say("connected", database=config()["database"])
        return apply(uid, mm_export.document(tables), self)


def apply(uid, document, reader=None):
    """Give the loaded meet the Lenex *document* written from MM's database, or,
    for None, say that what was read last still holds; then tell every screen if
    the meet changed. Under the meet file's lock: an upload or a drop box file
    may land meanwhile."""
    with _update_lock:
        if uid != state._active_meet_uid or state._test_session is not None:
            return None
        # Most polls only confirm: nothing to rebuild unless the meet shown is
        # the file's and the database's would now take its place.
        if document is None and not state.confirm_mm_db(uid, publish=False):
            return None
        before, days = build_heats(), _session_days()
        changed = (
            state.confirm_mm_db(uid)
            if document is None
            else state.set_mm_db(uid, document)
        )
        if not changed:
            return None
        summary = results_summary(before, build_heats())
        moved = _session_days() != days
    send_event_info()
    announce_schedule()
    # The cloud's picker holds the meet's days: a session MM added is one more.
    if moved:
        relay.update_metadata()
    if reader is not None:
        reader.status = {**reader.status, "changed": time.time(), "summary": summary}
    official = len(summary["official_heats"])
    print(f"[mm_database] results changed: {official} heat(s) now official", flush=True)
    return summary


def _session_days():
    return [s.get("date", "") for s in state.meet.meet_info.get("sessions", [])]


def _first_line(e):
    return (str(e).strip().splitlines() or [type(e).__name__])[0]


reader = Reader()


def _watch():
    while True:
        try:
            reader.poll()
        except Exception as e:
            traceback.print_exception(e)
        time.sleep(POLL_SECONDS)


def start():
    """Read MM's database for as long as the server runs. Nothing while it is off."""
    threading.Thread(target=_watch, name="mm_database", daemon=True).start()


def status():
    """`reader.status` as `/mm` and Settings show it: times as text."""
    s = dict(reader.status)
    for key in ("since", "changed"):
        if s.get(key):
            s[key] = time.strftime("%H:%M:%S", time.localtime(float(s[key])))
    return s


# ── Settings ──────────────────────────────────────────────────────────────────


class Connection(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = 5432
    database: str = ""
    user: str = ""
    # "" keeps the saved one: the page never has it to send back.
    password: str = ""


def _checked(body):
    """The settings *body* asks for, or an error to show."""
    host, user = body.host.strip(), body.user.strip()
    database = body.database.strip()
    if not HOST.fullmatch(host):
        return None, "host"
    if not 1 <= body.port <= 65535:
        return None, "port"
    if not DATABASE_NAME.fullmatch(database):
        return None, "database"
    if not USER.fullmatch(user):
        return None, "user"
    if len(body.password) > MAX_PASSWORD or any(
        not c.isprintable() for c in body.password
    ):
        return None, "password"
    return {
        "enabled": body.enabled,
        "host": host,
        "port": body.port,
        "database": database,
        "user": user,
        "password": body.password or state.settings.get("mm_db_password", ""),
    }, None


def view():
    """The card in Settings → Meet Setup: never the password itself."""
    cfg = config()
    return {
        "enabled": cfg["enabled"],
        "host": cfg["host"],
        "port": cfg["port"],
        "database": cfg["database"],
        "user": cfg["user"],
        "password_set": bool(cfg["password"]),
        "status": status(),
    }


def test_connection(cfg, connect=connect):
    """What a connection with *cfg* finds, without touching the loaded meet:
    `ok`, and `version`, `meet` and `same_meet`, or `error` (a `kind` like the
    reader's status, and `detail`)."""
    try:
        conn = connect(cfg)
    except Exception as e:
        return {"ok": False, "error": "unreachable", "detail": _first_line(e)}
    try:
        version, optional = check_schema(conn)
        meet_info = mm_export.meet_info(read_meet(conn, optional))
    except NotRecognised as e:
        return {"ok": False, "error": "unrecognised", "detail": str(e)}
    except Exception as e:
        return {"ok": False, "error": "unreachable", "detail": _first_line(e)}
    finally:
        with contextlib.suppress(Exception):
            conn.close()
    uid = state.database_meet_uid(meet_info)
    return {
        "ok": True,
        "version": version,
        "meet": meet_info["name"],
        "same_meet": bool(state._active_meet_uid) and uid == state._active_meet_uid,
    }


@router.get("/mm_database", dependencies=[Depends(require_login)])
async def route_mm_database(request: Request):
    return view()


@router.post("/mm_database", dependencies=[Depends(require_login)])
async def route_mm_database_save(request: Request, body: Connection):
    cfg, bad = _checked(body)
    if bad:
        return JSONResponse({"error": bad}, status_code=400)
    for key, setting in (
        ("enabled", "mm_db_enabled"),
        ("host", "mm_db_host"),
        ("port", "mm_db_port"),
        ("database", "mm_db_name"),
        ("user", "mm_db_user"),
        ("password", "mm_db_password"),
    ):
        state.settings[setting] = cfg[key]
    await state.save_settings_async()
    await run_in_threadpool(reader.reset)
    return view()


@router.post("/mm_database_test", dependencies=[Depends(require_login)])
async def route_mm_database_test(request: Request, body: Connection):
    cfg, bad = _checked(body)
    if bad:
        return JSONResponse({"error": bad}, status_code=400)
    return await run_in_threadpool(test_connection, cfg)
