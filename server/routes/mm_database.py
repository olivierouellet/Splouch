"""Official results read live from Splash Meet Manager's database server
(docs/architecture/meet-manager-database.md).

A site that runs Meet Manager (MM) on PostgreSQL keeps each meet in a database of
its own, and MM's clients see each other's changes at once. The server Pi reads
the same database: a heat MM marks official reaches every Schedule within a few
seconds, with nobody exporting a file. Start lists still come from the meet file
(Settings, `/mm` or the drop box); only results come from here.

Read-only, and careful with MM's server:
* MM's own tables, on a login that can only `SELECT` them (`docs/admin.md` gives the
  script). Every transaction is read-only and every statement has a timeout.
* One cheap query a poll, `max(bsmessageid)`: `bsmessage` is where MM's clients
  tell each other what changed, so the results are read again only when it moves,
  or once a minute.
* The tables and columns it reads are checked on each connection. A layout it
  does not know stops it with a message on `/mm`: it never guesses.
* Only the loaded meet: the database's meet name and session dates must give the
  loaded meet file's `meet_uid`, as an upload on `/mm` must.

What it read is kept by `state.set_mm_db_results`, on disk too, so the board keeps
the official results through a restart or a lost connection.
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

import state
from meet_data import announce_schedule, build_heats, results_summary, send_event_info
from routes.settings import _update_lock
from web import require_login

router = APIRouter()

POLL_SECONDS = 5
# The results are read again this often even when `bsmessage` has not moved: MM
# prunes that table, and a missed notification must not hide a result for long.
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
    "swimsession": {"startdate"},
    "heat": {"heatid", "racestatus"},
    "swimresult": {"heatid", "lane", "swimtime", "resultstatus"},
    "relay": {"heatid", "lane", "swimtime", "resultstatus"},
}
# `heat.racestatus` of an official heat: Lenex `OFFICIAL`. 4 is `UNOFFICIAL` and 3
# `RUNNING`, whose results are not kept. NULL is a heat with no status (or
# "created", which MM does not keep): its results are kept, as the Lenex parser
# keeps those of a HEAT without a `status`, which is how MM exports it. A heat
# timed by hand can have results and no status.
OFFICIAL = 5
# `resultstatus` → the Lenex status the meet file would carry, "" for a finish
# (see `lenex_parser.NON_FINISH_STATUSES`). 1 (`EXH`) and 14 (`ADV`, a caution)
# are finishes; 5 is a disqualification for unsportsmanlike conduct, written
# `DSQ` in Lenex too. A code not listed reads as a finish, as the parser reads a
# status it does not know.
STATUSES = {
    2: "DSQ",
    3: "DNS",
    4: "DNF",
    5: "DSQ",
    6: "WDR",
    12: "SICK",
    13: "OTL",
    99: "RJC",
}
# The `bsglobal` rows read: the meet's values (for its name) and the layout
# version. Nothing else in that table is read: it holds MM's settings, passwords
# among them.
_GLOBALS = ("MEETVALUES", "BSDB_DDL_VERSION_APPLICATION")

# MM's database names (its *Open Meet from Server* rule), a host name or address,
# and a PostgreSQL login name.
DATABASE_NAME = re.compile(r"[a-z][a-z0-9]{0,62}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.:\-]{0,252})")
USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,62}")
MAX_PASSWORD = 128


class NotRecognised(Exception):
    """The database is not a Meet Manager meet in a layout this reader knows."""


def wire_time(ms):
    """MM's milliseconds as `HH:MM:SS.hh`; "" for none (0 or NULL)."""
    if not ms or ms <= 0:
        return ""
    hundredths = ms // 10
    h, rest = divmod(hundredths, 360000)
    m, rest = divmod(rest, 6000)
    s, hh = divmod(rest, 100)
    return f"{h:02d}:{m:02d}:{s:02d}.{hh:02d}"


def meet_name(meetvalues):
    """The meet's name from `bsglobal`'s `MEETVALUES`: one `KEY=TYPE;value` a line,
    the name as `NAME=S;…`."""
    for line in (meetvalues or "").splitlines():
        key, _, rest = line.partition("=")
        if key.strip() == "NAME":
            return rest.partition(";")[2].strip()
    return ""


def results_from_rows(heat_rows, result_rows):
    """`state.mm_db_heats` from the query rows: *heat_rows* `(heatid, racestatus)`
    for every heat, *result_rows* `(heatid, lane, swimtime, resultstatus)`."""
    heats = {
        str(hid): {} if status in (OFFICIAL, None) else None
        for hid, status in heat_rows
    }
    for hid, lane, ms, status in result_rows:
        lanes = heats.get(str(hid))
        if lanes is None or lane is None:
            continue
        lanes[int(lane)] = {
            "time": wire_time(ms),
            "status": STATUSES.get(status or 0, ""),
        }
    return heats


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
    """The layout version, once the tables and columns the reader needs are all
    there; `NotRecognised` naming the first one missing otherwise."""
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
    return (row[0] or "").strip() if row else ""


def read_marker(conn):
    """`max(bsmessageid)`: it moves whenever an MM client changes something."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT max(bsmessageid) FROM bsmessage")
        return cur.fetchone()[0]


def read_meet(conn):
    """The meet's `meet_info` (its name and session dates, all `uid_from_meet_info`
    needs) and its heats (`results_from_rows`), from one snapshot."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cur.execute("SELECT data FROM bsglobal WHERE name = %s", ("MEETVALUES",))
        row = cur.fetchone()
        name = meet_name(row[0] if row else "")
        cur.execute(
            "SELECT DISTINCT to_char(startdate, 'YYYY-MM-DD') FROM swimsession"
            " WHERE startdate IS NOT NULL"
        )
        dates = sorted(d for (d,) in cur.fetchall() if d)
        cur.execute("SELECT heatid, racestatus FROM heat")
        heat_rows = cur.fetchall()
        cur.execute(
            "SELECT r.heatid, r.lane, r.swimtime, r.resultstatus"
            " FROM swimresult r JOIN heat h ON h.heatid = r.heatid"
            " WHERE h.racestatus = %(official)s OR h.racestatus IS NULL"
            " UNION ALL"
            " SELECT r.heatid, r.lane, r.swimtime, r.resultstatus"
            " FROM relay r JOIN heat h ON h.heatid = r.heatid"
            " WHERE h.racestatus = %(official)s OR h.racestatus IS NULL",
            {"official": OFFICIAL},
        )
        result_rows = cur.fetchall()
    meet_info = {"name": name, "sessions": [{"date": d} for d in dates]}
    return meet_info, results_from_rows(heat_rows, result_rows)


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
        if not state._active_meet_file or state._lenex_data is None:
            self._close()
            self._say("no_meet")
            return None
        if self.conn is None or self.conn.closed:
            if self._clock() < self.retry_at:
                return None
            try:
                self.conn = self._connect(cfg)
                version = check_schema(self.conn)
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
            return None
        meet_info, heats = read_meet(self.conn)
        self.marker, self.read_at = marker, self._clock()
        self.read_for = state._active_meet_uid
        uid = state.uid_from_meet_info(meet_info)
        if uid != state._active_meet_uid:
            self._say("other_meet", meet=meet_info["name"])
            return None
        if self.status.get("state") != "connected":
            self._say("connected", database=config()["database"])
        return apply(uid, heats, self)


def apply(uid, heats, reader=None):
    """Give the loaded meet *heats*, and tell every screen if a result changed.
    Under the meet file's lock: an upload or a drop box file may land meanwhile."""
    with _update_lock:
        if uid != state._active_meet_uid or state._test_session is not None:
            return None
        before = build_heats()
        if not state.set_mm_db_results(uid, heats):
            return None
        summary = results_summary(before, build_heats())
    send_event_info()
    announce_schedule()
    if reader is not None:
        reader.status = {**reader.status, "changed": time.time(), "summary": summary}
    official = len(summary["official_heats"])
    print(f"[mm_database] results changed: {official} heat(s) now official", flush=True)
    return summary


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
        version = check_schema(conn)
        meet_info, _heats = read_meet(conn)
    except NotRecognised as e:
        return {"ok": False, "error": "unrecognised", "detail": str(e)}
    except Exception as e:
        return {"ok": False, "error": "unreachable", "detail": _first_line(e)}
    finally:
        with contextlib.suppress(Exception):
            conn.close()
    uid = state.uid_from_meet_info(meet_info)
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
