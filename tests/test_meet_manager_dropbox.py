"""The Meet Manager drop box (server/routes/dropbox.py).

The PC running Splash Meet Manager saves the meet file into a Samba share on the
Pi, and a watcher reads it the way an upload on `/mm` is read. Samba gives no
"file complete" signal, so these tests guard what the watcher decides from the
folder alone:

* a file is read only once it has held still across two looks;
* the same checks as an upload apply: another meet is refused, the live heat kept;
* with no meet chosen, the file is added and loaded as the meet;
* a zip that does not open yet is kept and retried when it changes, and goes once
  a newer file is read or it has held still for `STALLED_SECONDS`;
* nothing stays: PDFs and older copies go, and so does every file read;
* a test session makes the file wait rather than lose it.

The share itself (`dropbox.sh`, install.sh's smb.conf) is checked as text: it
only runs on a Pi.
"""

import os
import re
from pathlib import Path

import pytest

import paths
import state
from meet_parsers.lenex_parser import load_lenex
from routes import dropbox, settings as settings_routes
from test_meet_manager_results import SPLASH, _lxf

REPO = Path(__file__).resolve().parent.parent
START_LIST = SPLASH.replace('status="OFFICIAL"', 'status="INOFFICIAL"')


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A loaded meet whose heats are not yet official, and an empty drop box."""
    meet_dir = tmp_path / "meet"
    folder = tmp_path / "dropbox"
    meet_dir.mkdir()
    folder.mkdir()
    (meet_dir / "m.lxf").write_bytes(_lxf(START_LIST).getvalue())
    monkeypatch.setattr(state, "MEET_FOLDER", str(meet_dir))
    monkeypatch.setattr(paths, "DROPBOX_DIR", str(folder))
    monkeypatch.setattr(state, "CONSOLE_TIMES_DIR", str(tmp_path))
    monkeypatch.setattr(state, "_test_session", None)
    monkeypatch.setattr(state, "_test_meet_active", False)
    monkeypatch.setattr(state, "_active_meet_file", "m.lxf")
    monkeypatch.setattr(state, "_dropbox_last", {})
    monkeypatch.setattr(dropbox, "_seen", {})
    monkeypatch.setattr(dropbox, "_unreadable", {})
    monkeypatch.setattr(settings_routes, "send_event_info", lambda: None)
    monkeypatch.setattr(settings_routes, "announce_schedule", lambda: None)
    state.set_lenex(load_lenex(str(meet_dir / "m.lxf")))
    monkeypatch.setattr(state, "_active_meet_uid", state.meet_uid())
    yield folder
    state.clear_meet()


def _results():
    return state.meet.results


def test_a_settled_file_updates_the_meet_and_is_deleted(box):
    (box / "Meet.lxf").write_bytes(_lxf(SPLASH).getvalue())
    assert dropbox.poll_once() is None  # first look: it may still be arriving
    assert 1 not in _results().get(1, {})

    last = dropbox.poll_once()

    assert last["ok"] is True
    assert last["file"] == "Meet.lxf"
    assert {"event": 1, "heat": 1} in last["summary"]["official_heats"]
    assert _results()[1][1][3]["time"] == "00:00:30.12"
    assert os.listdir(box) == []


def test_a_growing_file_waits(box):
    data = _lxf(SPLASH).getvalue()
    path = box / "Meet.lxf"
    path.write_bytes(data[:100])
    dropbox.poll_once()
    path.write_bytes(data)  # still being written: the size moved
    assert dropbox.poll_once() is None
    assert path.exists()
    assert dropbox.poll_once()["ok"] is True


def test_another_meet_is_refused_and_the_loaded_one_kept(box):
    uid = state._active_meet_uid
    (box / "Other.lxf").write_bytes(
        _lxf(SPLASH.replace("Results Meet", "Other Meet")).getvalue()
    )
    dropbox.poll_once()
    last = dropbox.poll_once()

    assert last["ok"] is False
    assert "different meet" in last["error"]
    assert state._active_meet_uid == uid
    assert state.meet.meet_info.get("name") == "Results Meet"
    assert os.listdir(box) == []


def test_a_zip_that_does_not_open_is_kept_until_it_changes(box, monkeypatch):
    path = box / "Meet.lxf"
    path.write_bytes(_lxf(SPLASH).getvalue()[:-40])
    dropbox.poll_once()
    assert dropbox.poll_once()["ok"] is False
    assert path.exists()

    calls = []
    monkeypatch.setattr(dropbox, "receive_meet_file", lambda *a: calls.append(a))
    dropbox.poll_once()
    assert calls == [], "an unchanged broken file is not read again"
    assert path.exists()


def test_a_broken_zip_is_retried_once_it_is_whole(box):
    path = box / "Meet.lxf"
    path.write_bytes(_lxf(SPLASH).getvalue()[:-40])
    dropbox.poll_once()
    dropbox.poll_once()
    path.write_bytes(_lxf(SPLASH).getvalue())
    os.utime(path, ns=(1, 1))  # a new signature, whatever the clock's resolution
    dropbox.poll_once()
    assert dropbox.poll_once()["ok"] is True
    assert not path.exists()


def test_a_broken_zip_goes_once_it_has_held_still_too_long(box, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(dropbox, "_clock", lambda: now[0])
    path = box / "Meet.lxf"
    path.write_bytes(_lxf(SPLASH).getvalue()[:-40])
    dropbox.poll_once()
    dropbox.poll_once()
    now[0] += dropbox.STALLED_SECONDS - 1
    dropbox.poll_once()
    assert path.exists()
    now[0] += 1
    dropbox.poll_once()
    assert not path.exists()
    assert dropbox._unreadable == {}


def test_a_broken_zip_goes_once_a_newer_file_is_read(box):
    broken, new = box / "broken.lxf", box / "new.lxf"
    broken.write_bytes(_lxf(SPLASH).getvalue()[:-40])
    os.utime(broken, ns=(1_000_000_000, 1_000_000_000))
    dropbox.poll_once()
    assert dropbox.poll_once()["ok"] is False
    new.write_bytes(_lxf(SPLASH).getvalue())
    os.utime(new, ns=(2_000_000_000, 2_000_000_000))
    dropbox.poll_once()
    assert dropbox.poll_once()["file"] == "new.lxf"
    assert os.listdir(box) == []


def test_what_is_not_a_meet_file_is_removed(box):
    (box / "results.pdf").write_bytes(b"%PDF-1.4")
    (box / "sub").mkdir()
    (box / "sub" / "index.html").write_text("<html>")
    dropbox.poll_once()
    assert dropbox.poll_once() is None
    assert not (box / "results.pdf").exists()
    assert not (box / "sub" / "index.html").exists()


def test_only_the_newest_meet_file_is_read(box):
    old, new = box / "old.lxf", box / "new.lxf"
    old.write_bytes(_lxf(START_LIST).getvalue())
    new.write_bytes(_lxf(SPLASH).getvalue())
    os.utime(old, ns=(1_000_000_000, 1_000_000_000))
    os.utime(new, ns=(2_000_000_000, 2_000_000_000))
    dropbox.poll_once()
    assert dropbox.poll_once()["file"] == "new.lxf"
    assert os.listdir(box) == []


def test_a_test_session_makes_the_file_wait(box, monkeypatch):
    path = box / "Meet.lxf"
    path.write_bytes(_lxf(SPLASH).getvalue())
    monkeypatch.setattr(state, "_test_session", object())
    dropbox.poll_once()
    assert dropbox.poll_once() is None
    assert path.exists()
    monkeypatch.setattr(state, "_test_session", None)
    assert dropbox.poll_once()["ok"] is True


def test_without_a_meet_the_file_is_added_and_loaded(box, monkeypatch):
    loaded = []
    monkeypatch.setattr(
        settings_routes, "_load_meet_file", lambda path: loaded.append(path)
    )
    monkeypatch.setattr(state, "_active_meet_file", "")
    (box / "Other.lxf").write_bytes(
        _lxf(SPLASH.replace("Results Meet", "Other Meet")).getvalue()
    )
    dropbox.poll_once()
    last = dropbox.poll_once()

    assert last["ok"] is True
    assert last["added"] is True
    added = os.path.join(state.MEET_FOLDER, "Other.lxf")
    assert loaded == [added]
    assert load_lenex(added).meet_info["name"] == "Other Meet"
    assert os.listdir(box) == []


def test_a_meet_file_that_cannot_be_added_is_reported(box, monkeypatch):
    monkeypatch.setattr(state, "_active_meet_file", "")
    monkeypatch.setattr(
        settings_routes, "_load_meet_file", lambda path: "Could not read Meet.lxf"
    )
    (box / "Meet.lxf").write_bytes(_lxf(SPLASH).getvalue())
    dropbox.poll_once()
    last = dropbox.poll_once()

    assert last["ok"] is False
    assert last["error"] == "Could not read Meet.lxf"
    assert os.listdir(box) == []


def test_an_update_does_not_say_added(box):
    (box / "Meet.lxf").write_bytes(_lxf(SPLASH).getvalue())
    dropbox.poll_once()
    assert dropbox.poll_once()["added"] is False


def test_a_link_is_removed_never_followed(box, tmp_path):
    target = tmp_path / "secret.lxf"
    target.write_bytes(_lxf(SPLASH).getvalue())
    (box / "Meet.lxf").symlink_to(target)
    dropbox.poll_once()
    assert dropbox.poll_once() is None
    assert target.exists()
    assert not (box / "Meet.lxf").is_symlink()


# ── The share ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "password, ok",
    [
        ("goodpass", True),
        ("x" * 64, True),
        ("with a space", True),
        ("short", False),
        ("x" * 65, False),
        (" leading", False),
        ("trailing ", False),
        ("tab\tinside", False),
        ("accentué1", False),
    ],
)
def test_the_panel_and_the_script_take_the_same_passwords(password, ok):
    assert bool(dropbox.PASSWORD.fullmatch(password)) is ok
    script = (REPO / "install" / "scripts" / "dropbox.sh").read_text(encoding="utf-8")
    valid = re.search(r"valid='([^']+)'", script)
    assert valid, "dropbox.sh no longer names its check — update this test"
    # The script's ERE, read in the C locale, says the same.
    assert valid.group(1) == "^[!-~][ -~]{6,62}[!-~]$"


def test_status_says_unavailable_where_the_script_cannot_run(monkeypatch):
    monkeypatch.setattr(dropbox, "_script", lambda *a: None)
    status = dropbox.share_status()
    assert status["available"] is False
    assert status["on"] is False
    assert status["share"].endswith(".local\\dropbox")


@pytest.mark.parametrize("path", ["/dropbox_status", "/dropbox_on", "/dropbox_off"])
def test_the_share_routes_are_for_admins(path):
    route = next(r for r in dropbox.router.routes if getattr(r, "path", "") == path)
    roles = [
        getattr(d.dependency, "role", None) for d in getattr(route, "dependencies", [])
    ]
    assert "admin" in roles


def test_the_share_has_one_login_and_no_guest():
    body = (REPO / "install" / "install.sh").read_text(encoding="utf-8")
    conf = body.split("<<SMBEOF", 1)[1].split("\nSMBEOF", 1)[0]
    assert "map to guest = never" in conf
    assert "valid users = meetmanager" in conf
    assert "guest ok = yes" not in conf
    assert "disable netbios = yes" in conf
    assert "--shell /usr/sbin/nologin meetmanager" in body
