"""The Meet Manager drop box (docs/architecture/meet-manager-dropbox.md).

A Samba share, `\\\\<pi>.local\\dropbox`, that the PC running Splash Meet Manager
writes the meet file into as heats are validated: by hand with an export, or by
Meet Manager's own Live Results pointed at it. A watcher here reads each new file
the way an upload on `/mm` is read (`update_meet_from`: same meet only, the live
heat untouched), so official results reach the Schedule with nobody at a browser.
With no meet chosen in Settings, the file is added and loaded as the meet instead,
as Settings → Add Meet File would.

Samba says nothing when a file is complete, so a file is taken once its size and
modification time have held still across two looks, `POLL_SECONDS` apart. A zip
that still does not open then is kept and looked at again when it changes: a copy
that stalled for a few seconds is not thrown away half-written. It goes once a
newer meet file is read, or once it has held still for `STALLED_SECONDS`: by then
the copy is not coming back.

Nothing stays in the folder. Each meet file is deleted once read, whatever came of
it, and so is everything else Meet Manager writes there (its PDFs, the live index):
a meet day of those would otherwise fill the SD card.

The share is off until an admin turns it on in Settings → Meet, with the password
Meet Manager's PC will use. The account lives only in Samba
(`install/scripts/dropbox.sh`): it exists while the share is on, and no other
login on the Pi accepts it.
"""

import contextlib
import os
import re
import socket
import stat
import subprocess
import threading
import time
import traceback
import zipfile

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

import paths
import state
from meet_parsers.lenex_parser import MAX_XML_BYTES
from meet_parsers.meet_file import ZIP, extension, is_upload
from routes.settings import receive_meet_file
from web import require_login

router = APIRouter()

POLL_SECONDS = 5
# The Samba account Meet Manager's PC signs in with (install.sh creates the system
# user; `dropbox.sh enable` gives it a Samba password).
SHARE_USER = "meetmanager"
SHARE_NAME = "dropbox"
# Bigger than any meet file the parser would read anyway (`MAX_XML_BYTES`).
MAX_FILE_BYTES = MAX_XML_BYTES
# What `dropbox.sh enable` accepts too: printable, no spaces at the ends.
PASSWORD = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]{6,62})[\x21-\x7e]")

# path → (size, mtime_ns) at the previous look.
_seen: dict[str, tuple[int, int]] = {}
# A meet file that did not open and has not changed since. Longer than any copy
# that pauses and then finishes; short enough that a broken one does not sit there
# all meet day.
STALLED_SECONDS = 10 * 60

# path → ((size, mtime_ns), when it was found not to open, on `_clock`) of a meet
# file that did not open: left alone until it changes, a newer one is read, or it
# has held still for `STALLED_SECONDS`.
_unreadable: dict[str, tuple[tuple[int, int], float]] = {}
_clock = time.monotonic


def _scan(folder):
    """Every file under *folder*: {path: (size, mtime_ns)}. A link or anything
    else that is not a plain file is removed: nothing here should ever be one."""
    found = {}
    for root, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(root, name)
            try:
                st = os.lstat(path)
                if not stat.S_ISREG(st.st_mode):
                    os.remove(path)
                    continue
            except OSError:
                continue
            found[path] = (st.st_size, st.st_mtime_ns)
    return found


def _remove(path):
    with contextlib.suppress(OSError):
        os.remove(path)


def _forget(path):
    """Delete a meet file that never opened, and stop tracking it."""
    _remove(path)
    _unreadable.pop(path, None)
    _seen.pop(path, None)


def _opens(path):
    """Is *path* a whole zip? A `.lxf` is one; a `.hy3` or `.csv` is not."""
    if extension(path) not in (".lxf", ZIP):
        return True
    try:
        with zipfile.ZipFile(path) as z:
            return z.testzip() is None
    except (OSError, zipfile.BadZipFile):
        return False


def poll_once(folder=None):
    """One look at the drop box. Reads at most one meet file: the newest that has
    settled. Returns what it did, for the log and the tests."""
    folder = folder or paths.DROPBOX_DIR
    now = _scan(folder)
    for path, (sig, since) in list(_unreadable.items()):
        if now.get(path) != sig:
            del _unreadable[path]  # gone, or changed: looked at afresh
        elif _clock() - since >= STALLED_SECONDS:
            _forget(path)  # a copy that stalled this long is not coming back
            del now[path]
    settled = {p: sig for p, sig in now.items() if _seen.get(p) == sig}
    _seen.clear()
    _seen.update(now)

    meets = []
    for path, (size, _mtime) in settled.items():
        if is_upload(path) and size <= MAX_FILE_BYTES:
            if path not in _unreadable:
                meets.append(path)
        else:
            _remove(path)
    if not meets:
        return None
    # A test session swaps in its own meet; the file waits for it to end.
    if state._test_session is not None:
        return None
    # Each file is the whole meet, so only the newest matters.
    meets.sort(key=lambda p: settled[p][1])
    newest = meets.pop()
    for path in meets:
        _remove(path)
    if not _opens(newest):
        _unreadable[newest] = (settled[newest], _clock())
        _record(newest, {"ok": False, "error": "The file is not a whole .lxf yet."})
        return state._dropbox_last
    # A broken copy older than this one will never be wanted now.
    for path, (sig, _since) in list(_unreadable.items()):
        if sig[1] <= settled[newest][1]:
            _forget(path)
    try:
        out = receive_meet_file(newest, os.path.basename(newest))
    except Exception as e:
        traceback.print_exception(e)
        out = {"ok": False, "error": "Could not read the file — see the log."}
    finally:
        _remove(newest)
        _seen.pop(newest, None)
    _record(newest, out)
    return state._dropbox_last


def _record(path, out):
    name = os.path.basename(path)
    state._dropbox_last = {
        "at": time.time(),
        "file": name,
        "ok": bool(out.get("ok")),
        "added": bool(out.get("added")),
        "error": out.get("error", ""),
        "summary": out.get("summary"),
    }
    done = "meet loaded" if out.get("added") else "meet updated"
    print(
        f"[dropbox] {name}: {done if out.get('ok') else out.get('error')}", flush=True
    )


def _watch():
    while True:
        try:
            poll_once()
        except Exception as e:
            print(f"[dropbox] watch failed: {e}", flush=True)
        time.sleep(POLL_SECONDS)


def start():
    """Watch the drop box for as long as the server runs. Cheap while the share is
    off: the folder stays empty."""
    threading.Thread(target=_watch, name="dropbox", daemon=True).start()


def last_received():
    """`state._dropbox_last` as `/mm` and Settings show it: the time as text."""
    last = state._dropbox_last
    if not last:
        return {}
    return {
        **last,
        "at": time.strftime("%H:%M:%S", time.localtime(last["at"])),
    }


# ── The share: on, off, and its password ──────────────────────────────────────


def _script(action, password=None):
    """Run `dropbox.sh <action>` as root. None when it could not run at all (not
    a Pi, or one installed before the drop box: Reinstall adds it)."""
    try:
        return subprocess.run(
            ["sudo", "-n", paths.privileged_script("dropbox.sh"), action],
            input=password + "\n" if password is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def share_status():
    r = _script("status")
    available = r is not None and r.returncode == 0
    return {
        "available": available,
        "on": available and r.stdout.strip() == "on",
        "share": f"\\\\{socket.gethostname()}.local\\{SHARE_NAME}",
        "user": SHARE_USER,
        "last": last_received(),
    }


class DropboxOn(BaseModel):
    password: str


@router.get("/dropbox_status", dependencies=[Depends(require_login)])
async def route_dropbox_status(request: Request):
    return await run_in_threadpool(share_status)


@router.post("/dropbox_on", dependencies=[Depends(require_login)])
async def route_dropbox_on(request: Request, body: DropboxOn):
    """Turn the share on, or give it a new password while it is on."""
    if not PASSWORD.fullmatch(body.password):
        return JSONResponse(
            {"error": "8 to 64 characters, no spaces at either end."},
            status_code=400,
        )
    return await run_in_threadpool(_switch, "enable", body.password)


@router.post("/dropbox_off", dependencies=[Depends(require_login)])
async def route_dropbox_off(request: Request):
    return await run_in_threadpool(_switch, "disable")


def _switch(action, password=None):
    r = _script(action, password)
    if r is None or r.returncode != 0:
        err = (r.stderr or r.stdout).strip() if r is not None else ""
        return JSONResponse({"error": err or "dropbox.sh failed"}, status_code=500)
    return share_status()
