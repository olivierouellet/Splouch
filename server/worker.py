import contextlib
import glob
import ipaddress
import json
import os
import queue
import re
import select
import socket
import subprocess
import time
import traceback

import serial

import bus
import relay
import state
from console_decoders import make_decoder, same_decoding
from console_decoders.utils import parse_time_hundredths, split_step
from meet_data import (
    _build_results_snapshot,
    _get_next_heats,
    announce_schedule,
    board_lane_first,
    board_lane_parts,
    current_round,
    delta_fields,
    event_distance,
    get_event_name_display,
    get_event_name_parts,
    get_lane_seed_time,
    has_heat,
    heat_step,
    publish_results,
    send_event_info,
)
from meet_parsers.meet_file import is_csv, load_structured
from split_places import SplitPlaces
from splouch_times import wire_time


def _auto_dismiss_overlay():
    if state._overlay_active:
        state._overlay_active = False
        bus.emit("/scoreboard", "display_overlay", {"active": False})


def _load_meet_from_disk(filename):
    """Re-read a meet file already known to `settings` back into `state.meet`.

    The same two calls `state.load_settings()` makes at boot, and deliberately not
    `routes/settings._load_meet_file()`: that one rewrites `settings`, re-applies
    the meet's cloud profile and re-registers with the relay, none of which is
    wanted for a meet that never actually changed — only the in-memory copy did.
    """
    path = os.path.join(state.MEET_FOLDER, filename)
    if not filename or not os.path.isfile(path):
        return False
    try:
        if is_csv(path):
            state.load_event_info(path)
        else:
            state.set_lenex(load_structured(path))
        return True
    except Exception:
        print(f"[test] could not restore {filename}", flush=True)
        traceback.print_exc()
        return False


def forget_current_heat():
    """Drop the decoder's idea of which event and heat is on.

    `send_event_info` asks the *decoder* what is current and looks the lanes up in
    whatever meet is loaded *now*. Swapping one meet for another without clearing
    this publishes the previous meet's event and heat number against a meet that
    does not contain them — right-looking numbers over eight blank lanes, until the
    console or the recording says otherwise.

    That is what a test session did on every run but the first after a restart: the
    board showed the last session's heat with no swimmers in it, and an operator
    reasonably read that as "the names come up late".

    `(0, 0)` is the "nothing yet" sentinel `send_event_info` already understands, so
    the header simply stays blank — the same thing it shows on a cold boot. Clearing
    it also guarantees the next announcement counts as a *change*, so `event_changed`
    fires and the names load, even when the new recording opens on the same event and
    heat the old one ended with.

    Safe to clear here because a *recording* always re-announces: every file in
    `console_recordings/` opens with its event and heat. Coming back out is the other
    way round — see `restore_current_heat`.
    """
    state._test_saved_heat = state._decoder.last_event_sent
    state._decoder.last_event_sent = (0, 0)
    state._decoder.reset_lanes()  # for the side effect; the caller repaints


def recording_console(path, source):
    """The console key a recording was made on, or '' when nobody can say.

    A `<name>.console` file beside the recording names it. A bundled one without is
    a CTS capture — every recording shipped before the Omnisport one was. An
    operator's own upload has no sidecar and is their own console's output, which
    is exactly what '' means.
    """
    sidecar = os.path.splitext(path)[0] + ".console"
    try:
        with open(sidecar, encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            return key
    except OSError:
        pass
    return state.REPLAY_CONSOLE_TYPE if source == "builtin" else ""


def use_replay_decoder(console=""):
    """Lend the replay a decoder that can actually read it. Returns the key, or ''.

    A recording is a capture of a wire, and `_play_recording` feeds its bytes to
    whatever `state._decoder` happens to be. Two cases read it as nothing:

    * **It came from another console.** A bundled Omnisport capture under a CTS
      decoder finds no packet in it at all. `console` is the recording's own key
      (`recording_console`), and when its decoder is not the configured one, the
      replay runs under it. Compared by how they decode (`same_decoding`: class,
      preset, options), not key: a System 5 and a Gen7 Legacy share the CTS legacy
      decoder and need nothing lent, while an OmniSport set to OMNI6000 does.
    * **The console has no wire.** `ManualDecoder.feed` returns `{}` and
      `is_packet_start` is always False, so every byte decoded to nothing: no
      `event_changed`, no names, no times, and a test badge (emitted by
      `_test_play`, never through the decoder) over eight empty lanes. Asked of the
      decoder rather than `settings['console_type'] == 'manual'`, so a portless
      plugin in ~/SplouchData/console_decoders/ is covered for free.

    A recording with no known console under a console with a wire keeps that
    console's decoder: it is the operator's own capture, and a Quantum operator
    replaying a Quantum capture must not be handed a CTS.

    The whole object is set aside rather than its fields, so the console's own state
    comes back untouched — see `state._test_saved_decoder`.
    """
    want = console or (
        "" if state._decoder.requires_serial else state.REPLAY_CONSOLE_TYPE
    )
    if not want:
        return ""
    stand_in = make_decoder(want, state.settings)
    if type(stand_in) is type(state._decoder) and same_decoding(
        want, state._decoder_console_type, state.settings
    ):
        return ""
    state._test_saved_decoder = state._decoder
    state._decoder = stand_in
    state._test_replay_console = want
    print(
        f"[test] replaying under {want} — "
        f"{state.settings.get('console_type')} cannot read this recording",
        flush=True,
    )
    return want


def restore_current_heat():
    """Put back the heat the *console* was on before the test session began.

    Deliberately not a clear. A console is not obliged to repeat itself: a CTS
    re-announces its event and heat several times a second (verified against
    a real capture — it comes back within 44 packets), but a Quantum sends it
    exactly once, when the heat is readied (`A='0'`, "ready at start", in its
    protocol notes). Clearing on the way out would leave that board with no event
    and no names until somebody readied the next heat — a test session run mid-meet
    would cost the operator the heat they were on.

    What we knew before the replay started is the console's own last word, and a far
    better answer than the recording's. The lanes are still reset: those times
    belonged to the replay.
    """
    if state._test_saved_decoder is not None:
        # The console's decoder was set aside whole, so its `last_event_sent` went
        # with it and there is nothing to put back by hand. Restoring the *saved*
        # heat here would be actively wrong under the manual console: that field is
        # the heat the operator put on the boards, and `forget_current_heat` was
        # looking at the stand-in by the time it ran, so the saved value is the
        # stand-in's (0, 0) — it would clear the meet the test was supposed to leave
        # alone. Dropping the stand-in drops the replay's lanes with it.
        state._decoder = state._test_saved_decoder
        state._test_saved_decoder = None
        state._test_replay_console = ""
        state._test_saved_heat = None
        return
    state._decoder.last_event_sent = state._test_saved_heat or (0, 0)
    state._test_saved_heat = None
    state._decoder.reset_lanes()


def _cleanup_test_meet():
    """Put the operator's meet back after a test session.

    This used to delete every `.lxf` and `.csv` in MEET_FOLDER. That folder holds
    the *list* of uploaded meet files with one of them active, so it was deleting
    meets the test had never touched — survivable only because a test could not
    start with a meet loaded, which is exactly the restriction being lifted here.

    Nothing is deleted from MEET_FOLDER now, and nothing was ever moved out of it:
    the test's start lists live in TEST_MEET_FOLDER and only the in-memory
    `state.meet` was swapped, so restoring is a re-read.
    """
    if not state._test_meet_active:
        return
    for f in glob.glob(os.path.join(state.TEST_MEET_FOLDER, "*")):
        with contextlib.suppress(OSError):
            os.remove(f)
    if not _load_meet_from_disk(state._active_meet_file):
        state.clear_meet()  # nothing was loaded before the test, or it has gone
    state._test_meet_active = False
    state._test_meet_name = ""
    send_event_info()
    announce_schedule()


def end_test_session():
    """Undo everything a test session changed — both endings share this.

    A recording can finish on its own (`_run_test_session`) or be stopped from the
    Test tab (`routes/debug._test_stop`); the operator should not be able to tell
    which one they got.

    The board wipe goes out as its own `reset` rather than riding on
    `test_mode {active: false}`: that frame means "the badge comes down" on both
    displays, and folding a wipe into it would make stopping a test clear a board
    the operator may have stopped it precisely to keep looking at. `reset` is the
    explicit version, sent only once the real meet is back.
    """
    # Before the meet is restored, so its `send_event_info` publishes the console's
    # own heat against the operator's own meet rather than the replay's.
    restore_current_heat()
    had_test_meet = state._test_meet_active
    _cleanup_test_meet()
    if not had_test_meet:
        # No companion, so `_cleanup_test_meet` returned without broadcasting — but
        # the boards are about to be wiped, and something has to put the names back.
        send_event_info()
    # Only after the meet is restored, so the boards repaint from the real one.
    bus.emit("/scoreboard", "test_mode", {"active": False})
    bus.emit("/scoreboard", "reset", {})
    # `reset` wipes the boards that are connected; this wipes the one the *next*
    # client gets. Without it the replay cache would still hold the recording's
    # lanes, and a kiosk reconnecting after a test would be handed a heat that never
    # swam. Refilled immediately with the real meet's names, which is what the
    # clients that just took the `reset` are showing.
    state.board.clear()
    send_event_info()
    # A session left at 10x would still be at 10x the next time the real console
    # feeds the board. It changes nothing live, but the Test tab reads as if it did.
    state.in_speed = 1.0
    if state._test_local_only:
        state._test_local_only = False
        # Only restore what we interrupted: an operator who had the cloud switched
        # off before the test must not find it switched on after it.
        if state._test_saved_results is not None:
            state._last_results_snapshot = state._test_saved_results
            state._test_saved_results = None
        if state._test_relay_was_running:
            state._test_relay_was_running = False
            relay.start()
    bus.emit("/settings", "test_status", {})


def _list_sessions():
    result = []
    for folder, source in [
        (state.SESSIONS_FOLDER, "builtin"),
        (state.CUSTOM_SESSIONS_FOLDER, "custom"),
    ]:
        for ext in ("*.serial", "*.raw"):
            result.extend(
                {
                    "name": os.path.basename(path),
                    "source": source,
                    "path": path,
                    "console": recording_console(path, source),
                }
                for path in sorted(glob.glob(os.path.join(folder, ext)))
            )
    return result


# ── Packet handler helpers ─────────────────────────────────────────────────────


def _on_event_changed(updates, ev, ht):
    m = state.meet
    updates["current_round"] = current_round(ev, m)
    updates["event_name"] = get_event_name_display(ev, ht)
    updates["event_name_short"] = get_event_name_display(ev, ht, short=True)
    updates["event_name_parts"] = get_event_name_parts(ev, ht)
    updates["heat_time"] = m.heat_times.get(ev, {}).get(ht, "")
    pool_len = int(state.settings.get("pool_length", 25))
    dist = event_distance(ev, m)
    updates["expected_splits"] = (dist // pool_len) if (dist and pool_len) else 0
    # How much one counted split is worth in this pool (docs/api.md §5.1). Both
    # numbers come from the venue, not from the console: a display needs them to know
    # which length is the last one, and the test is `splits + split_step >=
    # expected_splits` — not `splits + 1` where only one end has touchpads.
    updates["split_step"] = split_step(state.settings.get("touchpad_sides", 1))
    seed_times = {}
    heat_lanes = []
    # Rows 1-12 on the board; the meet file is looked up by the pool's own lane
    # number, which is the row minus one in a pool numbered from lane 0.
    for i in range(1, 13):
        lane = state.lane_of(i)
        name, club, alt = board_lane_parts(ev, ht, i)
        if name:
            heat_lanes.append(i)
        updates[f"lane_name{i}"] = name
        updates[f"lane_first{i}"] = board_lane_first(ev, ht, i)
        updates[f"lane_club{i}"] = club
        updates[f"lane_name_alt{i}"] = alt
        st = get_lane_seed_time(ev, ht, lane)
        if st:
            seed_times[i] = st
    state._decoder.set_seed_times(seed_times)
    state._decoder.set_heat_lanes(heat_lanes)
    print(f"[seed_times] event={(ev, ht)} loaded: {seed_times}", flush=True)
    next_heats_data = {
        "heats": _get_next_heats(
            ev, ht, num_lanes=int(state.settings.get("num_lanes", 8))
        )
    }
    bus.emit("/results", "next_heats", next_heats_data)
    relay.relay_emit("next_heats", next_heats_data)


def _on_scratch_changed(updates):
    """The console scratched a lane, or gave one back: re-send who is in each row.

    Every row, not just the one that moved — the set is small and this keeps one
    path for it. The heat is the decoder's, as `send_event_info` reads it.
    """
    ev, ht = state._decoder.last_event_sent
    if (ev, ht) == (0, 0):
        return
    scratched = state._decoder.scratched_lanes()
    print(f"[scratch] rows {sorted(scratched) or 'none'}", flush=True)
    for i in range(1, 13):
        name, club, alt = board_lane_parts(ev, ht, i)
        updates[f"lane_name{i}"] = name
        updates[f"lane_first{i}"] = board_lane_first(ev, ht, i)
        updates[f"lane_club{i}"] = club
        updates[f"lane_name_alt{i}"] = alt


def _add_lane_deltas(updates):
    for i in range(1, 13):
        lane_time = updates.get(f"lane_time{i}")
        if not lane_time:
            continue
        if not updates.get(f"lane_place{i}", " ").strip():
            continue
        if state._decoder.lane_at_split(i):
            continue
        if i not in state._decoder.lane_seed_times:
            continue
        html, secs, better = delta_fields(lane_time, state._decoder.lane_seed_times[i])
        updates[f"lane_delta{i}"] = html
        updates[f"lane_delta_seconds{i}"] = secs
        updates[f"lane_delta_better{i}"] = better


# The order at each wall, for the TVs set to show it (split_places.py).
_split_places = SplitPlaces()


def _add_split_places(updates, new_heat=False):
    if new_heat:
        _split_places.reset(updates)
    decoder = state._decoder
    _split_places.on_updates(
        updates,
        running=state._running_lanes,
        at_split=decoder.lane_at_split,
        expected=int(
            updates.get("expected_splits") or state.board.get("expected_splits") or 0
        ),
        hundredths=lambda row: parse_time_hundredths(
            updates.get(f"lane_time{row}") or decoder.get_lane_time(row)
        ),
    )


def _packet_summary(updates):
    """Return a one-line human-readable summary of the update for the serial debug panel."""
    s = ""
    if "current_event" in updates:
        s = " Event:" + updates["current_event"] + " Heat:" + updates["current_heat"]
    if "running_time" in updates:
        s = "Running Time: " + updates["running_time"]
    for i in range(1, 13):
        if f"lane_time{i}" not in updates and not updates.get(f"lane_running{i}"):
            continue
        lane_time = updates.get(f"lane_time{i}", "")
        place = updates.get(f"lane_place{i}", " ")
        running = updates.get(f"lane_running{i}", False)
        if not s:
            s = f"{i:>4}: {place} {'running' if running else lane_time}"
    return s


def _emit_scoreboard_update():
    has_update = (
        "current_event" in state.update
        or "running_time" in state.update
        or any(key.startswith("lane_") for key in state.update)
    )
    if not has_update:
        return
    try:
        data = dict(state.update)
        state.record_board(data)
        bus.emit("/scoreboard", "update_scoreboard", data)
        relay.relay_emit("update_scoreboard", data)
    except Exception as e:
        print(f"[emit error] {e}", flush=True)
        traceback.print_exc()
    state.update.clear()


def _lane_log_summary(updates):
    """(changed-fields, per-lane-snapshot) for a race-state log line.

    `changed` is the subset of this packet that can flip the finished state — i.e.
    the likely trigger of a flip. The snapshot shows every timed/placed lane as
    'L<lane>:<place>/<time>' so a flapping lane stands out across consecutive flips.
    """
    changed = {
        k: v
        for k, v in (updates or {}).items()
        if k == "running_time"
        or k.startswith(("lane_running", "lane_time", "lane_place", "current_"))
    }
    lanes = []
    for i in range(1, int(state.settings.get("num_lanes", 8)) + 1):
        t = state._decoder.get_lane_time(i)
        p = state._decoder.get_lane_place(i).strip()
        if t or p:
            lanes.append(f"L{i}:{p or '-'}/{t or '-'}")
    return changed, " ".join(lanes)


def _remember_console_times(snap):
    """Keep a confirmed heat's console times for the Schedule (docs/app.md `S-22`).

    A lane's `channel` is its lane number — `_build_results_snapshot` looks the
    swimmer up with it.
    """
    try:
        ev, ht = int(snap.get("event") or 0), int(snap.get("heat") or 0)
    except ValueError:
        return
    lanes = {
        r["channel"]: t
        for r in snap.get("lanes", [])
        if (t := wire_time(r.get("time", "")))
    }
    if ev and ht and lanes:
        # No `schedule_update`: Schedule tabs patch the heat in place from the
        # `results_snapshot` that follows, rather than re-fetching every heat.
        state.record_console_heat(ev, ht, lanes)


def _emit_results_pending(pending):
    """Tell the boards whether the podium must wait (docs/api.md §5.1)."""
    data = {"results_pending": pending}
    state.record_board(data)
    bus.emit("/scoreboard", "update_scoreboard", data)
    relay.relay_emit("update_scoreboard", data)


def _confirm_results(snap, reason):
    """Publish a heat's results as final — `race_finished` and the snapshot.

    Runs on the worker thread when it is the console's validation, its absence or a
    heat change that decides; the plain debounce of a console that cannot validate
    keeps its own path below.
    """
    state._last_results_snapshot = snap
    was_pending = state._awaiting_validation
    state._awaiting_validation = False
    print(f"[race-state] results confirmed ({reason})", flush=True)
    _remember_console_times(snap)
    if was_pending:
        _emit_results_pending(False)
    bus.emit("/scoreboard", "race_finished", {})
    publish_results(snap)


def _validation_timeout(gen):
    if state._finish_timer_gen != gen or not state._awaiting_validation:
        return
    _confirm_results(_build_results_snapshot(), "no validation from the console")


def _on_race_state_changed(now_finished, updates=None):
    prev = state._results_prev_race_finished

    if now_finished != prev:
        changed, lanes = _lane_log_summary(updates)
        print(
            f"[race-state] finished {prev}->{now_finished} "
            f"trigger={changed} lanes=[{lanes}]",
            flush=True,
        )

    ev, ht = state._decoder.last_event_sent
    if now_finished and not prev and ev == 0 and ht:
        # The console's test race (event 0): live on every board, but it is not a
        # heat — Results keep the last real one, the Schedule saves nothing.
        print("[race-state] test race finished — not published", flush=True)
        state._results_prev_race_finished = now_finished
        return
    if now_finished and not prev and state._decoder.validates_results:
        # Every lane is in, but the console corrects after the last touch and then
        # says when the heat is official: the results wait for that. Kept fresh in
        # the meantime by `_apply_updates`, so whatever ends the wait publishes the
        # corrected heat.
        state._last_results_snapshot = _build_results_snapshot()
        state._finish_timer_gen += 1
        state._awaiting_validation = True
        print("[race-state] waiting for the console's validation", flush=True)
        _emit_results_pending(True)

        def _timeout_task(gen=state._finish_timer_gen):
            time.sleep(
                float(
                    state.settings.get("validation_timeout", state.VALIDATION_TIMEOUT)
                )
            )
            state._worker_cmds.put(lambda g=gen: _validation_timeout(g))

        bus.run_bg(_timeout_task)

    elif now_finished and not prev:
        state._last_results_snapshot = _build_results_snapshot()
        state._finish_timer_gen += 1

        def _finish_task(
            gen=state._finish_timer_gen, snap=state._last_results_snapshot
        ):
            time.sleep(
                float(
                    state.settings.get("finish_debounce", state.FINISH_DEBOUNCE_DEFAULT)
                )
            )
            if state._finish_timer_gen == gen:
                print("[race-state] results confirmed", flush=True)
                _remember_console_times(snap)
                bus.emit("/scoreboard", "race_finished", {})
                publish_results(snap)

        bus.run_bg(_finish_task)

    elif not now_finished and prev:
        # Race left the finished state. Debounce the board wipe: a transient blip
        # at race end (a stray finish/place artifact from the console) must not
        # blank the board and flicker the display. Only reset if a genuine
        # re-start is still un-finished after the debounce window.
        state._finish_timer_gen += 1
        if state._awaiting_validation:
            # A lane back in the water: nothing to validate any more.
            state._awaiting_validation = False
            _emit_results_pending(False)

        def _reset_task(gen=state._finish_timer_gen):
            time.sleep(float(state.settings.get("reset_debounce", 1.0)))
            # Hand the wipe to the worker so it runs on the decoder-owning thread.
            state._worker_cmds.put(lambda g=gen: _do_board_reset(g))

        bus.run_bg(_reset_task)

    state._results_prev_race_finished = now_finished


# ── Worker command queue ───────────────────────────────────────────────────────
# Operations that must touch the decoder but originate on another thread (the WS
# adjust_splits/next_heat handlers, the reset debounce) are posted to
# state._worker_cmds and executed here, on the decoder-owning worker thread, so the
# decoder is never accessed concurrently — no lock required.


def _drain_cmds():
    while True:
        try:
            cmd = state._worker_cmds.get_nowait()
        except queue.Empty:
            return
        try:
            cmd()
        except Exception:
            traceback.print_exc()


def _worker_adjust_splits(lane, delta):
    new_val = state._decoder.adjust_splits(lane, delta)
    data = {f"lane_splits{lane}": new_val}
    state.record_board(data)
    bus.emit("/scoreboard", "update_scoreboard", data)
    # The correction has to travel as far as the number it is correcting. Without
    # this the operator fixes the kiosk and /operator while every phone — and the
    # cloud's own join replay — keeps the wrong count until the console next sends
    # a split of its own, which under a manual console is never.
    relay.relay_emit("update_scoreboard", data)


def _worker_set_heat(ev, ht):
    """Make (ev, ht) the current heat by hand — the packet path minus the packet.

    Deliberately not `send_event_info()`, which is the smaller thing it looks like:
    that one carries no heat time and no split count, and leaves the previous heat's
    times and places sitting on the board. What a console actually does at the top of
    a heat is reset its lanes and raise `event_changed`, so that is what this does —
    the same `reset_lanes()`, the same `current_event`/`current_heat` pair, and the
    same `_on_event_changed` that a decoder's `event_changed` key triggers. Names,
    clubs, relay first names, heat time, expected splits, seed times and `next_heats`
    then all load exactly as they do under a CTS, and every client — the kiosk, the
    phones, the cloud — hears about it over the contract it already speaks.
    """
    state._decoder.last_event_sent = (ev, ht)
    updates = {"current_event": str(ev), "current_heat": str(ht)}
    updates.update(state._decoder.reset_lanes())
    _on_event_changed(updates, ev, ht)

    # Cancel any finish or reset debounce still pending from the heat being left, and
    # forget its race state. Under a manual console `race_finished()` is always False,
    # so a True left behind by a console we have just switched away from would never
    # be cleared — and the pending `_do_board_reset` would land on top of the wipe
    # this function has already done.
    state._finish_timer_gen += 1
    state._results_prev_race_finished = False
    state._awaiting_validation = False
    state._running_lanes.clear()

    state.update.update(updates)
    _emit_scoreboard_update()
    print(f"[manual] Event {ev} Heat {ht}", flush=True)


def _worker_clear_heat():
    """Take the meet off the boards — back to the blank header a cold boot shows.

    (0, 0) is the decoder's "nothing announced yet" sentinel, which `send_event_info`
    already renders as empty strings rather than a literal event 0 heat 0, so this
    needs no new state: it puts the decoder back where it started. `reset_lanes()` on
    top of it because `send_event_info` blanks the names and the deltas but not the
    times, places or split counts.

    What it is for is the end of a session — the warm-up before the meet, the gap
    between morning and afternoon — where leaving the last heat swum up on the TV
    reads as though it is about to happen again.
    """
    state._decoder.last_event_sent = (0, 0)
    state._decoder.set_seed_times({})
    state._decoder.set_heat_lanes(())
    updates = state._decoder.reset_lanes()

    state._finish_timer_gen += 1
    state._results_prev_race_finished = False
    state._awaiting_validation = False
    state._running_lanes.clear()

    state.record_board(updates)
    bus.emit("/scoreboard", "update_scoreboard", updates)
    relay.relay_emit("update_scoreboard", updates)
    # Blanks the header and every lane name; reads the (0, 0) sentinel itself.
    send_event_info()
    # And the upcoming list goes back to the top of the meet, which is what an empty
    # board means: nothing has run yet.
    next_heats_data = {
        "heats": _get_next_heats(num_lanes=int(state.settings.get("num_lanes", 8)))
    }
    bus.emit("/results", "next_heats", next_heats_data)
    relay.relay_emit("next_heats", next_heats_data)
    print("[manual] board cleared", flush=True)


def _worker_step_heat(delta):
    """Walk `delta` heats along the loaded meet's running order, if there is one."""
    nxt = heat_step(*state._decoder.last_event_sent, delta)
    if nxt:
        _worker_set_heat(*nxt)


def _worker_next_heat():
    _worker_step_heat(1)


def _worker_prev_heat():
    _worker_step_heat(-1)


def _worker_goto_heat(ev, ht):
    """Jump to a heat the operator picked out of the list.

    Validated here rather than in the WS handler because `state.meet` and the decoder
    are both read on this thread — and because the frame arrived over an
    unauthenticated LAN socket, so a heat that is not in the loaded meet is simply
    ignored rather than published as an empty board.
    """
    if has_heat(ev, ht):
        _worker_set_heat(ev, ht)


def _do_board_reset(gen):
    """Board wipe on a genuine re-start; runs on the worker (the decoder owner)."""
    if (
        state._finish_timer_gen != gen
        or state._decoder.race_finished()
        or state._running_lanes
    ):
        print(
            "[race-state] reset skipped (race active or transient un-finish)",
            flush=True,
        )
        return
    print("[race-state] board reset (sustained re-start)", flush=True)
    data = state._decoder.reset_lanes()
    state.record_board(data)
    bus.emit("/scoreboard", "update_scoreboard", data)
    relay.relay_emit("update_scoreboard", data)


def _handle_packet(buf):
    # Liveness stamp for the `meet_live` watchdog in app.py. Set before decoding, so
    # a packet the decoder rejects still counts — the link is alive either way.
    state._last_packet_at = time.monotonic()

    hex_str = ""
    # Read once: /test_record_stop may detach and close it between two reads.
    handle = state._record_handle
    if handle or state._debug_serial:
        hex_str = " ".join([f"{int(c):02X}" for c in buf])
        log_line = f"[{time.time():f}] " + hex_str + "\n"
        if handle and not state._record_raw:
            # Closed under us by /test_record_stop: the recording is over.
            with contextlib.suppress(ValueError):
                handle.write(log_line)

    try:
        # Run any queued commands (adjust_splits / next_heat / board-reset) here,
        # on the decoder-owning thread, before feeding the new packet — so nothing
        # else ever touches the decoder concurrently. No lock needed.
        _drain_cmds()

        updates = state._decoder.feed(list(buf))
        _apply_updates(updates)

        if state._debug_serial and hex_str:
            bus.emit(
                "/settings",
                "debug_line",
                {"hex": hex_str, "text": _packet_summary(updates)},
            )

    except Exception:
        traceback.print_exc()
    finally:
        time.sleep(0)  # cheap yield after every packet


def _apply_updates(updates):
    """Publish one decoder update dict — from a packet, or from `tick()`."""
    # Track which lanes are currently running (consoles only send the flag on
    # transitions), so the debounced board-wipe never clears a live heat.
    for ln in range(1, 13):
        key = f"lane_running{ln}"
        if key in updates:
            (
                state._running_lanes.add
                if updates[key]
                else state._running_lanes.discard
            )(ln)

    if updates.pop("dismiss_overlay", False):
        _auto_dismiss_overlay()

    official = updates.pop("results_official", None)
    new_heat = "event_changed" in updates

    if "event_changed" in updates and state._awaiting_validation:
        # The operator moved on before validating: the heat being left is published
        # as it stood — its last corrections included — before its lanes go.
        state._finish_timer_gen += 1
        _confirm_results(state._last_results_snapshot, "next heat before validation")

    if "event_changed" in updates:
        ev, ht = updates.pop("event_changed")
        print(f"[event] Event {ev} Heat {ht}", flush=True)
        _on_event_changed(updates, ev, ht)

    if updates.pop("scratch_changed", False):
        _on_scratch_changed(updates)

    _add_lane_deltas(updates)
    _add_split_places(updates, new_heat)
    state.update.update(updates)

    _emit_scoreboard_update()
    _on_race_state_changed(state._decoder.race_finished(), updates)

    if state._awaiting_validation and any(
        k.startswith(("lane_time", "lane_place")) for k in updates
    ):
        # A correction while the heat waits: the published results must carry it.
        state._last_results_snapshot = _build_results_snapshot()

    if official and state._results_prev_race_finished:
        snap = _build_results_snapshot()
        # Waiting, or already published by the fallback and changed since: either
        # way the console's word is the final one.
        if state._awaiting_validation or snap != state._last_results_snapshot:
            state._finish_timer_gen += 1
            _confirm_results(snap, "validated by the console")


def _tick():
    """Give the decoder its idle turn (`ConsoleDecoder.tick`), on its own thread."""
    try:
        updates = state._decoder.tick()
        if updates:
            _apply_updates(updates)
    except Exception:
        traceback.print_exc()


# ── Session playback ───────────────────────────────────────────────────────────


def _record_raw_byte(c):
    """Append one byte to a `.raw` recording, exactly as it came off the wire.

    Taken in the read loop, ahead of `_ingest_byte`: a `.raw` is for a console the
    decoder does not know yet, whose packet boundaries it would only guess at.
    Sixteen bytes a line, lower-case hex, the way `cap-to-raw.py` writes them.
    """
    handle = state._record_handle
    if handle is None or not state._record_raw:
        return
    n = state._record_raw_count
    # ValueError: closed under us by /test_record_stop, so the recording is over.
    with contextlib.suppress(ValueError):
        if n:
            handle.write("\n" if n % 16 == 0 else " ")
        handle.write(f"{c:02x}")
    state._record_raw_count = n + 1


def _record_raw_boundary():
    """End a datagram in a `.raw` recording with a blank line.

    For a console that broadcasts (`transport = "udp"`), where a datagram is a unit
    the bytes alone do not show. Nothing for a stream, nor before the first byte
    or twice in a row. Older `.raw` files have no blank lines, and the player
    treats one as "flush the packet here" — see `_play_recording`.
    """
    handle = state._record_handle
    if handle is None or not state._record_raw or not state._record_raw_count:
        return
    with contextlib.suppress(ValueError):  # closed by /test_record_stop
        handle.write("\n\n")
    state._record_raw_count = 0


def _ingest_byte(c, buf):
    """Append byte to packet buffer, flushing at packet boundaries. Returns updated buffer.

    0x00 is a byte like any other: the CTS Gen7 cipher puts it on the wire, and
    dropping one desynchronises the remap and fails every checksum after it.
    """
    if state._decoder.is_packet_start(c, buf) or (
        len(buf) >= state._decoder.max_packet_bytes
    ):
        if buf:
            _handle_packet(buf)
        buf = []
    buf.append(c)
    return buf


_IDLE_STEP = 0.01  # seconds — how often a quiet wire gives the decoder a turn
_STALLED_STEPS = 100  # turns on a wall clock that has stopped, before giving up


class _ReplayClock:
    """A recording's own time while it plays: its timestamps, at the Test tab's speed.

    The player waits on it for each packet, and the decoder keeps time on it
    (`ConsoleDecoder.clock`): an OSM6 decoder runs its race clock and split holds
    off it, so at 10x they keep the pace the touches come at. A change of speed
    carries on from where the recording is, rather than jumping.
    """

    def __init__(self, at):
        self._at = at  # the recording's time at `_wall`
        self._wall = time.monotonic()
        self.speed = state.in_speed

    def __call__(self):
        wall = time.monotonic()
        if state.in_speed != self.speed:
            self._at += self.speed * (wall - self._wall)
            self._wall, self.speed = wall, state.in_speed
        return self._at + self.speed * (wall - self._wall)


def _replay_wait(until, clock, my_gen):
    """Wait for *clock* to reach *until*, the way a quiet wire is waited out live.

    The live read loops give the decoder its idle turn (`_tick`) every 10 ms the
    wire is silent. A replay used to sleep through the same silence in one piece,
    and a decoder that keeps time itself — an OSM6 console sends no clock, so its
    decoder runs the race clock and ends each split hold — stood still until the
    next packet. *clock* is the recording's (`_ReplayClock`), whose speed is read
    at every step, so a new speed takes effect mid-gap; or the wall's
    (`time.monotonic`), for a `.raw`'s pacing. Cut short when the worker is
    superseded, or when the wall clock stops, so a stalled clock cannot hold the
    worker here.
    """
    stalled, last = 0, time.monotonic()
    while state._worker_gen == my_gen:
        left = until - clock()
        if left <= 0:
            return
        _drain_cmds()
        _tick()
        time.sleep(min(left / getattr(clock, "speed", 1.0), _IDLE_STEP))
        now = time.monotonic()
        stalled = stalled + 1 if now <= last else 0
        if stalled >= _STALLED_STEPS:
            return
        last = now


def _play_recording(session_file, my_gen):
    """Play a timestamped or looping .serial/.raw session file."""
    with open(session_file, encoding="utf-8") as f:
        text = f.read()
    has_timestamps = bool(re.search(r"\[[0-9.]+\]", text))
    # The recording's time, from its first timestamp on. The decoder keeps time on
    # it while the recording plays; that decoder can be the live console's own (see
    # `use_replay_decoder`), so it gets the wall clock back after.
    clock = None
    decoder = state._decoder
    delay = 0.0

    try:
        while state._worker_gen == my_gen:
            buf = []
            # A blank line in a `.raw` is the end of a datagram (`_record_raw_boundary`).
            for d in re.finditer(
                r"\[([0-9.]+)\]\s*|(\n[ \t]*\n)|([0-9a-fA-F]{2})", text
            ):
                if state._worker_gen != my_gen:
                    break
                if d.group(1):
                    ts = float(d.group(1))
                    # Dispatch the line just read before pacing to this one. A
                    # `.serial` line is exactly one packet, so it is complete the
                    # moment the next timestamp appears — and this runs *before* the
                    # wait below, so it lands at its own timestamp rather than this one.
                    #
                    # `_ingest_byte` alone cannot do it: a packet is flushed there by
                    # the arrival of the *next* packet's first byte, which is fine on
                    # a live wire where the next byte is milliseconds away and wrong
                    # on a recording, where it can be the whole gap. The event
                    # announcement sits at the top of every file with nothing after it
                    # until the race starts, so the board showed no event and no names
                    # until the first lane went active — eleven seconds of blank start
                    # list.
                    if buf:
                        _handle_packet(buf)
                        buf = []
                    if clock is None:
                        clock = _ReplayClock(ts)
                        decoder.clock = clock
                    else:
                        _replay_wait(ts, clock, my_gen)
                    continue
                if d.group(2):
                    # End of a recorded datagram: its packet is complete.
                    if buf:
                        _handle_packet(buf)
                        buf = []
                    continue
                buf = _ingest_byte(int(d.group(3), 16), buf)
                # Byte-rate pacing is for a `.raw`, which has no time of its own. On
                # a `.serial` the timestamps already did it: pacing it a second time
                # here made a console clock sent every 0.1s arrive late, then two at
                # once, and the board re-based backwards on each late frame.
                if has_timestamps:
                    continue
                if delay > 0.1:
                    delay = 0
                    _replay_wait(time.monotonic() + 0.1, time.monotonic, my_gen)
                else:
                    delay += 1 / 720.0
            # The last packet of the file has no successor to flush it either.
            if buf and state._worker_gen == my_gen:
                _handle_packet(buf)
            if has_timestamps:
                break
    finally:
        if clock is not None and decoder.clock is clock:
            del decoder.clock


def _run_test_session(session_file, my_gen):
    """Play a recorded session file, then emit cleanup events if it finishes naturally."""
    _play_recording(session_file, my_gen)

    if state._worker_gen != my_gen:  # superseded — the new worker owns cleanup
        return
    state._test_session = None
    end_test_session()


def _set_serial_status(st, msg=""):
    state._serial_status = {"state": st, "msg": msg}
    bus.emit("/settings", "serial_log", {"state": st, "msg": msg})


def _run_manual(my_gen):
    """No wire to read — the operator is the console (see /manual).

    The loop exists only to *own the decoder*. Every heat change arrives as a command
    on `state._worker_cmds` and has to run on this thread, the decoder's sole owner,
    exactly the way `adjust_splits` and the debounced board reset already do under a
    live console. With no worker running there would be nobody to drain that queue,
    and the buttons on /manual would do nothing at all.
    """
    _set_serial_status("manual", "Manual console — nothing is wired to this server")
    while state._worker_gen == my_gen:
        _drain_cmds()
        time.sleep(0.05)
    _set_serial_status("idle", "")


def _crashed(e):
    """Log the traceback of a read-loop error that is not the link's own.

    A port or socket error (`OSError`, which `SerialException` is) is the cable or
    the network and says enough in one line. Anything else is a bug — a decoder's
    `is_packet_start`, say — and the read loops retry it like a dropped link rather
    than let the worker thread die: nothing would start another while the kiosk
    stays connected, and the board would stay frozen on the last packet.
    """
    if not isinstance(e, OSError):
        traceback.print_exception(e)


def _run_live_serial(my_gen):
    """Read from the configured serial port until superseded, retrying on error."""
    port = state.settings["serial_port"]

    while state._worker_gen == my_gen:
        cfg = state._decoder.serial_config
        _PARITY = {
            "N": serial.PARITY_NONE,
            "E": serial.PARITY_EVEN,
            "O": serial.PARITY_ODD,
        }
        _STOPBITS = {1: serial.STOPBITS_ONE, 2: serial.STOPBITS_TWO}
        parity_label = f"{cfg.bytesize}-{cfg.parity}-{cfg.stopbits}"
        _set_serial_status("opening", f"Opening {port} ({cfg.baud} {parity_label})…")
        try:
            # ── Open port ─────────────────────────────────────────────────────
            with serial.Serial(
                port,
                cfg.baud,
                bytesize=cfg.bytesize,
                parity=_PARITY.get(cfg.parity, serial.PARITY_EVEN),
                stopbits=_STOPBITS.get(cfg.stopbits, serial.STOPBITS_ONE),
                timeout=0,
            ) as f:
                # ── Initialization ────────────────────────────────────────────
                init = state._decoder.post_open_bytes
                if init:
                    f.write(init)

                # ── Read loop ──────────────────────────────────────────────────
                _set_serial_status("open", f"Connected: {port}")
                buf = []
                last_byte_time = time.time()
                while state._worker_gen == my_gen:
                    c = f.read(1)
                    if c:
                        _record_raw_byte(c[0])
                        # Accumulate bytes; _ingest_byte flushes completed packets.
                        buf = _ingest_byte(c[0], buf)
                        last_byte_time = time.time()
                    else:
                        # No data — flush any partial packet after 50 ms of silence,
                        # then yield to the event loop before polling again.
                        if buf and (time.time() - last_byte_time) >= 0.05:
                            _handle_packet(buf)
                            buf = []
                        _drain_cmds()  # process queued commands while idle
                        _tick()
                        time.sleep(0.01)

        except Exception as e:
            # ── Error: wait 5 s then retry unless the worker was stopped ──────
            # Anything, not only the port's own errors: nothing restarts a worker
            # that dies here while the kiosk stays connected, so the board would
            # freeze for the rest of the meet (see `_crashed`).
            err = str(e) or type(e).__name__
            _crashed(e)
            print(f"Serial port error: {err}")
            _set_serial_status("error", err)
            for _ in range(50):
                if state._worker_gen != my_gen:
                    break
                time.sleep(0.1)
            continue  # retry the outer while loop (re-open the port)

    # ── Worker stopped cleanly ─────────────────────────────────────────────────
    _set_serial_status("idle", "")


def _run_live_tcp(my_gen):
    """Read a console that serves its data over TCP (see `ConsoleDecoder.transport`).

    The same byte pipeline as a serial port — `_ingest_byte`, `post_open_bytes`,
    `_tick` — over a socket to `state._decoder.tcp_endpoint`, retrying every 5 s.
    """
    while state._worker_gen == my_gen:
        host, port = state._decoder.tcp_endpoint
        if not host:
            _set_serial_status("error", "No host set for this console")
            for _ in range(10):
                if state._worker_gen != my_gen:
                    break
                time.sleep(0.1)
            continue
        _set_serial_status("opening", f"Connecting to {host}:{port}…")
        try:
            with socket.create_connection((host, port), timeout=5) as sock:
                sock.settimeout(0.01)
                init = state._decoder.post_open_bytes
                if init:
                    sock.sendall(init)
                _set_serial_status("open", f"Connected: {host}:{port}")
                buf = []
                last_byte_time = time.time()
                while state._worker_gen == my_gen:
                    try:
                        chunk = sock.recv(4096)
                    except TimeoutError:
                        chunk = None
                    if chunk == b"":
                        raise OSError("connection closed by the console")
                    if chunk:
                        for c in chunk:
                            _record_raw_byte(c)
                            buf = _ingest_byte(c, buf)
                        last_byte_time = time.time()
                    else:
                        if buf and (time.time() - last_byte_time) >= 0.05:
                            _handle_packet(buf)
                            buf = []
                        _drain_cmds()
                        _tick()
        except Exception as e:  # anything: see `_run_live_serial`
            err = str(e) or type(e).__name__
            _crashed(e)
            print(f"Console connection error: {err}")
            _set_serial_status("error", err)
            for _ in range(50):
                if state._worker_gen != my_gen:
                    break
                time.sleep(0.1)
            continue

    _set_serial_status("idle", "")


# The Pi's wired port, as NetworkManager's `splouch-eth` profile names it.
# The wired ports a console can be on: the Pi's own, and a USB adapter, which
# Raspberry Pi OS names eth1. Settings → Network picks one (`console_iface`), for a
# console network that is separate from the venue's.
WIRED_IFACES = ("eth0", "eth1")


def _udp_iface():
    iface = state.settings.get("console_iface") or "eth0"
    return iface if iface in WIRED_IFACES else "eth0"


def _eth_listen_addresses(iface=None):
    """The addresses a console on the wired network reaches this Pi at.

    The Pi's own address on the console's port, its subnet's broadcast and the limited
    broadcast (255.255.255.255) — a socket bound to the Pi's address alone never
    sees a broadcast, and one bound to all interfaces also hears Wi-Fi and the
    Cloud relay. Empty when the port has no IPv4 address.
    """
    try:
        r = subprocess.run(
            ["ip", "-j", "-4", "addr", "show", "dev", iface or _udp_iface()],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        info = json.loads(r.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    for link in info:
        for a in link.get("addr_info", []):
            if a.get("family") == "inet" and a.get("local"):
                net = ipaddress.IPv4Interface(f"{a['local']}/{a.get('prefixlen', 32)}")
                addrs = [str(net.ip), str(net.network.broadcast_address)]
                return list(dict.fromkeys([*addrs, "255.255.255.255"]))
    return []


def _udp_socket(addr, port, iface):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with contextlib.suppress(AttributeError, OSError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        # Linux only, and only with CAP_NET_RAW: keeps the limited broadcast to
        # the wired port. Without it the socket still binds, just less narrowly.
        with contextlib.suppress(AttributeError, OSError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode())
        sock.bind((addr, port))
    except OSError:
        sock.close()
        raise
    return sock


def _run_live_udp(my_gen):
    """Listen for a console that broadcasts its data as UDP datagrams.

    One socket per address in `_eth_listen_addresses`, so only the wired network
    reaches the board. Each datagram goes through the same byte pipeline as a
    serial port and is flushed at its end — a datagram carries whole frames.
    Rebinds when the wired address changes; retries every 5 s when it has none
    or a port cannot be bound.
    """
    while state._worker_gen == my_gen:
        port = state._decoder.udp_port
        _set_serial_status("opening", f"Listening on UDP port {port}…")
        try:
            iface = _udp_iface()
            addrs = _eth_listen_addresses(iface)
            if not addrs:
                raise OSError(f"no IPv4 address on {iface}")
            with contextlib.ExitStack() as stack:
                socks = [
                    stack.enter_context(_udp_socket(a, port, iface)) for a in addrs
                ]
                _set_serial_status(
                    "open", f"Listening: UDP port {port} on {iface} ({addrs[0]})"
                )
                next_check = time.time() + 5
                while state._worker_gen == my_gen:
                    ready, _, _ = select.select(socks, [], [], 0.01)
                    for sock in ready:
                        data, src = sock.recvfrom(65535)
                        if not data:
                            continue
                        state._udp_source = {"address": src[0], "at": time.time()}
                        buf = []
                        for c in data:
                            _record_raw_byte(c)
                            buf = _ingest_byte(c, buf)
                        if buf:
                            _handle_packet(buf)
                        _record_raw_boundary()
                    if not ready:
                        _drain_cmds()
                        _tick()
                    if time.time() >= next_check:
                        next_check = time.time() + 5
                        if (
                            _udp_iface() != iface
                            or _eth_listen_addresses(iface) != addrs
                        ):
                            break  # other port, or readdressed: rebind
        except Exception as e:  # anything: see `_run_live_serial`
            err = str(e) or type(e).__name__
            _crashed(e)
            print(f"Console UDP error: {err}")
            _set_serial_status("error", err)
            for _ in range(50):
                if state._worker_gen != my_gen:
                    break
                time.sleep(0.1)
            continue

    _set_serial_status("idle", "")


# ── Worker lifecycle ───────────────────────────────────────────────────────────


def main_thread_worker():
    state._running_lanes.clear()  # fresh worker — no lanes carried over
    while not state._worker_cmds.empty():  # drop stale commands from a prior session
        try:
            state._worker_cmds.get_nowait()
        except queue.Empty:
            break
    my_gen = state._worker_gen
    try:
        if state._test_session:
            # First, deliberately: a replay still plays under a manual console, so an
            # operator can try a recording without changing the console back.
            _run_test_session(state._test_session, my_gen)
        elif not state._decoder.requires_serial:
            # Asks the decoder, never `settings['console_type'] == 'manual'` — a
            # local-only plugin in ~/SplouchData/console_decoders/ can declare itself
            # portless and get the same treatment for free.
            _run_manual(my_gen)
        elif getattr(state._decoder, "transport", "serial") == "tcp":
            _run_live_tcp(my_gen)
        elif getattr(state._decoder, "transport", "serial") == "udp":
            _run_live_udp(my_gen)
        else:
            _run_live_serial(my_gen)
    finally:
        if state._worker_gen == my_gen:
            state.main_thread = None


def _restart_worker(session_path=None):
    state._test_session = session_path
    state._worker_gen += 1  # supersede the current worker (see state._worker_gen)
    time.sleep(0.3)
    state.main_thread = bus.run_bg(main_thread_worker)
