import json
import os
import re
import tempfile
import threading
import time
import traceback

import serial.tools.list_ports
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

import bus
import relay
import state
from console_decoders import (
    DEFAULT_CONSOLE,
    console_entry,
    console_info_for,
    console_models,
    decoder_config,
    default_output,
    load_custom_decoders,
    make_decoder,
    option_specs,
    option_values,
)
from meet_data import (
    announce_schedule,
    build_heats,
    meet_changed,
    meet_summary,
    meet_warning_groups,
    results_summary,
    send_event_info,
)
from meet_parsers.lenex_parser import ROUND_NAMES, MeetFileError
from meet_parsers.meet_file import (
    extension,
    is_csv,
    is_upload,
    load_structured,
    meet_files,
    store,
    stored_name,
)
from routes.debug import terminal_commands
from routes.displays import tell_views
from routes.network import wifi_countries
from routes.qr import invite as qr_invite
from splouch_regions import COUNTRIES, clean_location, province_choices, province_code
from web import credentials_stamp, render, require_login, require_role, save_upload
from worker import _restart_worker

router = APIRouter(tags=["Settings"])


def _render_home_icon(name):
    """Render source icon *name* (in ICONS_DIR) to the active home-icon files.

    Removes the active icon when *name* is empty or its source is missing.
    """
    src = os.path.join(state.ICONS_DIR, name) if name else ""
    if name and os.path.isfile(src):
        try:
            from PIL import Image

            img = Image.open(src).convert("RGBA")
            img.resize((192, 192), Image.Resampling.LANCZOS).save(
                state.HOME_ICON_PATH, "PNG", optimize=True
            )
            img.resize((512, 512), Image.Resampling.LANCZOS).save(
                state.HOME_ICON_512_PATH, "PNG", optimize=True
            )
            return
        except Exception:
            pass
    for p in (state.HOME_ICON_PATH, state.HOME_ICON_512_PATH):
        if os.path.exists(p):
            os.remove(p)


def _unreadable(path, error):
    """Why *path* could not be read, for the page. A `MeetFileError` is a reason
    the parser wrote for the operator (not XML, a zip with no .lef in it, too
    large); anything else is a bug or a surprise, whose traceback goes to the
    log rather than into the reply."""
    name = os.path.basename(path)
    if isinstance(error, MeetFileError):
        return f"Could not read {name}: {error.reason}"
    traceback.print_exception(error)
    return f"Could not read {name} — see the log"


def _load_meet_file(path):
    """Clear current meet state and load *path* (Lenex or Hytek). Returns error string or None.

    The traceback of a file that fails to parse goes to the log, not into the reply
    (`_unreadable`).
    """
    state.clear_meet()
    state._last_results_snapshot = {}
    state._results_prev_race_finished = False
    state._awaiting_validation = False
    state._finish_timer_gen += 1
    try:
        if is_csv(path):
            state.load_event_info(path)
        else:
            state.set_lenex(load_structured(path), path)
    except Exception as e:
        state.clear_meet()
        return _unreadable(path, e)
    state._active_meet_file = os.path.basename(path)
    state.settings["last_meet_file"] = state._active_meet_file
    # Switch to this meet's cloud-appearance profile (title, image, icon, …) so
    # the Meet tab and the cloud publish reflect the loaded meet, not the last one.
    state._active_meet_uid = state.meet_uid()
    _render_home_icon(state.apply_meet_profile(state._active_meet_uid))
    state.save_settings()
    send_event_info()
    # Local Schedule tabs are showing the previous meet's heats until told.
    # The relay call below does the same for the cloud's.
    bus.emit("/schedule", "schedule_update")
    relay.update_metadata()  # re-register under the new meet_uid before the schedule
    relay.send_schedule()
    meet_changed()
    return None


def _local_time(when):
    """`2026-10-09 17:00` — a deadline as the panel shows it; '' for none."""
    return when.strftime("%Y-%m-%d %H:%M") if when else ""


def _reload_same_meet(path):
    """Re-read the loaded meet's own file, as re-exported from Meet Manager.

    Not `_load_meet_file`: that one is for a *new* meet, and resets the live
    results, the finish timers and the meet profile. A re-export of the same
    meet only brings a newer start list and official results (docs/app.md
    `S-22`), and lands while a heat may be swimming, so everything live stays.
    Returns an error string or None.
    """
    try:
        if is_csv(path):
            state.load_event_info(path)
        else:
            state.set_lenex(load_structured(path), path)
    except Exception as e:
        return _unreadable(path, e)
    send_event_info()
    announce_schedule()
    return None


def _candidate_meet_uid(path, name):
    """meet_uid() the file at *path* would produce, without disturbing state.

    *name* is the original upload filename, used for the no-name fallback (Hytek
    CSV, or a Lenex with no meet name/dates) so the comparison matches what
    meet_uid() computed when the meet was first loaded.
    """
    base = os.path.basename(name)
    if is_csv(path):
        return state.uid_from_meet_info({}, base)
    data = load_structured(path)
    return state.uid_from_meet_info(data.meet_info, base)


@router.post("/meet_update_file", dependencies=[Depends(require_role("mm"))])
async def route_meet_update_file(request: Request):
    """Replace the loaded meet's file in place, keeping its cloud link.

    Only a file that is the *same* meet (matching meet_uid — same name and
    session dates) is accepted; anything else is rejected so connected attendees
    are never orphaned onto a new picker card. The new file overwrites the
    current meet file in place, then is reloaded and republished.
    """
    file = (await request.form()).get("meet_file")
    # Saving + LENEX parsing + reload is blocking — run it off the event loop.
    return await run_in_threadpool(_meet_update_file, file)


def _meet_update_file(file):
    if not file or not file.filename:
        refusal = _update_refusal()
        return refusal or {"ok": False, "error": "No file selected."}
    fd, raw = tempfile.mkstemp(
        prefix=".update_upload", suffix=extension(file.filename), dir=state.MEET_FOLDER
    )
    os.close(fd)
    save_upload(file, raw)
    return update_meet_from(raw, file.filename)


# One update at a time: an upload on /mm and a file in the Meet Manager drop box
# (routes/dropbox.py) can land together, and each rewrites the meet file.
_update_lock = threading.RLock()


def _update_refusal():
    if state._test_session is not None:
        return {"ok": False, "error": "A test session is running."}
    if not state._active_meet_file:
        return {"ok": False, "error": "No meet is loaded to update."}
    return None


def add_meet_from(raw, filename):
    """Add the file at *raw*, uploaded or dropped under *filename*, to the meet
    files and load it as the meet (Settings → Add Meet File). *raw* is gone
    afterwards. Returns an error string or None."""
    try:
        with _update_lock:
            return _add_meet_from(raw, filename)
    finally:
        if os.path.exists(raw):
            os.remove(raw)


def _add_meet_from(raw, filename):
    # Keep other meet files (e.g. each day of a split meet); only the uploaded
    # name is overwritten. Manage the rest via Delete.
    dest = os.path.join(state.MEET_FOLDER, stored_name(filename))
    error = store(raw, dest, filename)
    if error:
        return f"Could not read {os.path.basename(filename)}: {error}"
    return _load_meet_file(dest)


def receive_meet_file(raw, filename):
    """A meet file from the Meet Manager drop box (routes/dropbox.py): it updates
    the loaded meet, or, with none chosen in Settings, is added and loaded as
    the meet. Returns what `update_meet_from` does, with `"added": True` for a
    new meet."""
    with _update_lock:
        adding = state._test_session is None and not state._active_meet_file
        if not adding:
            return update_meet_from(raw, filename)
        err = add_meet_from(raw, filename)
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "added": True}


def update_meet_from(raw, filename):
    """Update the loaded meet from the file at *raw*, uploaded or dropped under
    *filename*. *raw* is gone afterwards, whatever the outcome.

    Returns `{"ok": True, "summary": …}` (`results_summary`) or
    `{"ok": False, "error": …}`.
    """
    try:
        with _update_lock:
            return _update_meet_from(raw, filename)
    finally:
        if os.path.exists(raw):
            os.remove(raw)


def _update_meet_from(raw, filename):
    refusal = _update_refusal()
    if refusal:
        return refusal
    # A zip is checked as the `.hy3` it holds, so it can update a `.hy3` meet.
    name = stored_name(filename)
    ext = extension(name)
    active_ext = extension(state._active_meet_file)
    if ext != active_ext:
        return {
            "ok": False,
            "error": f"The new file must be a {active_ext} file, like the current meet.",
        }

    tmp = os.path.join(state.MEET_FOLDER, ".update_candidate" + ext)
    error = store(raw, tmp, filename)
    if error:
        return {"ok": False, "error": f"Could not read that file: {error}."}
    try:
        new_uid = _candidate_meet_uid(tmp, name)
    except Exception as e:
        os.remove(tmp)
        return {"ok": False, "error": _unreadable(name, e)}

    if new_uid != state._active_meet_uid:
        os.remove(tmp)
        return {
            "ok": False,
            "error": (
                "This file is a different meet — its name or session dates differ, "
                "so it would create a separate cloud meet. Use “Add Meet File” to "
                "load it as a new meet."
            ),
        }

    # Same meet: overwrite the current file in place and reload it.
    dest = os.path.join(state.MEET_FOLDER, state._active_meet_file)
    os.replace(tmp, dest)
    before, rounds_before = build_heats(), state.meet.live_rounds
    err = _reload_same_meet(dest)
    if err:
        return {"ok": False, "error": err}
    state._meet_file_updated_at = time.time()
    rounds_after = state.meet.live_rounds
    moved = {
        ev
        for ev in rounds_before.keys() | rounds_after.keys()
        if rounds_before.get(ev) != rounds_after.get(ev)
    }
    return {"ok": True, "summary": results_summary(before, build_heats(), moved)}


@router.get("/settings", dependencies=[Depends(require_login)])
@router.post("/settings", dependencies=[Depends(require_login)])
async def route_settings(request: Request):
    form = await request.form() if request.method == "POST" else None
    # POST parses uploads (PIL resize), enumerates serial ports and writes files;
    # the GET view also enumerates ports — all blocking, so run off the loop.
    return await run_in_threadpool(_settings_view, request, form)


# Never set by the generic sweep. The login has its own handler; the rest name a
# file that routes join onto a folder and serve or delete (`/picker_image`,
# `/splash_delete`, `/theme_delete`), so they are only ever set by a handler that
# reduces the value to a bare filename first. The two-way choices are checked
# against their pair by the Display and Phones handlers, which the sweep would
# undo by storing whatever text came in.
_NOT_SWEPT = {
    "lap_direction",
    "lane_direction",
    "board_lane_direction",
    "results_sort",
    "username",
    "users",
    "password",
    "password_hash",
    "splash_url",
    "active_theme",
    "active_home_icon",
    "active_picker_image",
    "last_meet_file",
    "allowed_hosts",
    # Meet Manager's database (routes/mm_database.py): checked and saved by its
    # own handler, and the password is never sent back to a page.
    "mm_db_enabled",
    "mm_db_host",
    "mm_db_port",
    "mm_db_name",
    "mm_db_user",
    "mm_db_password",
}


def _coerce_like(current, raw):
    """Parse *raw* form text into the type *current* already has.

    Returns ``None`` when it cannot, so the caller leaves the setting alone rather
    than replacing a number with a string.
    """
    if isinstance(current, bool):
        return raw not in ("", "0", "false", "off", "False")
    if isinstance(current, int):
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None
    if isinstance(current, float):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    if isinstance(current, str):
        return raw
    return None  # dicts/lists never come from a plain field


def _console_info_in(t, console_type):
    """`console_info_for`, with the words the panel file translates swapped in.

    `CONSOLES` stays English: most entries are product names or wiring that reads
    the same in any language, and a local plugin has no panel file to put its own
    words in. Only a key the panel file carries — `console_<field>_<console key>` —
    is replaced, so everything else falls through. The label is rebuilt from the
    translated model and output.
    """
    info = console_info_for(console_type)
    if info is None:
        return None
    model, output = _console_names(t, console_type)
    return {
        **info,
        **{
            field: t.get(f"console_{field}_{console_type}", info[field])
            for field in ("adapter", "wiring", "protocol")
        },
        "label": f"{model} — {output}" if output else model,
    }


def _console_names(t, console_type):
    """(model, output) for a console key, in the panel language where it has one."""
    e = console_entry(console_type)
    if e is None:
        return console_type, ""
    model = t.get(f"console_label_{console_type}", e.model) if not e.output else e.model
    return model, t.get(f"console_output_{console_type}", e.output)


def _console_menu(t):
    """The two-level menu, translated: [(model, [(key, output label), ...]), ...]."""
    return [
        (
            _console_names(t, outputs[0][0])[0],
            [(key, _console_names(t, key)[1]) for key, _ in outputs],
        )
        for _, outputs in console_models()
    ]


def _console_option_fields(t, console_type):
    """The decoder options Settings → Timing shows for this console, translated."""
    values = option_values(console_type, state.settings)
    fields = []
    for opt, default in option_specs(console_type):
        value = values[opt.key]
        fields.append(
            {
                "key": opt.key,
                "label": t.get(f"console_opt_{opt.key}", opt.label),
                "help": t.get(f"console_opt_{opt.key}_help", opt.help),
                "value": value,
                "default": default,
                "choices": [
                    (value, t.get(f"console_opt_{opt.key}_{value}", label))
                    for value, label in opt.choices
                ],
                # A typed value: the select shows "Custom…" and the number field it.
                "custom_range": opt.custom_range,
                "is_custom": value not in {c for c, _ in opt.choices},
            }
        )
    return fields


def _console_from_form(form):
    """The console key the Timing form asks for, or '' when it does not say.

    The first menu picks a model; when the second still holds an output of the
    previous model (it is only re-rendered after the post), take the new model's
    default output.
    """
    want = form.get("console_type", "").strip()
    model = form.get("console_model", "").strip()
    if not model:
        return want
    for key, _ in dict(console_models()).get(model, []):
        if key == want:
            return want
    return default_output(model) or want


def _users_action(form):
    """Add, change or delete one of the non-owner users. Returns an error key, or
    None once settings changed."""
    action = form.get("users_action", "")
    name = form.get("users_name", "").strip()
    password = form.get("users_password", "")
    roles = state.clean_roles(form.getlist("users_roles"))
    if not name:
        return "users_error_name"
    if action == "add":
        if state.user_exists(name):
            return "users_error_exists"
        if not password:
            return "users_error_password"
        if not roles:
            return "users_error_roles"
        state.add_user(name, password, roles)
    elif action == "save":
        if not roles:
            return "users_error_roles"
        if not state.update_user(name, password=password or None, roles=roles):
            return "users_error_name"
    elif action == "delete":
        state.delete_user(name)
    else:
        return "users_error_name"
    return None


def _save_rounds(form, audience):
    """Store which Lenex rounds follow the event name for *audience*, and whether
    a heat's own age group and the gender go in it; True if any changed.

    Checkboxes named per key rather than after the setting, so the generic sweep
    never sees them; validated against `ROUND_NAMES` so a stale form cannot store
    a key no locale has a word for.
    """
    setting = f"round_names_{audience}"
    shown = [k for k in ROUND_NAMES if f"round_{audience}_{k}" in form]
    boxes = {
        key: key in form for key in (f"heat_age_{audience}", f"name_gender_{audience}")
    }
    if shown == list(state.settings.get(setting, ROUND_NAMES)) and all(
        on == state.settings.get(key, True) for key, on in boxes.items()
    ):
        return False
    state.settings[setting] = shown
    state.settings.update(boxes)
    # The name is composed into the frame, so a board would keep the old one
    # until the next heat; the start list is cached by every Schedule tab and by
    # the cloud until told to re-fetch.
    send_event_info()
    announce_schedule()
    return True


def _save_names_as_is(form):
    """Store whether the loaded meet's event names show unparsed; True if changed."""
    uid = state._active_meet_uid
    if not uid:
        return False
    wanted = "names_as_is" in form
    if wanted == state.event_names_as_is(uid):
        return False
    uids = [u for u in state.settings.get("event_names_as_is", []) if u != uid]
    state.settings["event_names_as_is"] = [*uids, uid] if wanted else uids
    # Same reach as a round change (`_save_rounds`): the name is in every frame
    # and in every cached schedule.
    send_event_info()
    announce_schedule()
    return True


def _settings_view(request, form):
    users_error = account_error = None
    if request.method == "POST":
        modified = False
        icon_error = None
        console_changed = False
        # Snapshot for the generic sweep near the end of this function: it must
        # not touch anything a typed handler above has already dealt with.
        before = dict(state.settings)

        if "meet_file" in form and state._test_session is None:
            file = form["meet_file"]
            if file and file.filename and is_upload(file.filename):
                tmp = os.path.join(
                    state.MEET_FOLDER, ".upload" + extension(file.filename)
                )
                save_upload(file, tmp)
                err = add_meet_from(tmp, file.filename)
                if err:
                    return PlainTextResponse(err)
                modified = True

        if "meet_file_load_submit" in form and state._test_session is None:
            selected = form.get("meet_file_select", "").strip()
            if selected:
                dest = os.path.join(state.MEET_FOLDER, os.path.basename(selected))
                if os.path.isfile(dest):
                    err = _load_meet_file(dest)
                    if err:
                        return PlainTextResponse(err)
                    modified = True
            elif state._active_meet_file:
                state.clear_meet()
                state._active_meet_file = ""
                state.settings["last_meet_file"] = ""
                send_event_info()
                announce_schedule()
                modified = True

        if "pool_setup_submit" in form:
            first_before = state.first_lane()
            for key, default in (
                ("num_lanes", 8),
                ("first_lane", 1),
                ("pool_length", 25),
                ("touchpad_sides", 1),
            ):
                try:
                    val = int(form.get(key, default))
                    if key == "first_lane":
                        val = 0 if val == 0 else 1
                    if val != int(state.settings.get(key, default)):
                        state.settings[key] = val
                        modified = True
                except (ValueError, TypeError):
                    pass
            if state.first_lane() != first_before:
                # Every row now stands for another lane: the decoders read lane
                # numbers off the wire, and the names come from the meet file.
                state._decoder.configure(
                    decoder_config(
                        state.settings.get("console_type", DEFAULT_CONSOLE),
                        state.settings,
                    )
                )
                send_event_info()

        if "names_as_is_submit" in form and _save_names_as_is(form):
            modified = True

        if "timing_settings_submit" in form:
            changed = False
            wanted = {
                "serial_port": form.get("serial_port", "").strip(),
                "console_type": _console_from_form(form),
            }
            for key, val in wanted.items():
                if val and val != state.settings.get(key):
                    state.settings[key] = val
                    changed = True
                    modified = True
                    console_changed = console_changed or key == "console_type"
            if "console_host" in form:
                host = form.get("console_host", "").strip()
                if host != state.settings.get("console_host", ""):
                    state.settings["console_host"] = host
                    changed = modified = True
            if not console_changed:
                # The option fields on the page belong to the console it showed; after
                # a console change they are the previous console's, and ignored.
                ct = state.settings.get("console_type", DEFAULT_CONSOLE)
                current = option_values(ct, state.settings)
                saved = dict(state.settings.get("console_options") or {})
                mine = dict(saved.get(ct) or {})
                for opt, _ in option_specs(ct):
                    val = form.get(f"console_opt_{opt.key}", "")
                    if val == "custom" and opt.custom_range:
                        val = form.get(f"console_opt_{opt.key}_custom", "").strip()
                    if opt.accepts(val) and val != current[opt.key]:
                        mine[opt.key] = val
                        changed = modified = True
                if mine != (saved.get(ct) or {}):
                    saved[ct] = mine
                    state.settings["console_options"] = saved
            if changed:
                prev = state._decoder
                state._decoder_console_type = state.settings.get(
                    "console_type", DEFAULT_CONSOLE
                )
                decoder = make_decoder(state._decoder_console_type, state.settings)
                # Keep the heat the boards are already showing. `make_decoder` builds
                # a blank decoder, so without this, changing the serial port — or
                # switching to or from the manual console mid-meet — silently drops
                # the event and heat off every board until something re-announces it.
                # A console eventually does; the manual one never will, since there is
                # no console there to re-announce. An OSM6 decoder takes the race over
                # as well: no console repeats it. Taken over before the swap, so the
                # worker never meets the blank decoder.
                decoder.carry_over(prev)
                state._decoder = decoder
                _restart_worker()
                # A console that times nothing feeds no Results: TVs on it say so.
                tell_views()

        if "timing_tuning_submit" in form:
            # Console behaviour, not display behaviour: `finish_debounce` gates when a
            # results snapshot is published (worker.py), `split_min_duration` how long a
            # lane must stay stopped to count a length (the decoder). They lived in an
            # Appearance > Flow pane beside three timeouts that only `scoreboard.html`
            # read; that template is gone and these moved to Timing, where they belong.
            decoder_changed = False
            try:
                val = round(max(0.5, float(form.get("finish_debounce", 3.0))), 1)
                if val != state.settings.get("finish_debounce", 3.0):
                    state.settings["finish_debounce"] = val
                    modified = True
            except (ValueError, TypeError):
                pass
            try:
                val = round(max(0.5, float(form.get("split_min_duration", 1.0))), 1)
                if val != state.settings.get("split_min_duration", 1.0):
                    state.settings["split_min_duration"] = val
                    modified = decoder_changed = True
            except (ValueError, TypeError):
                pass
            if decoder_changed:
                # The decoder reads this in configure(), which otherwise runs only at
                # startup — so until now a changed value sat in settings.json and did
                # nothing until the server was restarted.
                state._decoder.configure(
                    decoder_config(
                        state.settings.get("console_type", DEFAULT_CONSOLE),
                        state.settings,
                    )
                )

        if "display_settings_submit" in form:
            for key in (
                "show_lane_header",
                "show_name_header",
                "show_club_header",
                "show_time_header",
                "show_delta_header",
                "show_position_header",
                "show_name",
                "show_club",
                "show_delta",
                "show_position",
                "show_podium",
                "show_laps",
            ):
                val = key in form
                if val != state.settings.get(key, True):
                    state.settings[key] = val
                    modified = True
            sort_val = form.get("results_sort", "lane")
            if sort_val in ("lane", "place") and sort_val != state.settings.get(
                "results_sort", "lane"
            ):
                state.settings["results_sort"] = sort_val
                modified = True
            board_dir = form.get("board_lane_direction", "up")
            if board_dir in ("up", "down") and board_dir != state.settings.get(
                "board_lane_direction", "up"
            ):
                state.settings["board_lane_direction"] = board_dir
                modified = True
            # Validated against the pair rather than stored as given: this reaches
            # every board through the relay's settings block, and an unknown value
            # would leave a client choosing its own meaning for the column.
            dir_val = form.get("lap_direction", "up")
            if dir_val in ("up", "down") and dir_val != state.settings.get(
                "lap_direction", "up"
            ):
                state.settings["lap_direction"] = dir_val
                modified = True
            for key in ("locale", "label_style"):
                if key in form and state.settings.get(key) != form.get(key):
                    state.settings[key] = form.get(key)
                    modified = True
            if _save_rounds(form, "board"):
                modified = True

        # Scoreboard → Display's sibling under Phones: its own form, so neither
        # card's save clears the other's checkboxes.
        if "phones_settings_submit" in form:
            # Validated like `lap_direction`: a phone reads it as the meet's
            # starting lane order.
            lanes_val = form.get("lane_direction", "up")
            if lanes_val in ("up", "down") and lanes_val != state.settings.get(
                "lane_direction", "up"
            ):
                state.settings["lane_direction"] = lanes_val
                modified = True
            if _save_rounds(form, "phone"):
                modified = True

        if "splash_settings_submit" in form:
            # meet_title moved here with its input: it heads the splash screen on
            # the TV display, so it lives in that card rather than the column one.
            if "meet_title" in form and state.settings.get("meet_title") != form.get(
                "meet_title"
            ):
                state.settings["meet_title"] = form.get("meet_title")
                modified = True
            splash_file = form.get("splash_file")
            if splash_file and splash_file.filename:
                filename = os.path.basename(splash_file.filename)
                save_upload(splash_file, os.path.join(state.IMAGES_DIR, filename))
                state.settings["splash_url"] = filename
                modified = True
            elif "splash_url" in form:
                val = os.path.basename(form.get("splash_url", ""))
                if val != state.settings.get("splash_url", ""):
                    state.settings["splash_url"] = val
                    modified = True
            try:
                ci = max(3, int(form.get("carousel_interval", 10)))
                if ci != int(state.settings.get("carousel_interval", 10)):
                    state.settings["carousel_interval"] = ci
                    modified = True
            except (ValueError, TypeError):
                pass

        elif "theme_update_submit" in form:
            file = form.get("theme_file")
            if file and file.filename and file.filename.endswith(".toml"):
                filename = os.path.basename(file.filename)
                save_upload(file, os.path.join(state.CUSTOM_THEME_FOLDER, filename))
                code = os.path.splitext(filename)[0]
                colors, fonts = state.load_theme(code)
                state.settings["active_theme"] = code
                state.settings["theme_colors"] = colors
                state.settings["theme_fonts"] = fonts
                modified = True
            else:
                code = os.path.basename(
                    form.get(
                        "theme_select", state.settings.get("active_theme", "default")
                    )
                )
                if code != state.settings.get("active_theme", "default"):
                    colors, fonts = state.load_theme(code)
                    state.settings["active_theme"] = code
                    state.settings["theme_colors"] = colors
                    state.settings["theme_fonts"] = fonts
                    modified = True
                else:
                    colors = {}
                    for key in state.DEFAULT_THEME_COLORS:
                        form_key = "color_" + key
                        if form_key in form:
                            colors[key] = form[form_key]
                    fonts = {}
                    val = form.get("font_family", "").strip()
                    if val:
                        fonts["family"] = val
                    val = form.get("font_digits", "").strip()
                    if val:
                        fonts["digits"] = val
                    val = form.get("font_timing", "").strip()
                    if val:
                        fonts["timing"] = val
                    state.settings["theme_colors"] = {
                        **state.DEFAULT_THEME_COLORS,
                        **colors,
                    }
                    state.settings["theme_fonts"] = {
                        **state.DEFAULT_THEME_FONTS,
                        **fonts,
                    }
                    modified = True

        elif "theme_save_submit" in form:
            name = form.get("theme_name", "").strip()
            if name:
                code = re.sub(r"[^a-z0-9_-]", "_", name.lower())
                colors = {
                    **state.DEFAULT_THEME_COLORS,
                    **state.settings.get("theme_colors", {}),
                }
                fonts = {
                    **state.DEFAULT_THEME_FONTS,
                    **state.settings.get("theme_fonts", {}),
                }
                # json.dumps for every value: a TOML basic string takes the same
                # escapes, and a `"` in a name or a font stack written raw ended
                # the string early — the file no longer parsed, or gained a key.
                lines = [f"name = {json.dumps(name)}\n", "\n", "[colors]\n"]
                for k, v in colors.items():
                    lines.append(f"{k} = {json.dumps(str(v))}\n")
                lines.append("\n[fonts]\n")
                for k, v in fonts.items():
                    lines.append(f"{k} = {json.dumps(str(v))}\n")
                with open(
                    os.path.join(state.CUSTOM_THEME_FOLDER, code + ".toml"),
                    "w",
                    encoding="utf-8",
                ) as fh:
                    fh.writelines(lines)
                state.settings["active_theme"] = code
                modified = True

        if "cloud_settings_submit" in form:
            # Pi-global cloud connection (one relay key per box).
            for key in ("cloud_relay_url", "cloud_relay_key"):
                val = form.get(key, "").strip()
                if val != state.settings.get(key, ""):
                    state.settings[key] = val
                    modified = True
            # Where the organizer is based. Sent with every register; the cloud
            # records it beside the admin's entry, never over it, and the region
            # stays the admin's (docs/architecture/scaling.md).
            country, province = clean_location(
                form.get("cloud_country", ""), form.get("cloud_province", "")
            )
            for key, val in (("cloud_country", country), ("cloud_province", province)):
                if val != state.settings.get(key, ""):
                    state.settings[key] = val
                    modified = True
            if modified:
                import relay as _relay

                _relay.update_metadata()

        if "users_action" in form:
            users_error = _users_action(form)
            modified = users_error is None

        if "meet_appearance_submit" in form:
            # Per-meet cloud appearance — saved to the loaded meet's profile so
            # each meet (e.g. each day of a split meet) keeps its own.
            for key in (
                "meet_location",
                "cloud_label_style",
                "app_window_title",
                "cloud_meet_title",
            ):
                val = form.get(key, "").strip()
                if val != state.settings.get(key, ""):
                    state.settings[key] = val
                    modified = True

            # ── Picker image ──────────────────────────────────────────────────
            picker_image_error = None
            picker_image_file = form.get("picker_image")
            if picker_image_file and picker_image_file.filename:
                try:
                    from PIL import Image

                    img = Image.open(picker_image_file.file)
                    orig_name = os.path.basename(picker_image_file.filename)
                    img.save(os.path.join(state.PICKER_DIR, orig_name), optimize=True)
                    state.settings["active_picker_image"] = orig_name
                    modified = True
                except Exception as e:
                    picker_image_error = f"Could not process image: {e}"
            else:
                selected_pi = os.path.basename(
                    form.get("selected_picker_image", "").strip()
                )
                if selected_pi != state.settings.get("active_picker_image", ""):
                    state.settings["active_picker_image"] = selected_pi
                    modified = True

            # ── Home screen icon ──────────────────────────────────────────────
            if form.get("remove_home_icon"):
                _render_home_icon("")
                state.settings["active_home_icon"] = ""
                modified = True
            icon_file = form.get("home_icon")
            if icon_file and icon_file.filename:
                try:
                    from PIL import Image

                    img = Image.open(icon_file.file)
                    if img.size not in [(512, 512), (1024, 1024)]:
                        icon_error = f"Icon must be 512×512 or 1024×1024 px (uploaded: {img.size[0]}×{img.size[1]})."
                    else:
                        orig_name = os.path.basename(icon_file.filename)
                        img.save(
                            os.path.join(state.ICONS_DIR, orig_name),
                            "PNG",
                            optimize=True,
                        )
                        _render_home_icon(orig_name)
                        state.settings["active_home_icon"] = orig_name
                        modified = True
                except Exception as e:
                    icon_error = f"Could not process image: {e}"
            else:
                selected = os.path.basename(form.get("selected_home_icon", "").strip())
                if selected != state.settings.get("active_home_icon", ""):
                    _render_home_icon(selected)
                    state.settings["active_home_icon"] = selected
                    modified = True

            if modified:
                state.save_meet_profile(state._active_meet_uid)
                import relay as _relay

                _relay.update_metadata()

        elif "cloud_settings_submit" not in form and "users_action" not in form:
            # The account form changes the signed-in user's own login. Only the
            # owner can rename here: another user's name is what the owner gave them.
            me = str(request.session.get("user", ""))
            new_name = form.get("user_name", "").strip()
            new_pass = form.get("password", "").strip()
            if new_pass and new_pass != form.get("password2", new_pass).strip():
                account_error = "account_error_mismatch"
            elif state.is_owner(me):
                if new_name and new_name != state.settings.get("username"):
                    if state.find_user(new_name) is not None:
                        account_error = "users_error_exists"
                    else:
                        state.settings["username"] = new_name
                        me = new_name
                        modified = True
                if new_pass and not state.check_password(new_pass):
                    state.set_password(new_pass)
                    modified = True
            elif new_pass and state.update_user(me, password=new_pass):
                modified = True
            if modified:
                # Every other session of this user ends with the old login
                # (web.signed_in); the one that changed it carries on under the new.
                request.session["user"] = me
                request.session["cred"] = credentials_stamp(me)
            # Generic sweep, so a form field with no dedicated handler still
            # saves. Two rules keep it from doing damage:
            #
            # 1. Skip anything a typed handler already changed this request. This
            #    runs *after* them, and it used to overwrite their clamped value
            #    with the raw form text — silently undoing every `max(...)` bound
            #    above. A carousel interval of 1s got through a 3s minimum, and a
            #    finish debounce of 0.1s through a 0.5s one.
            # 2. Keep the setting's type. Comparing an int against form text is
            #    always unequal, so every save rewrote `10` as `'10'` and `True`
            #    as `'1'`, and settings.json drifted to strings. Readers coerce,
            #    so nothing broke — but relay.py ships these values to the cloud
            #    as JSON, where a client checking `=== true` would.
            for k in state.settings:
                if k in _NOT_SWEPT or k not in form:
                    continue
                if state.settings[k] != before.get(k):
                    continue
                value = _coerce_like(before.get(k), form.get(k))
                if value is not None and value != state.settings[k]:
                    state.settings[k] = value
                    modified = True

        if modified:
            state.save_settings()
            # `splash_settings_submit` is in this list because /config carries the
            # title, the carousel image list and its interval — a native display
            # only re-reads them on `reload`, so without this it would keep showing
            # the old title and rotate a stale set of images.
            # A console change belongs here for the same reason: `/config` and the
            # relay's `settings` block both carry which console this is and whether
            # it times anything (docs/api.md §5.4, §6), and a client that has
            # already fetched either only re-reads it on `reload`. Switching to the
            # manual console mid-meet is exactly when a phone has to be told — it is
            # the moment its Results screen stops being able to fill (`app.md`
            # `A-11`). Re-register first, so the config the reload sends them back
            # for is the new one.
            if console_changed:
                relay.update_metadata()
            if (
                "display_settings_submit" in form
                or "phones_settings_submit" in form
                or "theme_update_submit" in form
                or "splash_settings_submit" in form
                or console_changed
            ):
                bus.emit("/scoreboard", "reload")
                bus.emit("/results", "reload")
                relay.relay_emit("reload", {})

    load_custom_decoders(state.CUSTOM_DECODERS_FOLDER)

    comm_port_list = [
        (port, f"{port}: {desc}")
        for port, desc, _hwid in serial.tools.list_ports.comports()
    ]
    if state.settings["serial_port"] not in [port for port, desc in comm_port_list]:
        comm_port_list.insert(
            0, (state.settings["serial_port"], state.settings["serial_port"])
        )

    splash_url_list = sorted(
        f
        for f in os.listdir(state.IMAGES_DIR)
        if os.path.isfile(os.path.join(state.IMAGES_DIR, f))
    )

    meet_file_list = sorted(os.path.basename(f) for f in meet_files(state.MEET_FOLDER))

    ui_lang = state.ui_locale(request)
    # Whether the user has explicitly pinned a panel language (vs. "Auto"). Only
    # an installed locale counts, so a stale cookie for a removed locale reads as
    # Auto — matching how ui_locale() resolves it.
    installed_ui = {c for c, _ in state.list_locales()}
    ui_lang_cookie = request.cookies.get("ui_lang", "")
    ui_lang_cookie = ui_lang_cookie if ui_lang_cookie in installed_ui else ""
    # docs/app.md `P-16`: the Cloud tab offers the spectator QR code, and only
    # once there is a cloud to point it at. Rendered from the same helper the
    # download itself is built from, so the button cannot appear for a field the
    # image route would then 404 on.
    qr = qr_invite()
    t = state.settings_strings(ui_lang)
    return render(
        request,
        "settings.html",
        t=t,
        qr_link=qr["link"],
        qr_origin=qr["origin"],
        ui_locale=ui_lang,
        ui_lang_cookie=ui_lang_cookie,
        meet_file_list=meet_file_list,
        terminal_commands=terminal_commands(),
        active_meet_file=state._active_meet_file,
        # What the loaded file holds, and what the parser left out of it.
        meet_summary=meet_summary(),
        meet_warnings=meet_warning_groups(t),
        meet_title=state.settings["meet_title"],
        serial_port=state.settings["serial_port"],
        serial_port_list=comm_port_list,
        console_type=state.settings.get("console_type", DEFAULT_CONSOLE),
        console_menu=_console_menu(t),
        console_option_fields=_console_option_fields(
            t, state.settings.get("console_type", DEFAULT_CONSOLE)
        ),
        console_info=_console_info_in(
            t, state.settings.get("console_type", DEFAULT_CONSOLE)
        ),
        # Whether this console has a wire at all. Gates the serial-port picker, the
        # Connection badge and the Serial Monitor: a manually driven console has
        # nothing to open, nothing to connect to and no packets to watch. Read off
        # the live decoder so a portless local-only plugin gets the same treatment.
        console_requires_serial=state._decoder.requires_serial,
        # A console served over the network (Dolphin) takes a host, not a port.
        console_transport=getattr(state._decoder, "transport", "serial"),
        console_host=state.settings.get("console_host", ""),
        user_name=request.session.get("user") or state.settings["username"],
        owner_name=state.settings["username"],
        users=[
            {"name": u.get("name", ""), "roles": state.clean_roles(u.get("roles"))}
            for u in state.users()
        ],
        user_roles=state.ROLES,
        users_error=users_error,
        account_error=account_error,
        splash_url_list=splash_url_list,
        splash_url=state.settings.get("splash_url", ""),
        carousel_interval=int(state.settings.get("carousel_interval", 10)),
        locale=state.settings.get("locale", "en"),
        locale_list=state.list_locales(),
        label_style=state.settings.get("label_style", "short"),
        num_lanes=int(state.settings.get("num_lanes", 6)),
        show_lane_header=state.settings.get("show_lane_header", True),
        show_name_header=state.settings.get("show_name_header", True),
        show_club_header=state.settings.get("show_club_header", True),
        show_time_header=state.settings.get("show_time_header", True),
        show_delta_header=state.settings.get("show_delta_header", True),
        show_position_header=state.settings.get("show_position_header", True),
        show_name=state.settings.get("show_name", True),
        show_club=state.settings.get("show_club", True),
        show_delta=state.settings.get("show_delta", True),
        show_position=state.settings.get("show_position", True),
        show_laps=state.settings.get("show_laps", False),
        lap_direction=state.settings.get("lap_direction", "up"),
        lane_direction=state.settings.get("lane_direction", "up"),
        names_as_is=state.event_names_as_is(),
        round_names=ROUND_NAMES,
        round_words=state.i18n_bundle(ui_lang)["event_name"],
        round_names_board=state.settings.get("round_names_board", ROUND_NAMES),
        round_names_phone=state.settings.get("round_names_phone", ROUND_NAMES),
        heat_age_board=state.settings.get("heat_age_board", True),
        heat_age_phone=state.settings.get("heat_age_phone", True),
        name_gender_board=state.settings.get("name_gender_board", True),
        name_gender_phone=state.settings.get("name_gender_phone", True),
        results_sort=state.settings.get("results_sort", "lane"),
        board_lane_direction=state.settings.get("board_lane_direction", "up"),
        active_theme=state.settings.get("active_theme", "default"),
        theme_list=state.list_builtin_themes(),
        custom_theme_list=state.list_custom_themes(),
        custom_theme_codes=[c for c, _ in state.list_custom_themes()],
        theme_colors={
            **state.DEFAULT_THEME_COLORS,
            **state.settings.get("theme_colors", {}),
        },
        # Baseline for the "changed from default" hint: the active theme's own
        # colours (built-in default theme → factory DEFAULT_THEME_COLORS).
        theme_color_defaults=state.load_theme(
            state.settings.get("active_theme", "default")
        )[0],
        theme_fonts={
            **state.DEFAULT_THEME_FONTS,
            **state.settings.get("theme_fonts", {}),
        },
        cloud_relay_url=state.settings.get("cloud_relay_url", ""),
        cloud_relay_key=state.settings.get("cloud_relay_key", ""),
        cloud_country=state.settings.get("cloud_country", ""),
        cloud_province=province_code(
            state.settings.get("cloud_country", ""),
            state.settings.get("cloud_province", ""),
        ),
        countries=COUNTRIES,
        wifi_countries=wifi_countries(),
        cloud_proxy=state.settings.get("cloud_proxy", ""),
        provinces=province_choices(ui_lang),
        # docs/app.md `P-01`: a meet past its dates is off the cloud's picker,
        # unless its operator keeps it a while (`/meet_keep_listed`).
        meet_ended=relay.meet_over(),
        can_keep_listed=relay.can_keep_listed(),
        keep_listed_until=_local_time(relay.keep_listed_until()),
        keep_listed_deadline=_local_time(relay.keep_listed_deadline()),
        meet_location=state.settings.get("meet_location", ""),
        cloud_label_style=state.settings.get("cloud_label_style", "short"),
        app_window_title=state.settings.get("app_window_title", ""),
        cloud_meet_title=state.settings.get("cloud_meet_title", ""),
        has_home_icon=os.path.exists(state.HOME_ICON_PATH),
        icon_error=icon_error if request.method == "POST" else None,
        active_home_icon=state.settings.get("active_home_icon", ""),
        icon_list=sorted(
            f
            for f in (
                os.listdir(state.ICONS_DIR) if os.path.isdir(state.ICONS_DIR) else []
            )
            if f.endswith(".png")
            and f not in ("home_icon.png", "home_icon_512.png")
            and os.path.isfile(os.path.join(state.ICONS_DIR, f))
        ),
        active_picker_image=state.settings.get("active_picker_image", ""),
        picker_image_error=(
            locals().get("picker_image_error") if request.method == "POST" else None
        ),
        picker_image_list=sorted(
            f
            for f in (
                os.listdir(state.PICKER_DIR) if os.path.isdir(state.PICKER_DIR) else []
            )
            if os.path.isfile(os.path.join(state.PICKER_DIR, f))
        ),
    )


@router.get("/home_icon")
def route_home_icon():
    if not os.path.exists(state.HOME_ICON_PATH):
        raise HTTPException(404)
    return FileResponse(
        state.HOME_ICON_PATH,
        media_type="image/png",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/home_icon_512")
def route_home_icon_512():
    path = (
        state.HOME_ICON_512_PATH
        if os.path.exists(state.HOME_ICON_512_PATH)
        else state.HOME_ICON_PATH
    )
    if not os.path.exists(path):
        raise HTTPException(404)
    return FileResponse(
        path, media_type="image/png", headers={"Cache-Control": "no-cache"}
    )


@router.get("/picker_image")
def route_picker_image():
    active = state.settings.get("active_picker_image", "")
    if not active:
        raise HTTPException(404)
    path = os.path.join(state.PICKER_DIR, active)
    if not os.path.isfile(path):
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


@router.get("/manifest.json")
def route_manifest():
    app_title = (
        state.settings.get("app_window_title")
        or state.meet.meet_info.get("name")
        or state.settings.get("meet_title")
        or "Splouch"
    )
    icons = (
        [
            {"src": "/home_icon", "sizes": "192x192", "type": "image/png"},
            {"src": "/home_icon_512", "sizes": "512x512", "type": "image/png"},
        ]
        if os.path.exists(state.HOME_ICON_PATH)
        else [
            {
                "src": "/static/img/default_mobile_icon.png",
                "sizes": "1024x1024",
                "type": "image/png",
            },
        ]
    )
    manifest = {
        "name": app_title,
        "short_name": app_title,
        "start_url": "/",
        "display": "standalone",
        "background_color": "#000000",
        "theme_color": "#000000",
        "icons": icons,
    }
    return Response(json.dumps(manifest), media_type="application/manifest+json")
