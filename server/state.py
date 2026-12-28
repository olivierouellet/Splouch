import asyncio
import base64
import collections
import contextlib
import hashlib
import importlib.util
import itertools
import json
import os
import os.path
import queue
import secrets
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, TextIO

import i18n
import paths
from console_decoders import DEFAULT_CONSOLE, decoder_config, make_decoder
from console_decoders.base import ConsoleDecoder

# Re-export only — see Re-exports below.
from i18n import (
    DEFAULT_THEME_COLORS,
    DEFAULT_THEME_FONTS,
    STYLED_LABEL_KEYS as STYLED_LABEL_KEYS,
    available_locales as available_locales,
    compose_event_name as compose_event_name,
    heat_name_parts as heat_name_parts,
    heat_round as heat_round,
    list_builtin_themes as list_builtin_themes,
    list_custom_themes as list_custom_themes,
    list_locales,
    load_theme as load_theme,
    parse_event_name as parse_event_name,
    resolve_labels as resolve_labels,
    translate_event_name as translate_event_name,
)
from meet_parsers.hytek_parser import HytekParser
from meet_parsers.lenex_parser import parse_document, read_lenex
from meet_parsers.meet_file import STRUCTURED, extension, load_structured, meet_files

# Re-export only — nothing in this module reads these. The redundant `X as X` is
# what says so: it is the explicit re-export form, so this block keeps being
# checked and a name that really did die still shows up as unused. Drop one when
# the last `state.X` caller goes.
from paths import (
    CONSOLE_TIMES_DIR as CONSOLE_TIMES_DIR,
    CUSTOM_DECODERS_FOLDER as CUSTOM_DECODERS_FOLDER,
    CUSTOM_SESSIONS_FOLDER as CUSTOM_SESSIONS_FOLDER,
    CUSTOM_THEME_FOLDER as CUSTOM_THEME_FOLDER,
    HOME_ICON_512_PATH as HOME_ICON_512_PATH,
    HOME_ICON_PATH as HOME_ICON_PATH,
    ICONS_DIR as ICONS_DIR,
    IMAGES_DIR as IMAGES_DIR,
    LOCALES_DIR as LOCALES_DIR,
    LOGS_DIR as LOGS_DIR,
    MEET_FOLDER,
    PICKER_DIR as PICKER_DIR,
    PROVISION_VERSION_FILE,
    PROVISIONED_MARKER,
    REPO_DIR as REPO_DIR,
    SCOREBOARD_DIR as SCOREBOARD_DIR,
    SERVICE_NAME as SERVICE_NAME,
    SESSIONS_FOLDER as SESSIONS_FOLDER,
    STATIC_DIR as STATIC_DIR,
    TEST_MEET_FOLDER as TEST_MEET_FOLDER,
    _settings_default,
    app_dir,
    session_secret as session_secret,
    settings_file,
)

# ── Re-exports ─────────────────────────────────────────────────────────────────
# Where things live now: `paths` for the filesystem layout, `i18n` for anything
# that needs only a language code — the `from i18n` and `from paths` imports
# above. Both used to be sections of this module, and almost every caller reaches
# them as `state.X`, so the names stay available here.
#
# Patch the owning module, not this one, when a test needs to redirect a
# directory: `i18n` reads `paths.LOCALES_DIR` at call time, so a name rebound on
# `state` alone would be read by nobody.

# Underscored, but reached from outside — keep them resolving off `state`.
_locale_section = i18n.locale_section
_panel_section = i18n.panel_section
_FALLBACK_LABELS = i18n._FALLBACK_LABELS


# The debug terminal needs all three; routes/debug.py imports them when it runs.
_PTY_AVAILABLE = all(importlib.util.find_spec(m) for m in ("fcntl", "pty", "termios"))

# ── Settings ───────────────────────────────────────────────────────────────────

# How long the server waits, after the console reports every lane finished, before
# publishing the results snapshot (worker.py). The Timing pane warns when the running
# value is off this and offers it back, so it is named rather than repeated.
FINISH_DEBOUNCE_DEFAULT = 3.0
# How long a finished heat waits for a console's "Official Results" before its
# results are published anyway — the console may never send one (a validation
# skipped, a cable pulled). A validation that comes later re-publishes them.
VALIDATION_TIMEOUT = 60.0

# How long a lane's clock must stay stopped before the decoder counts a completed
# length. The Timing pane warns when the running value is off this and offers it
# back, so it is named rather than repeated.
SPLIT_MIN_DEFAULT = 1.0

# `Any` values, deliberately. This is a JSON blob: `load_settings` does
# `settings.update(json.load(f))`, the Settings panel writes it back through
# `for k in settings.keys(): settings[k] = _coerce_like(...)`, and keys like
# `meet_profiles` and `home_icon_b64` appear at runtime. A TypedDict would have to
# be cast away at every one of those places, so the honest type is the loose one —
# the schema lives in settings.default.json and the panel that writes it.
settings: dict[str, Any] = {
    "meet_title": "",
    "serial_port": "COM1",
    "username": "score",
    "password": "swimming",
    "splash_url": "",
    "locale": "en",
    "num_lanes": 8,
    # The pool's first lane number: 1, or 0 for a pool numbered from lane 0. Rows on
    # every board stay 1..num_lanes (`lane_time<i>` is row i); a row's lane number is
    # i + first_lane - 1. See lane_of / row_of.
    "first_lane": 1,
    "show_name": True,
    "show_club": True,
    "show_delta": True,
    "show_position": True,
    "show_podium": True,
    # Lap counts in the delta column while a lane is swimming. Off by default:
    # only a console that reports a lap number on the wire is reliable enough to
    # put on a public board, and the CTS Gen6 count is inferred from touchpad
    # stops. Turn it on once you know which console the venue has.
    "show_laps": False,
    # Which way the lap count runs: 'up' counts lengths completed, 'down' counts
    # lengths remaining. Up is the console's own number and the safer default —
    # counting down needs `expected_splits`, which is 0 for any event whose meet
    # file carries no distance, and a countdown from an unknown total is a lie.
    "lap_direction": "up",
    # Which way a phone lists the lanes on a meet its reader has not turned around
    # yet (docs/app.md `L-26`): 'up' is lane 1 at the top, 'down' the last lane.
    # For a pool whose only stand faces the lanes the other way round.
    "lane_direction": "up",
    "results_sort": "lane",
    # A disqualified swim's console and official times left off every Schedule,
    # the cloud's included, for a federation that publishes none for a DQ: the
    # lane shows its `DSQ` alone. Off by default, as Meet Manager sends them.
    "dq_hide_times": False,
    # Which way a new TV lists the lanes ('up' = first lane at the top). Copied into
    # the TV's own entry when it first registers, then that is the TV's to change
    # under Settings → Displays → TVs; changing this later moves no TV.
    "board_lane_direction": "up",
    # Every TV that has registered, by the ID it made up on first launch
    # (scoreboard/identity.py): {device_id: {"name", "hostname", "view",
    # "lane_direction", "results_sort"}}. Kept after it
    # disconnects, so a TV keeps its name across a reboot or a meet.
    "displays": {},
    "active_theme": "default",
    "theme_colors": {
        "bg": "#0d0d0d",
        "header_bg": "#1a1a1a",
        "header_border": "#2e2e2e",
        "header_label": "#3b9eff",
        "header_value": "#e0e0e0",
        "th_text": "#666666",
        "th_bg": "#1a1a1a",
        "row_odd": "#141414",
        "row_even": "#202020",
        "row_text": "#e0e0e0",
        "time": "#FFD700",
        "delta_better": "#4CAF50",
        "delta_worse": "#808080",
        "podium_gold": "#545454",
        "podium_silver": "#424242",
        "podium_bronze": "#343434",
        "connection_lost": "#ef5350",
        "connection_lost_text": "#0d0d0d",
    },
    "theme_fonts": {
        "family": "Overpass Mono",
        "digits": "DSEG7Classic",
        "timing": "Overpass Mono",
    },
    "finish_debounce": FINISH_DEBOUNCE_DEFAULT,
    "split_min_duration": SPLIT_MIN_DEFAULT,
    "pool_length": 25,
    "touchpad_sides": 1,
    "carousel_interval": 10,
    "console_type": DEFAULT_CONSOLE,
    # Per console: {console_type: {option key: value}} — see DecoderOption.
    "console_options": {},
    # Host of a console served over TCP (Dolphin PC); unused by serial consoles.
    "console_host": "",
    # Per-meet cloud appearance overrides, keyed by meet_uid(). See
    # CLOUD_PROFILE_FIELDS / apply_meet_profile().
    "meet_profiles": {},
}

# ── Meet data ──────────────────────────────────────────────────────────────────
# The loaded meet (the LENEX dicts + the Hytek parser) lives in a single immutable
# snapshot, `meet`. Publishing a new meet swaps that one reference — atomic in
# CPython — so a reader on another thread (the worker mid-race, the relay) never
# sees a half-updated dict. Read it as `state.meet.start_list`,
# `state.meet.event_info`, …; a function that touches several fields should pin the
# snapshot once (`m = state.meet`) so it sees a consistent view even if a swap lands
# mid-read. Writers must go through set_lenex / load_event_info / clear_meet — the
# published snapshot is never mutated in place.


class _Meet:
    __slots__ = (
        "event_names",
        "start_list",
        "heat_times",
        "meet_info",
        "event_distances",
        "event_rounds",
        "event_info",
        "results",
        "live_rounds",
        "rounds",
        "warnings",
        "uid",
    )

    def __init__(
        self,
        event_names=None,
        start_list=None,
        heat_times=None,
        meet_info=None,
        event_distances=None,
        event_rounds=None,
        event_info=None,
        results=None,
        live_rounds=None,
        rounds=None,
        warnings=(),
        uid="",
    ):
        self.event_names = event_names or {}
        self.start_list = start_list or {}
        self.heat_times = heat_times or {}
        self.meet_info = meet_info or {}
        self.event_distances = event_distances or {}
        self.event_rounds = event_rounds or {}
        self.event_info = event_info if event_info is not None else HytekParser()
        # Official results from Meet Manager; see `lenex_parser.load_lenex`.
        self.results = results or {}
        # {event: round key} for a number the file gives more than one round,
        # naming the round the other fields hold; see `lenex_parser.load_lenex`.
        self.live_rounds = live_rounds or {}
        # Every round in running order, live or not (`load_lenex`); [] for Hytek.
        self.rounds = rounds or []
        # What the parser left out, for Meet Setup (`load_lenex` `warnings`).
        self.warnings = tuple(warnings)
        # The loaded meet file's `meet_uid` when this is Meet Manager's database
        # (`set_mm_db`), whose sessions may be more than the file's; "" for the
        # file itself, whose uid is its own.
        self.uid = uid


meet = _Meet()


def set_lenex(data, path=""):
    """Publish a LENEX meet atomically (from a parsers.lenex_parser result).

    *path* is the meet's own `.lxf` when it is the loaded meet (not a test
    session's): with Meet Manager's database read for that meet (`mm_db`), the
    database's meet is shown in its place (`_uses_database`).
    """
    global meet, _lenex_path, _file_data, _file_mtime
    _lenex_path = path if extension(path) == ".lxf" else ""
    _file_data = data if _lenex_path else None
    _file_mtime = 0.0
    if _lenex_path:
        with contextlib.suppress(OSError):
            _file_mtime = os.path.getmtime(path)
    uid = uid_from_meet_info(data.meet_info)
    if uid and uid != mm_db_uid:
        _load_mm_db(uid)
    meet = _shown(data)
    load_console_times()


def _meet_from(data, uid=""):
    return _Meet(
        event_names=data.event_names,
        start_list=data.start_list,
        heat_times=data.heat_times,
        meet_info=data.meet_info,
        event_distances=data.event_distances,
        event_rounds=data.event_rounds,
        results=data.results,
        live_rounds=data.live_rounds,
        rounds=data.rounds,
        warnings=data.warnings,
        uid=uid,
    )


def load_event_info(path):
    """Load a Hytek CSV into a fresh parser and publish it atomically."""
    global meet, _lenex_path, _file_data
    _lenex_path, _file_data = "", None
    p = HytekParser()
    p.load(path)
    meet = _Meet(event_info=p)
    load_console_times()


def clear_meet():
    """Drop the loaded meet atomically."""
    global meet, console_times, _lenex_path, _file_data
    meet = _Meet()
    _lenex_path, _file_data = "", None
    console_times = {}


# The console's time for every finished heat of the loaded meet, so the Schedule
# can show it until Meet Manager's official result replaces it:
# {(event, heat, round): {lane: "HH:MM:SS.hh"}}. `round` is the event's
# `meet.live_rounds` entry when the heat was swum, "" for a number with one round:
# a prelim and its final share their numbers, and the final's heat 1 must not
# show the prelim's times. Swapped whole, never mutated in place, like `meet`.
#
# Kept on disk as one append-only line per finished heat — a few hundred small
# appends a meet day, no rewrite and no fsync, because most Pis run from an SD
# card. A heat swum twice appends twice and the later line wins on replay.
console_times: dict = {}


def _console_times_path(uid):
    return os.path.join(CONSOLE_TIMES_DIR, uid + ".jsonl")


def load_console_times():
    """Replay the loaded meet's console times from disk, or start empty."""
    global console_times
    out = {}
    uid = meet_uid()
    if uid:
        try:
            with open(_console_times_path(uid), encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                        key = (
                            int(rec["event"]),
                            int(rec["heat"]),
                            rec.get("round", ""),
                        )
                        out[key] = {int(lane): t for lane, t in rec["lanes"].items()}
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue  # a line torn by a power cut
        except OSError:
            pass
    console_times = out


def record_console_heat(event, heat, lanes):
    """Remember a finished heat's console times: *lanes* is {lane: "HH:MM:SS.hh"}.

    A test session's replay is kept in memory only: its times are not the meet's.
    """
    global console_times
    if not event or not heat:
        return
    rnd = meet.live_rounds.get(event, "")
    updated = dict(console_times)
    updated[(event, heat, rnd)] = dict(lanes)
    console_times = updated
    uid = meet_uid()
    if not uid or _test_session is not None or _test_meet_active:
        return
    rec = {"event": event, "heat": heat, "lanes": {str(k): v for k, v in lanes.items()}}
    if rnd:
        rec["round"] = rnd
    line = json.dumps(rec)
    try:
        os.makedirs(CONSOLE_TIMES_DIR, exist_ok=True)
        with open(_console_times_path(uid), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as e:
        print(f"[console_times] could not save: {e!r}", flush=True)


def discard_console_times():
    """Forget the loaded meet's console times, on disk too (the meet is cleared)."""
    global console_times
    uid = meet_uid()
    if uid:
        with contextlib.suppress(OSError):
            os.remove(_console_times_path(uid))
    console_times = {}


# The meet as Splash Meet Manager's database holds it (routes/mm_database.py),
# written as the Lenex document Meet Manager would export
# (meet_parsers/mm_export.py), for the meet `mm_db_uid`: the loaded meet file's
# `meet_uid`, whatever sessions Meet Manager has added since. Swapped whole, never
# mutated in place, like `meet`, and kept on disk per meet
# (`paths.MM_DATABASE_DIR`, `<meet_uid>.lef`): rewritten whole, only when it changed.
mm_db: bytes = b""
mm_db_uid: str = ""
# When Meet Manager's database last said it holds `mm_db` (wall clock): every
# poll that reaches it, a change or not. After a restart, the `.lef`'s time.
mm_db_read_at: float = 0.0
# While the database was read this recently, it is the meet whatever file
# arrives: a re-export or a drop box file landing while it is read is no newer.
MM_DB_LIVE_SECONDS = 30
# The loaded meet's own `.lxf`; "" for any other meet file, a test session's
# meet, or no meet. Its own reading, and when it was written.
_lenex_path = ""
_file_data = None
_file_mtime = 0.0
# The meet's own details Meet Manager's database may not keep (the imports'
# `MEETVALUES` hold no organiser or host club, and no pool address): the file's,
# when the database has none.
_FILE_DETAILS = (
    "city",
    "hostclub",
    "organizer",
    "nation",
    "state",
    "deadline",
    "timing",
    "pool",
    "facility_address",
    "lanes_lenex",
)


def _mm_db_path(uid):
    return os.path.join(paths.MM_DATABASE_DIR, uid + ".lef")


def _load_mm_db(uid):
    global mm_db, mm_db_uid, mm_db_read_at
    document, read_at = b"", 0.0
    path = _mm_db_path(uid)
    try:
        with open(path, "rb") as f:
            document = f.read()
        read_at = os.path.getmtime(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"[mm_database] {path} unreadable: {e!r}", flush=True)
    mm_db, mm_db_uid, mm_db_read_at = document, uid, read_at


def database_meet_uid(meet_info):
    """The `meet_uid` of a meet read from Meet Manager's database (its name and
    session dates): the loaded meet file's when it is the same meet, else its
    own. The same meet has the file's name and every one of its session dates:
    Meet Manager can add a session, on a day of its own, after the export."""
    if _file_data is not None:
        own = _file_data.meet_info
        dates = {s.get("date") for s in own.get("sessions", []) if s.get("date")}
        found = {s.get("date") for s in meet_info.get("sessions", []) if s.get("date")}
        if own.get("name") and own["name"] == meet_info.get("name") and dates <= found:
            return uid_from_meet_info(own)
    return uid_from_meet_info(meet_info)


def _uses_database(uid):
    """Whether the loaded meet shows Meet Manager's database rather than its
    file: the database was read for it, and is newer than the file or is being
    read still. A file uploaded while the database cannot be read is newer, and
    shows until the database is read again."""
    if _file_data is None or not mm_db or uid != mm_db_uid:
        return False
    if uid != uid_from_meet_info(_file_data.meet_info):
        return False
    return (
        mm_db_read_at >= _file_mtime or time.time() - mm_db_read_at < MM_DB_LIVE_SECONDS
    )


def _shown(file_data, document=None):
    """The meet to publish for the loaded meet file *file_data*: the database's
    (*document*, else `mm_db`) when `_uses_database`, else the file's."""
    uid = uid_from_meet_info(file_data.meet_info)
    if _uses_database(uid):
        data = _database_meet(document, file_data)
        if data is not None:
            return _meet_from(data, uid)
    return _meet_from(file_data)


def _database_meet(document, file_data):
    """`mm_db` (or *document*, its root element) read as a meet, with the meet
    details only the file has; None if it cannot be read."""
    try:
        data = read_lenex(document if document is not None else parse_document(mm_db))
    except Exception as e:
        print(f"[mm_database] could not read the database's meet: {e!r}", flush=True)
        return None
    info = dict(data.meet_info)
    for key in _FILE_DETAILS:
        if not info.get(key) and file_data.meet_info.get(key):
            info[key] = file_data.meet_info[key]
    return data._replace(meet_info=info)


def set_mm_db(uid, document):
    """What Meet Manager's database now holds for the meet *uid*: *document*, the
    root element `mm_export.document` writes. Rebuilds the loaded meet when it is
    that meet. Returns whether the meet shown changed."""
    global mm_db, mm_db_uid, mm_db_read_at, meet
    data = ET.tostring(document, encoding="utf-8", xml_declaration=True)
    if uid == mm_db_uid and data == mm_db:
        return confirm_mm_db(uid)
    mm_db, mm_db_uid, mm_db_read_at = data, uid, time.time()
    if _test_session is None and not _test_meet_active:
        path = _mm_db_path(uid)
        try:
            os.makedirs(paths.MM_DATABASE_DIR, exist_ok=True)
            with open(path + ".tmp", "wb") as f:
                f.write(data)
            os.replace(path + ".tmp", path)
        except OSError as e:
            print(f"[mm_database] could not save: {e!r}", flush=True)
    if _file_data is not None and uid == uid_from_meet_info(_file_data.meet_info):
        meet = _shown(_file_data, document)
    return True


def confirm_mm_db(uid, publish=True):
    """Meet Manager's database still holds `mm_db`, as of now. Returns whether
    the meet shown changes for it: the file's was shown, being newer, and the
    database's takes its place again. With *publish* False, whether it would."""
    global mm_db_read_at, meet
    if uid != mm_db_uid or not mm_db:
        return False
    mm_db_read_at = time.time()
    if meet.uid or _file_data is None or not _uses_database(uid):
        return False
    if publish:
        meet = _shown(_file_data)
    return not publish or bool(meet.uid)


def discard_mm_db():
    """Forget the loaded meet's database meet, on disk too (the meet is cleared)."""
    global mm_db, mm_db_uid, mm_db_read_at
    uid = meet_uid()
    if uid:
        for path in (_mm_db_path(uid), os.path.splitext(_mm_db_path(uid))[0] + ".json"):
            with contextlib.suppress(OSError):
                os.remove(path)
    if uid == mm_db_uid:
        mm_db, mm_db_uid, mm_db_read_at = b"", "", 0.0


# Cloud-appearance overrides that travel per meet (not Pi-global). Keyed by
# meet_uid() in settings['meet_profiles']; the active values are mirrored into
# settings so the relay metadata and the Meet tab read them directly.
CLOUD_PROFILE_FIELDS = (
    "cloud_meet_title",
    "meet_location",
    "app_window_title",
    "cloud_label_style",
    "active_picker_image",
    "active_home_icon",
)
_PROFILE_DEFAULTS = {"cloud_label_style": "short"}


def _profile_field(f):
    return settings.get(f, _PROFILE_DEFAULTS.get(f, ""))


def uid_from_meet_info(meet_info, fallback_file=""):
    """meet_uid() for an arbitrary parsed meet, without touching global state.

    Lets callers (e.g. the "update file" guard) compute a candidate file's uid
    and compare it to the loaded meet before committing the swap.
    """
    name = meet_info.get("name", "")
    dates = sorted(
        d for d in (s.get("date", "") for s in meet_info.get("sessions", [])) if d
    )
    basis = (name + "|" + "|".join(dates)).strip("|")
    if not basis:
        basis = fallback_file
    if not basis:
        return ""
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def meet_uid():
    """Stable identifier for the currently loaded meet.

    LENEX: a hash of the meet name plus its session dates — stable across
    re-exports and distinct for each day of a meet split into separate files.
    Otherwise (Hytek CSV, no sessions) falls back to the loaded file name.
    Returns '' when nothing is loaded.
    """
    return meet.uid or uid_from_meet_info(meet.meet_info, _active_meet_file)


def apply_meet_profile(uid):
    """Load a meet's saved cloud-appearance overrides into the active settings.

    A meet with no profile yet is seeded from the current values, so a freshly
    loaded meet starts from what's already on screen (usually only the title
    needs changing). Returns the active_home_icon so the caller can re-render it.
    """
    profiles = settings.setdefault("meet_profiles", {})
    if uid and uid in profiles:
        for f in CLOUD_PROFILE_FIELDS:
            settings[f] = profiles[uid].get(f, _PROFILE_DEFAULTS.get(f, ""))
    elif uid:
        profiles[uid] = {f: _profile_field(f) for f in CLOUD_PROFILE_FIELDS}
    return settings.get("active_home_icon", "")


def save_meet_profile(uid):
    """Persist the active cloud-appearance overrides into the meet's profile."""
    if not uid:
        return
    profiles = settings.setdefault("meet_profiles", {})
    profiles[uid] = {f: _profile_field(f) for f in CLOUD_PROFILE_FIELDS}


# Meets whose event names show as the file has them, unparsed (i18n.parse_event_name
# `as_is`), by meet_uid(). Not in the meet profile: a new meet is seeded from the
# last one's profile, and a swim meet after an artistic one must not inherit this.
def event_names_as_is(uid=None):
    uid = _active_meet_uid if uid is None else uid
    return bool(uid) and uid in settings.get("event_names_as_is", [])


# ── Console log capture ──────────────────────────────────────────────────────
# Keep the most recent console output (the same lines that go to the journal) in
# a RAM ring buffer so the operator can download it or save it to flash on demand
# — without writing to flash continuously, which matters on SD-card Pis.

_log_ring = collections.deque(maxlen=10000)


class _LogTee:
    """Wrap a stream so complete lines are also captured into _log_ring."""

    def __init__(self, stream):
        self._stream = stream
        self._buf = ""

    def write(self, s):
        self._stream.write(s)
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            _log_ring.append(line)
        return len(s)

    def flush(self):
        self._stream.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install_log_capture():
    """Tee stdout/stderr into the ring buffer. Idempotent; call once at startup."""
    if not isinstance(sys.stdout, _LogTee):
        sys.stdout = _LogTee(sys.stdout)
    if not isinstance(sys.stderr, _LogTee):
        sys.stderr = _LogTee(sys.stderr)


# ── Runtime state ──────────────────────────────────────────────────────────────

update = {}

# Everything ever published on `/scoreboard` as `update_scoreboard`, merged. The
# frames are partial (docs/api.md §5.1), so a client that connects mid-heat has no
# way to learn what it missed — the console only resends a lane when that lane
# changes. The cloud has always solved this with `meet['last_scoreboard']` and its
# join replay; this is the same cache on the Pi, so a kiosk that reconnects between
# two touches gets the board back instead of sitting blank until the next frame.
#
# Written from the worker thread and read from the event loop. No lock: every writer
# goes through `record_board`, and a reader takes `dict(board)` — CPython's GIL makes
# both atomic against each other, and a frame that lands mid-copy is one the client
# is about to be sent anyway.
board = {}


def record_board(data):
    """Merge a published `update_scoreboard` frame into the replay cache.

    `running_time` is deliberately dropped. The replay carries no indication of how
    old it is, and a stale clock is worse than no clock: a client joining mid-heat
    would paint a frozen figure and believe it. It waits for the next re-base
    instead, which is at most one tick away. The cloud drops it for the same reason
    (cloud_server._forward).
    """
    if not data:
        return
    board.update(data)
    board.pop("running_time", None)


# The last results payload, published by the worker and read by the results-WS
# connect handler and the relay. Always reassigned as a whole dict (never mutated
# in place) so the rebind is an atomic swap — a reader gets the old or new dict
# whole, never half-built. Keep it that way: build a new dict, don't mutate this.
_last_results_snapshot = {}
_results_prev_race_finished: bool = False

# The worker's stop signal. Each worker captures my_gen = _worker_gen at start and
# runs while _worker_gen == my_gen; _restart_worker bumps it to stop the current
# worker. It must be a monotonic token, NOT a resettable bool: a superseded worker
# blocked in a long playback sleep could miss a bool that the new worker flips back,
# then keep feeding the decoder — two owners at once. A gen it captured can never be
# un-seen. Bumped with `+= 1` from more than one thread (concurrent _restart_worker
# calls), a non-atomic read-modify-write whose lost updates are harmless: only a
# *change* matters (it stops workers holding an older gen), never the exact value,
# and it only moves forward. Don't "fix" that with a lock.
_worker_gen: int = 0
_test_session: str | None = None
_record_handle: TextIO | None = None
# True while recording a `.raw` (bytes as read) rather than a `.serial` (packets as
# decoded); the count is how many bytes it holds, which places its line breaks.
_record_raw: bool = False
_record_raw_count: int = 0
_debug_serial: bool = False
_serial_status = {"state": "idle", "msg": ""}
# Where the last UDP datagram from the console came from: {"address", "at"} (epoch
# seconds), empty until one arrives. Settings → Network shows it, so an operator on a
# closed console network can pick an Ethernet address on the console's subnet.
_udp_source = {}
# Invalidation token for the finish/reset debounce. Bumped by the worker on every
# finish/un-finish transition and by the meet-load handler to cancel pending tasks
# across a meet change — so `+= 1` runs from two threads and a bump can be lost.
# Benign for the same reason as _worker_gen: a debounced task only fires if the gen
# it captured still matches, so any advance invalidates stale tasks; exactness is
# irrelevant. No lock needed.
_finish_timer_gen: int = 0
# A finished heat whose console validates results (`validates_results`), waiting
# for it to say they are official. Worker thread only.
_awaiting_validation: bool = False
_scoreboard_clients = {}
# The sockets each registered TV is connected on, by device ID — a set, because a
# cloned SD card puts two Pis on one ID, and Identify should light both. Touched
# only on the event loop, like `_scoreboard_clients`.
_display_sockets: dict[str, set] = {}
# When each TV's Identify ends, on the monotonic clock — for the Cancel button.
_identify_until: dict[str, float] = {}
# Cap on update-log lines kept per display — see app.ws_scoreboard.
UPDATE_LOG_MAX = 40
# A recording's start lists are loaded into `meet` while this is set. The real
# meet's files, `_active_meet_file` and its cloud profile are untouched throughout,
# so ending the test only has to reload from disk — see worker._cleanup_test_meet.
_test_meet_active: bool = False
_test_meet_name = ""  # basename of the start lists the test is using
# Keep this test session off the cloud: LAN browsers and the Qt display see it,
# the relay does not. Forced on whenever a real meet is loaded, so a replay can
# never publish under a live meet's identity — see routes/debug._test_play.
_test_local_only: bool = False
# Whether the relay was running when we stopped it for a local-only test. An
# operator who had the cloud switched off must not find it switched on afterwards.
_test_relay_was_running = False
# The results snapshot from before the test, restored when it ends. The relay
# re-sends this on every reconnect, so without it a replay's results would reach
# the cloud on the next connect — long after the test was over.
_test_saved_results: dict | None = None
# The event and heat the console was on before a test session started, put back when
# it ends. Not cleared: a Quantum announces its heat once, when it is readied, so a
# board told to forget would have nothing to show until the next one — see
# worker.restore_current_heat.
_test_saved_heat: tuple[int, int] | None = None
# The console's own decoder, set aside whole while a replay runs under a stand-in.
# Set when the recording was made on another console (a bundled Omnisport capture
# on a CTS pool), or when the configured console cannot read a wire at all
# (`requires_serial` is False — the manual console, or a portless plugin): either
# way the console's own decoder would read the recording as nothing, and the board
# showed the test badge over eight empty lanes. `worker.restore_current_heat` puts
# the real one back.
#
# The object carries its own `last_event_sent`, so setting it aside *is* the save —
# which matters under the manual console, where that field is not a console's last
# word but the heat the operator put on the boards by hand.
_test_saved_decoder: ConsoleDecoder | None = None
# What a recording is replayed under when nothing says which console made it. A
# bundled session in `console_recordings/` names its console in a `<name>.console`
# file beside it; one without is a CTS capture, and this is the same fallback
# `console_decoders.make_decoder` already applies to an unknown key.
REPLAY_CONSOLE_TYPE = DEFAULT_CONSOLE
# The console key the stand-in decoder was built from while one is installed, ''
# otherwise. Read by the Test tab to say which console is driving the board.
_test_replay_console: str = ""
_overlay_active: bool = False
_cols_hidden: bool = False
# Is the timing console actually feeding this display? Published to clients as the
# `meet_live` event (docs/api.md §2), the local twin of the cloud's relay-connected
# flag. Keyed off packet arrival rather than the serial port's state: a cable can sit
# open against a powered-off console for hours, and `_serial_status` would still say
# 'open'. Test-session playback counts as live — it goes through _handle_packet too.
# The window matches the Qt display's own `_STALE` (scoreboard/client.py) so the two
# give up on the link at the same moment rather than contradicting each other.
MEET_LIVE_STALE = 8  # seconds of silence before the link reads as dead
_last_packet_at: float = 0.0  # time.monotonic() of the last decoded packet
_meet_live: bool = False  # last value broadcast — only transitions are emitted
_pty_fd: int | None = None
_pty_pid: int | None = None
_pty_cmd: str | None = None  # the _TERMINAL_ALLOWED_CMDS key it runs
main_thread = None

# The decoder is owned by a single thread — the serial/playback worker. Other
# threads that need a decoder operation (WS adjust_splits/next_heat, the reset
# debounce) post a callable here instead of calling the decoder directly; the
# worker drains this queue between packets. So the decoder is never touched
# concurrently and needs no lock. See worker._drain_cmds and its command handlers.
_worker_cmds = queue.Queue()

# Lanes currently emitting lane_running=True — worker-thread state. Consoles only
# send the running flag on transitions (start/split/finish), streaming just the
# clock in between, so the debounced board-wipe must consult this rather than the
# momentary packet to avoid clearing a heat that is mid-race.
_running_lanes = set()

in_speed: float = 1.0

_update_in_progress: bool = False
_active_meet_file: str = ""  # basename of the currently loaded meet file
_active_meet_uid: str = ""  # meet_uid() of the currently loaded meet
# time.time() of the last same-meet file update (`/meet_update_file`), shown on
# `/mm`; 0 when the file has not been updated since boot.
_meet_file_updated_at: float = 0.0
# The last file the Meet Manager drop box read (routes/dropbox.py): `at`, `file`,
# `ok`, and `error` or `summary`; empty until one arrives.
_dropbox_last: dict = {}
_os_update_in_progress: bool = False
_update_log_lines = []
_update_log_done: bool | None = None
# True when an update stopped because the checkout has local edits. Drives the
# "Repair checkout" button on the Update panel — see routes/system._run_update.
_update_repair_needed: bool = False
_os_update_log_lines = []
_os_update_log_done: bool | None = None

_rtc_in_progress: bool = False
_rtc_log_lines = []
_rtc_log_done: bool | None = None


# ── This server's identity, and the language it reads in ─────────────────────────────

_git_describe_cache = None


def git_describe():
    """This checkout's ref, for comparing against a registered display.

    Mirrors ``scoreboard/version.py`` on the display side. They are deliberately
    separate: ``docs/api.md`` states there is no shared client library, and the
    display must not import from ``server/``.

    Cached, because the caller is an async route that HTMX polls: two `git`
    subprocesses per poll would run on the event loop and stall every WebSocket
    on the box. The value only changes on update, which restarts the service.
    """
    global _git_describe_cache
    if _git_describe_cache is not None:
        return _git_describe_cache

    def run(*args):
        try:
            r = subprocess.run(
                ("git", *args),
                cwd=app_dir,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""

    # `--match 'v*'`: only release tags name the version. A marker tag (one
    # recording that a commit ran a meet, say) would otherwise be the nearest
    # tag and take over the version string until the next release.
    _git_describe_cache = {
        "version": run("describe", "--tags", "--match", "v*", "--always", "--dirty"),
        "commit": run("rev-parse", "--short", "HEAD"),
    }
    return _git_describe_cache


# The language this server reads in unless a caller names another one. Every
# wrapper below is the same shape: fill in the meet's language, then hand off to
# `i18n`, which knows nothing about settings.


def _locale():
    return settings.get("locale", "en")


# The `show_*_header` flags that turned the board's column titles off one by one.
# The TV boards have no column titles now and the phones' title row is always on,
# so there is no setting behind these: `/config` and the relay still send each as
# `true`, which is what any client that reads them has always shown (api.md §5.4).
COLUMN_TITLE_FLAGS = tuple(
    f"show_{column}_header"
    for column in ("lane", "name", "club", "time", "delta", "position")
)


def load_locale(style=None):
    """Labels in the meet's language: short unless *style* asks for long.

    Short is the TV board's only style. Its EVENT / HEAT words sit inline beside
    their number (`EV 12`), which `ÉPREUVE 12` does not fit; the phones ask for
    long themselves (docs/app.md `T-09`).
    """
    return i18n.labels_for(_locale(), style or "short")


def i18n_bundle(code=None):
    """`GET /i18n/{lang}` (api.md §5.9), defaulting to the meet's language."""
    return i18n.i18n_bundle(code or _locale())


def load_event_translations(short=False):
    """The `[event_name]` vocabulary, or its short twin, in the meet's language."""
    return i18n.event_translations(_locale(), short)


def load_preview_strings():
    return i18n.panel_section(_locale(), "preview")


def manual_strings(code=None):
    """Words on /manual — an operator page, so `panel/`, not the served bundle.

    Follows the scoreboard `locale` rather than the per-device `ui_lang` cookie: the
    operator is standing at the pool reading the same event names the boards show,
    and `labels` and `event_vocab` on that page already come from the meet's language.
    """
    return i18n.panel_section(code or _locale(), "manual")


def mm_strings(code=None):
    """Words on /mm — an operator page like /manual, in the meet's language."""
    return i18n.panel_section(code or _locale(), "mm")


def help_strings(code):
    """Words on /help — in the language its URL names, not the meet's."""
    return i18n.panel_section(code, "help")


def _mobile_strings():
    return i18n.locale_section(_locale(), "mobile")


def display_strings(code=None):
    """Status strings for the native TV display, English-merged.

    An untranslated key falls back to English rather than rendering blank on the
    TV. Driven by the ``locale`` setting (Settings → Display → Scoreboard
    language), so the display follows the same language as the board it replaces.
    """
    return i18n.display_strings(code or _locale())


def settings_strings(code=None):
    """UI strings for the operator Settings panel, English-merged so any
    untranslated key falls back to English — templates can safely use
    ``{{ t.key }}`` without risking a blank label.

    ``[chrome]`` underneath: the sidebar and theme switcher are the same markup here
    and in the cloud's ``/admin``, so their words live in one section both pages read.
    ``[settings]`` wins on a clash, so a page-specific override stays possible.
    """
    return i18n.panel_strings(code or _locale(), "chrome", "settings")


def ui_locale(request):
    """Resolve the Settings-panel UI language.

    The ``ui_lang`` cookie — the user's explicit per-device override, set by the
    sidebar Panel-language selector — wins. Otherwise the panel follows the
    scoreboard ``locale`` setting, so everyone opening Settings on this server sees
    it in the meet's language by default, and a new install lands on ``en`` because
    that is what ``settings['locale']`` defaults to.

    Deliberately *not* Accept-Language: the panel is one operator's console for one
    meet, and a browser happening to prefer another language is a worse default than
    the language the meet is actually run in. Someone who wants otherwise sets the
    override, which is what it is for.
    """
    installed = {c for c, _ in list_locales()}
    cookie = request.cookies.get("ui_lang")
    if cookie in installed:
        return cookie
    code = settings.get("locale", "en")
    return code if code in installed else "en"


def provisioning_stale():
    """True when the repo needs a reinstall that the in-app update can't apply.

    Compares PROVISION_VERSION_FILE (shipped in the repo) against what install.sh
    last recorded in PROVISIONED_MARKER. A missing marker reads as 0, so the first
    upgrade to a provisioning-aware build correctly flags itself. Gated on
    ``INVOCATION_ID`` so it only fires for a real systemd-managed service, never a
    plain dev run.
    """
    if not os.environ.get("INVOCATION_ID"):
        return False

    def _read(path):
        try:
            with open(path, encoding="utf-8") as f:
                return int(f.read().strip() or "0")
        except (OSError, ValueError):
            return 0

    want = _read(PROVISION_VERSION_FILE)
    return want > 0 and want > _read(PROVISIONED_MARKER)


def _shipped_credentials():
    """The username/password `settings.default.json` ships with.

    Read from that file rather than restated here, so this stays true if the
    shipped defaults ever change. Read once — it is a file in the repo, and
    `using_default_credentials()` is consulted on every settings render.
    """
    global _SHIPPED_CREDS
    if _SHIPPED_CREDS is None:
        try:
            with open(_settings_default, encoding="utf-8") as f:
                d = json.load(f)
            _SHIPPED_CREDS = (d.get("username", ""), d.get("password", ""))
        except (OSError, ValueError):
            _SHIPPED_CREDS = ("", "")
    return _SHIPPED_CREDS


_SHIPPED_CREDS = None


def using_default_credentials():
    """True while the admin login is still the one every install ships with.

    These are in the README and in docs/admin.md, so until they are changed the
    password protects nothing — the settings panel says so rather than leaving it
    to a line in the documentation that an operator reads once.

    Empty shipped values read as False: that means the defaults file could not be
    read, and a banner shown on a guess would be worse than none.
    """
    user, password = _shipped_credentials()
    if not user and not password:
        return False
    if settings.get("username") != user:
        return False
    # Memoised on the stored hash: this runs on every render, and a PBKDF2 check
    # costs a Pi a noticeable fraction of a second.
    global _default_check
    stored = (settings.get("password_hash"), settings.get("password"))
    if _default_check is None or _default_check[0] != stored:
        _default_check = (stored, check_password(password))
    return _default_check[1]


_default_check = None


# ── The admin password ─────────────────────────────────────────────────────────
# Stored as a PBKDF2 hash in `password_hash`, never in clear: settings.json goes
# into every backup, and a backup gets handed around. `password` stays in the file
# holding a random value, never the real one and never absent — a release from
# before hashing reads only `password`, and without it falls back to the shipped
# default, which the README prints. Downgraded, a Pi is locked rather than open;
# docs/troubleshooting.md says how to set a password by hand.

_PBKDF2_ITERATIONS = 100_000


def hash_password(password, salt=None, iterations=_PBKDF2_ITERATIONS):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${base64.b64encode(dk).decode()}"


def _check_hash(password, stored):
    try:
        algo, iterations, salt, _ = str(stored).split("$")
        attempt = hash_password(str(password), salt, int(iterations))
    except ValueError:
        return False
    return algo == "pbkdf2_sha256" and secrets.compare_digest(
        attempt.encode(), str(stored).encode()
    )


def check_password(password):
    """Whether *password* is the admin password. A file not migrated yet (or one
    an operator edited by hand) still holds it in `password`, in clear."""
    stored = settings.get("password_hash")
    if not stored:
        return secrets.compare_digest(
            str(password).encode(), str(settings.get("password", "")).encode()
        )
    return _check_hash(password, stored)


def set_password(password):
    settings["password_hash"] = hash_password(password)
    settings["password"] = secrets.token_urlsafe(24)  # see the comment above


def migrate_password():
    """Hash a password still held in clear. True when settings changed."""
    if settings.get("password_hash"):
        return False
    set_password(str(settings.get("password", "")))
    return True


# ── Other users ────────────────────────────────────────────────────────────────
# The login above is the owner: always an admin, never deleted, and the only one
# a release from before users existed knows about. Everyone else is in `users`,
# each allowed only some pages. `admin` is the Settings panel and everything
# behind it, and implies the others.

ROLES = ("admin", "console", "manual", "operator", "mm")

# Hashed once, for an unknown name: a miss costs one PBKDF2 like a hit does, so
# the time a failed sign-in takes does not say whether the name exists.
_DUMMY_HASH = None


def users():
    """The non-owner accounts, as stored. Never None, never a non-list."""
    u = settings.get("users")
    return u if isinstance(u, list) else []


def _same_name(a, b):
    return secrets.compare_digest(str(a).encode(), str(b).encode())


def is_owner(name):
    return _same_name(name, settings.get("username", ""))


def find_user(name):
    """The stored record for a non-owner user, or None."""
    return next((u for u in users() if _same_name(u.get("name", ""), name)), None)


def user_exists(name):
    return is_owner(name) or find_user(name) is not None


def clean_roles(roles):
    return [r for r in ROLES if r in set(roles or ())]


def user_roles(name):
    """What *name* may open, with `admin` expanded to every page. Empty if unknown."""
    if is_owner(name):
        return set(ROLES)
    u = find_user(name)
    roles = set(clean_roles(u.get("roles"))) if u else set()
    return set(ROLES) if "admin" in roles else roles


def check_user(name, password):
    """Whether *name* / *password* is a login on this Pi."""
    global _DUMMY_HASH
    if is_owner(name):
        return check_password(password)
    u = find_user(name)
    if u is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_hex(8))
        _check_hash(password, _DUMMY_HASH)
        return False
    return _check_hash(password, u.get("password_hash", ""))


def user_credential(name):
    """What a session's stamp is made of for *name*: changes with its password and
    its pages, so changing either ends that user's sessions and no one else's."""
    if is_owner(name):
        return "\0".join(
            (
                "owner",
                str(settings.get("username", "")),
                str(settings.get("password_hash", "")),
                str(settings.get("password", "")),
            )
        )
    u = find_user(name)
    if u is None:
        return None
    return "\0".join(
        (
            "user",
            str(u.get("name", "")),
            str(u.get("password_hash", "")),
            ",".join(clean_roles(u.get("roles"))),
        )
    )


def add_user(name, password, roles):
    settings["users"] = [
        *users(),
        {
            "name": name,
            "password_hash": hash_password(password),
            "roles": clean_roles(roles),
        },
    ]


def update_user(name, password=None, roles=None):
    u = find_user(name)
    if u is None:
        return False
    if password:
        u["password_hash"] = hash_password(password)
    if roles is not None:
        u["roles"] = clean_roles(roles)
    return True


def delete_user(name):
    settings["users"] = [u for u in users() if not _same_name(u.get("name", ""), name)]


# ── Settings loader ────────────────────────────────────────────────────────────


def merge_theme_defaults():
    """Put the built-in theme back underneath whatever was stored.

    ``settings.update()`` is shallow, so a saved ``settings.json`` replaces these
    dicts outright — and a colour added to the theme *after* that file was written
    would then be missing rather than defaulted. The Settings picker renders a
    missing colour as an empty value, which the browser shows as black and saves as
    black. `connection_lost` was the first key to arrive after installs existed in
    wild; this makes every future one safe too.
    """
    settings["theme_colors"] = {
        **DEFAULT_THEME_COLORS,
        **(settings.get("theme_colors") or {}),
    }
    settings["theme_fonts"] = {
        **DEFAULT_THEME_FONTS,
        **(settings.get("theme_fonts") or {}),
    }


def load_settings():
    try:
        with open(settings_file, encoding="utf-8") as f:
            settings.update(json.load(f))
    except FileNotFoundError:
        pass  # first boot
    except Exception as e:
        # Broad so a damaged file cannot stop the server starting, but said out
        # loud: the operator's settings have just been replaced by the defaults.
        print(
            f"[settings] {settings_file} unreadable, using defaults: {e!r}", flush=True
        )
    merge_theme_defaults()
    if migrate_password():
        save_settings()
    csv_files = meet_files(MEET_FOLDER, (".csv",))
    if csv_files:
        with contextlib.suppress(Exception):
            load_event_info(max(csv_files, key=os.path.getmtime))
    structured = meet_files(MEET_FOLDER, tuple(STRUCTURED))
    if structured:
        with contextlib.suppress(Exception):
            newest = max(structured, key=os.path.getmtime)
            set_lenex(load_structured(newest), newest)
    _apply_console_type()


def _apply_console_type():
    """Rebuild `_decoder` if the saved console is not the one that got built at import.

    `_decoder` is created at module scope, which runs *before* `load_settings()` has
    read settings.json — so it is always built from the in-module default, and every
    boot came up as a CTS whatever the operator had chosen. It went unnoticed because
    the Settings form rebuilds the decoder itself on save, so the right decoder
    appeared the moment anyone touched the page and survived until the next restart.

    A manual console is where that stops being survivable: the saved choice decides
    whether a serial port is opened at all, so a Pi rebooting into a CTS would
    sit retrying a port that is not there while /manual's buttons did nothing —
    `_run_live_serial` only drains the command queue once a port is actually open.
    """
    global _decoder, _decoder_console_type
    want = settings.get("console_type", DEFAULT_CONSOLE)
    if want != _decoder_console_type:
        _decoder = make_decoder(want, settings)
        _decoder_console_type = want
    else:
        _decoder.configure(decoder_config(want, settings))


_save_lock = threading.Lock()
_save_seq = itertools.count(1)
_saved_seq = 0


def _settings_snapshot():
    """`(sequence, settings as JSON)`, numbered in the order they were taken."""
    return next(_save_seq), json.dumps(dict(settings), sort_keys=True, indent=4)


def save_settings():
    """Persist the settings dict to disk atomically. Blocking: from the event loop,
    `await save_settings_async()`.

    Serialize a top-level snapshot to a string first (so a concurrent write
    from another handler thread can't corrupt the output mid-dump), then write
    a temp file and os.replace it into place — a crash or power loss mid-write
    (a real risk on the Pi) can't leave a truncated settings.json.
    """
    _write_settings(*_settings_snapshot())


async def save_settings_async():
    """`save_settings` for a coroutine: the snapshot is taken on the loop, where the
    settings are changed, and only the SD card write goes to a thread."""
    await asyncio.to_thread(_write_settings, *_settings_snapshot())


def _write_settings(seq, data):
    """Write one snapshot. One writer at a time (they share the temp file), and an
    older snapshot never lands over a newer one that a faster thread wrote."""
    global _saved_seq
    with _save_lock:
        if seq < _saved_seq:
            return
        _write_settings_file(data)
        _saved_seq = seq


def _write_settings_file(data):
    tmp = settings_file + ".tmp"
    # 0600: this file holds the admin password and the cloud relay key in clear
    # text, and the default umask would leave both readable by every account on
    # the Pi. Set on the temp file, before the rename, so the finished file is
    # never briefly world-readable.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wt") as f:
        f.write(data)
    os.replace(tmp, settings_file)


# ── Decoder (initialized after settings dict is defined) ──────────────────────

_decoder_console_type = settings.get("console_type", DEFAULT_CONSOLE)
_decoder = make_decoder(_decoder_console_type, settings)


def first_lane() -> int:
    """The pool's first lane number: 0 or 1 (Settings → Meet → Pool)."""
    try:
        return 0 if int(settings.get("first_lane", 1)) == 0 else 1
    except (TypeError, ValueError):
        return 1


def lane_of(row: int) -> int:
    """The pool lane shown on board row *row* (1-based)."""
    return row + first_lane() - 1


def row_of(lane: int) -> int:
    """The board row of pool lane *lane*."""
    return lane - first_lane() + 1


def console_state():
    """Which console is driving this meet, for the clients that must gate on it.

    Rides on `/config` and on the relay's `settings` block (docs/api.md §5.4, §6),
    so a native attendee learns it the same way from either server.

    `timed` is the load-bearing half: false means no time and no place will ever
    arrive for this meet, so a Results screen there is a promise the meet cannot
    keep — a phone disables it rather than sitting on "waiting for results" from
    the first heat to the last. It is read off the decoder, never off
    `console_type == 'manual'`, for the reason `worker` gives at its own check: a
    local plugin console driven by hand answers `requires_serial` False too, and
    would otherwise be published as timed.

    `key` is the console the operator chose. No client behaviour hangs on it —
    it is there so a support screen or a log can say which console a meet ran on
    without the operator reading it off the Pi. The human label stays behind:
    `CONSOLE_OPTIONS` carries it in English only, and no spectator reads it.
    """
    return {
        "key": settings.get("console_type", DEFAULT_CONSOLE),
        "timed": bool(getattr(_decoder, "requires_serial", True)),
    }
