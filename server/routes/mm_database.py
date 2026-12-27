"""The meet read live from Splash Meet Manager's database server
(docs/architecture/meet-manager-database.md).

A site that runs Meet Manager (MM) on PostgreSQL keeps each meet in a database of
its own, and MM's clients see each other's changes at once. The server Pi reads
the same database, so what the desk does in MM reaches every screen within a few
seconds, with nobody exporting a file:

* each heat's lanes: who swims, their club and seed, a relay's swimmers — a
  reseed, a scratch, a final seeded after its prelims;
* each heat's time and status, and the official results.

The rest still comes from the meet file loaded in Settings: events, their names
and rounds, sessions, age groups and finals. A round is read from here only when
the file has its event; an event added in MM after the export waits for a file.

Read-only, and careful with MM's server:
* MM's own tables, on a login that can only `SELECT` them (`docs/admin.md` gives the
  script). Every transaction is read-only and every statement has a timeout.
* One cheap query a poll, `max(bsmessageid)`: `bsmessage` is where MM's clients
  tell each other what changed, so the meet is read again only when it moves, or
  once a minute.
* The tables and columns it reads are checked on each connection. A layout it
  does not know stops it with a message on `/mm`: it never guesses.
* Only the loaded meet: the database's meet name and session dates must give the
  loaded meet file's `meet_uid`, as an upload on `/mm` must.

What it read is kept by `state.set_mm_db`, on disk too, so the boards keep it
through a restart or a lost connection. The meet file is parsed again with it
(`lenex_parser.load_lenex`'s *database*), so which round of a number is live is
decided as for a file.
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
from meet_parsers.lenex_parser import (
    NOT_SWIMMING_ENTRY_STATUSES,
    _club_short,
    _last_name,
)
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
    "swimsession": {"startdate"},
    "heat": {"heatid", "swimeventid", "heatnumber", "racestatus", "daytime"},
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
# `heat.racestatus` → the Lenex HEAT status MM exports. NULL is a heat with no
# status (or "created", which MM does not keep), exported without one; 0 to 2
# never occurred and are read the same way.
HEAT_STATUSES = {3: "RUNNING", 4: "UNOFFICIAL", 5: "OFFICIAL"}
# `resultstatus` → the Lenex status the meet file would carry, "" for a finish
# (see `lenex_parser.NON_FINISH_STATUSES`). 1 (`EXH`) and 14 (`ADV`, a caution)
# are finishes; 5 is a disqualification for unsportsmanlike conduct, written
# `DSQ` in Lenex too. 7 to 11 are Swiss disqualifications and reductions, known
# only from MM's list of status names and read as `DSQ` so that none counts as a
# finish. A code not listed reads as a finish, as the parser reads a status it
# does not know.
STATUSES = {
    2: "DSQ",
    3: "DNS",
    4: "DNF",
    5: "DSQ",
    6: "WDR",
    7: "DSQ",
    8: "DSQ",
    9: "DSQ",
    10: "DSQ",
    11: "DSQ",
    12: "SICK",
    13: "OTL",
    99: "RJC",
}
# `entrycourse` → Lenex course, from its low byte: MM sets 256 on some entries
# (257, 258) for a reason the export does not show. 1 and 2 are the captures'; 3
# follows MM's list of course names, which goes on to 4 `SCM33`, 5 `SCM16`, 6
# `SCM20`, 7 `OPEN` and 8 `SCM12`, none of them in a pool this reads.
COURSES = {1: "LCM", 2: "SCM", 3: "SCY"}
COURSE_MASK = 0xFF
# MM's "no entry time", which an ENTRY writes as `entrytime="NT"`.
NO_TIME = 2147483647

# MM's database names (its *Open Meet from Server* rule), a host name or address,
# and a PostgreSQL login name.
DATABASE_NAME = re.compile(r"[a-z][a-z0-9]{0,62}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.:\-]{0,252})")
USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,62}")
MAX_PASSWORD = 128


class NotRecognised(Exception):
    """The database is not a Meet Manager meet in a layout this reader knows."""


def wire_time(ms):
    """MM's milliseconds as `HH:MM:SS.hh`; "" for none (0, NULL or `NO_TIME`)."""
    if not ms or ms <= 0 or ms >= NO_TIME:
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


def _person(first, last, prefix):
    """(full name, first name) as the parser writes them for an ATHLETE."""
    first = (first or "").strip()
    last = _last_name({"lastname": last or "", "nameprefix": prefix or ""})
    return f"{first} {last}".strip(), first


def _club(code, short, name):
    return _club_short(
        {"code": code or "", "shortname": short or "", "name": name or ""}
    )


def snapshot_from_rows(heat_rows, entry_rows, relay_rows, leg_rows):
    """`state.mm_db` from the query rows of `read_meet`:

    * *heat_rows* `(heatid, swimeventid, heatnumber, racestatus, "HH:MM")`;
    * *entry_rows* `(heatid, lane, entrytime, entrycourse, swimtime, resultstatus,
      firstname, lastname, nameprefix, club code, shortname, name)`;
    * *relay_rows* `(relayid, heatid, lane, entrytime, entrycourse, swimtime,
      resultstatus, name, teamnumber, club code, shortname, name)`;
    * *leg_rows* `(relayid, relaynumber, firstname, lastname, nameprefix)`.

    A lane whose status says the swimmer will not swim (`WDR`, `SICK`, `RJC`,
    `DNS`) is left empty, as the parser leaves an ENTRY with that status.
    """
    events, by_id = {}, {}
    for hid, eid, number, status, daytime in heat_rows:
        if eid is None or number is None:
            continue
        heat = {
            "heatid": str(hid),
            "status": HEAT_STATUSES.get(status, ""),
            "daytime": daytime or "",
            "lanes": {},
            "results": {},
        }
        events.setdefault(str(eid), {})[int(number)] = heat
        by_id[hid] = heat
    legs = {}
    for rid, pos, first, last, prefix in sorted(
        leg_rows, key=lambda r: (r[0], r[1] or 0)
    ):
        if pos is None or pos < 1:
            continue
        name, first = _person(first, last, prefix)
        if name:
            legs.setdefault(rid, []).append(
                {"pos": int(pos), "name": name, "first": first}
            )

    def seat(hid, lane, entrytime, course, swimtime, status, entry):
        heat = by_id.get(hid)
        if heat is None or lane is None:
            return
        result = STATUSES.get(status or 0, "")
        heat["results"][int(lane)] = {"time": wire_time(swimtime), "status": result}
        if result not in NOT_SWIMMING_ENTRY_STATUSES:
            heat["lanes"][int(lane)] = {
                **entry,
                "seed_time": "NT" if entrytime == NO_TIME else wire_time(entrytime),
                "entrycourse": COURSES.get((course or 0) & COURSE_MASK, ""),
            }

    for hid, lane, entrytime, course, swimtime, status, *person in entry_rows:
        first, last, prefix, code, short, club_name = person
        name, first = _person(first, last, prefix)
        seat(
            hid,
            lane,
            entrytime,
            course,
            swimtime,
            status,
            {
                "name": name,
                "first": first,
                "club": _club(code, short, club_name),
                "swimmers": [],
            },
        )
    for rid, hid, lane, entrytime, course, swimtime, status, *team in relay_rows:
        team_name, number, code, short, club_name = team
        club_full = (club_name or "").strip() or _club(code, short, "")
        name = (team_name or "").strip() or (
            f"{club_full} {number}".strip() if number else club_full
        )
        seat(
            hid,
            lane,
            entrytime,
            course,
            swimtime,
            status,
            {
                "name": name,
                "club": _club(code, short, club_name),
                "swimmers": legs.get(rid, []),
            },
        )
    return {"events": events}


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
    needs) and its heats (`snapshot_from_rows`), from one snapshot."""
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
        cur.execute(
            # MM keeps a time of day like 08:47:59.999998 and exports it to the
            # nearest minute; midnight is a heat with no time, which it leaves out.
            "SELECT heatid, swimeventid, heatnumber, racestatus,"
            " CASE WHEN daytime::time <> time '00:00' THEN"
            " to_char(daytime + interval '30 seconds', 'HH24:MI') END FROM heat"
        )
        heat_rows = cur.fetchall()
        cur.execute(
            "SELECT r.heatid, r.lane, r.entrytime, r.entrycourse, r.swimtime,"
            " r.resultstatus, a.firstname, a.lastname, a.nameprefix,"
            " c.code, c.shortname, c.name"
            " FROM swimresult r"
            " LEFT JOIN athlete a ON a.athleteid = r.athleteid"
            " LEFT JOIN club c ON c.clubid = a.clubid"
            " WHERE r.heatid IS NOT NULL"
        )
        entry_rows = cur.fetchall()
        cur.execute(
            "SELECT r.relayid, r.heatid, r.lane, r.entrytime, r.entrycourse,"
            " r.swimtime, r.resultstatus, r.name, r.teamnumber,"
            " c.code, c.shortname, c.name"
            " FROM relay r LEFT JOIN club c ON c.clubid = r.clubid"
            " WHERE r.heatid IS NOT NULL"
        )
        relay_rows = cur.fetchall()
        cur.execute(
            "SELECT p.relayid, p.relaynumber, a.firstname, a.lastname, a.nameprefix"
            " FROM relayposition p JOIN athlete a ON a.athleteid = p.athleteid"
        )
        leg_rows = cur.fetchall()
    meet_info = {"name": name, "sessions": [{"date": d} for d in dates]}
    return meet_info, snapshot_from_rows(heat_rows, entry_rows, relay_rows, leg_rows)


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
        if not state._active_meet_file or not state._lenex_path:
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
        if not state.set_mm_db(uid, heats):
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
