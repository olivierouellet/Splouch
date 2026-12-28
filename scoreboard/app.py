"""Application entry point — wires the server link to the board window.

Startup order is deliberate: the window opens *before* the server is reachable.
At a meet the TV Pi and the server Pi power up together, and the kiosk usually
wins — it has no service to start. So the board draws immediately with fallback
theming and a status message, then adopts the real config once ``GET /config``
answers.

That only holds because **nothing blocking runs on the GUI thread**. Both server
calls are asynchronous: ``ConfigLoader`` fetches ``/config`` in a worker thread,
``ServerLink`` runs the WebSocket in another. An inline ``fetch_config()`` here
would defeat the whole design — a server that is reachable but not yet answering
blocks for the full timeout, and before the first paint that means a blank TV,
not merely a stale one.
"""

import argparse
import os
import sys
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from .board import BoardWindow
from .cache import load_cached_config, save_cached_config
from .client import ConfigLoader, ScheduleLoader, ServerLink
from .fonts import load_app_fonts
from .schedule import upcoming
from .theme import Config
from .updater import Updater
from .version import registration, warm_cache

DEFAULT_SERVER = os.environ.get("SPLOUCH_SERVER", "http://splouch.local")

# Re-fetch /config this often after a failure, until it succeeds.
_CONFIG_RETRY_MS = 5000

# How often to refresh the "waiting" line's elapsed count.
_WAIT_TICK_MS = 1000

# How long a dropped link has to stay dropped before the board says anything.
# Reconnects are usually quicker than this — a switch renegotiating, the server
# restarting after an update — and flashing a warning across the board for two
# seconds is worse than the two seconds. The browser hedges the same way with
# `LEAVE_RESULTS_DEBOUNCE` in live.html.
#
# Nothing is being hidden by waiting: the clock freezes the moment the link goes,
# so the board stops inventing a race time whether or not the badge is up yet.
_DROP_GRACE_MS = 4000

# Longest an `identify` may keep the clock green. The server asks for 10 s; this
# only stops a malformed frame from leaving a TV green for the rest of the meet.
_IDENTIFY_MAX_S = 60


def _canvas_of(raw) -> tuple[int, int, int, int] | None:
    """`display_view` → `canvas` as (x, y, width, height), or None for the whole
    screen: absent, null, or anything that is not four whole numbers with a size."""
    if not isinstance(raw, dict):
        return None
    try:
        x, y, width, height = (int(raw[key]) for key in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return None
    if min(x, y) < 0 or min(width, height) < 1:
        return None
    return x, y, width, height


def _host_of(url: str) -> str:
    """`http://splouch.local` -> `splouch.local` — the scheme is noise on a TV."""
    return url.split("://", 1)[-1].rstrip("/")


def _elapsed(seconds: float) -> str:
    """`47 s`, then `3 min 05 s`. The only thing on screen that tells an operator
    the display is still trying rather than hung."""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    return f"{seconds // 60} min {seconds % 60:02d} s"


class ScoreboardApp:
    """Owns the window, the link, and the config-refresh policy."""

    def __init__(self, server: str, fullscreen: bool = True):
        self.server = server
        # Start from the last config the server gave us. The board then comes up
        # already themed and in the right language instead of showing an English
        # fallback for however long the server takes to boot.
        self.config = Config(load_cached_config() or {})
        self.window = BoardWindow(self.config)
        self.link = ServerLink(server, register=registration)
        self._have_config = False

        self.link.frame.connect(self._on_frame)
        self.link.connected.connect(self._on_connected)

        # Which view Settings → Displays → TVs has this TV on. Live until the server
        # says otherwise — it does on every connect — and not remembered across a
        # restart: with no server there is nothing to show in any view.
        self.view = "live"
        # This TV's results order, from the same frame; the lane order lives on
        # the window.
        self.sort = "lane"
        # False while the server says this TV's view has nothing to feed it (Next
        # heat with no meet file): the TV shows why, clock red, until it does.
        self.ready = True
        # The second link the results view opens on `/ws/results`, and the last
        # snapshot it brought, for a window rebuilt on a lane-count change.
        self.results_link: ServerLink | None = None
        self._last_results: dict | None = None
        self._last_next: dict | None = None
        # The Schedule view's whole start list, fetched again on every
        # `next_heats` — see _on_results_frame.
        self._schedule_heats: list | None = None
        self.schedule_loader = ScheduleLoader(server)
        self.schedule_loader.loaded.connect(self._on_schedule_loaded)

        self._waiting_since = time.monotonic()
        self._waiting_key = "waiting_server"
        # Never reached the server at all, as opposed to having lost it. The two
        # want completely different treatment — see _on_connected.
        self._ever_connected = False
        self._show(self.window, fullscreen)

        # Holds the link-lost badge back until a drop looks real rather than
        # momentary. Single-shot: `_on_connected` cancels it on reconnect.
        self._drop_timer = QTimer()
        self._drop_timer.setSingleShot(True)
        self._drop_timer.setInterval(_DROP_GRACE_MS)
        self._drop_timer.timeout.connect(self._announce_drop)

        # Ticks the elapsed count on the waiting screen. Without it the TV looks
        # identical whether the app is retrying or has hung, which is exactly the
        # ambiguity a black screen creates at a meet.
        self._wait_timer = QTimer()
        self._wait_timer.setInterval(_WAIT_TICK_MS)
        self._wait_timer.timeout.connect(self._tick_waiting)
        self._start_waiting("waiting_server")

        # Ends an `identify` on the TV's own clock, so a TV whose link drops
        # mid-identify still goes back to normal on time.
        self._identify_timer = QTimer()
        self._identify_timer.setSingleShot(True)
        self._identify_timer.timeout.connect(lambda: self.window.set_identify(False))

        # Self-update, triggered by the server (see scoreboard/updater.py).
        self.updater = Updater()
        self.updater.line.connect(self._on_update_line)
        self.updater.done.connect(self._on_update_done)
        self.window.update_requested.connect(self._on_menu_update)
        self._read_own_version()

        self.config_loader = ConfigLoader(server)
        self.config_loader.loaded.connect(self._on_config)
        self.config_loader.failed.connect(self._on_config_failed)

        self._config_timer = QTimer()
        self._config_timer.setInterval(_CONFIG_RETRY_MS)
        self._config_timer.timeout.connect(self.config_loader.request)
        self.config_loader.request()
        self.link.start()

    @staticmethod
    def _read_own_version():
        """Learn this checkout's git ref for the operator menu, off the GUI thread.

        `describe()` shells out to git three times, up to eight seconds each on a
        cold SD card. Inline, that is the one thing this file exists to avoid: it
        would run before the first paint and leave the TV blank for the duration.

        Not taken from the `register` payload, which is the same value — that is
        only computed once the server answers, and the menu matters most when it
        never does.

        The thread is handed a bare module function and captures nothing: a worker
        holding the last reference to a Qt object frees it on the worker's thread
        when it ends, and `~QWidget` off the GUI thread is a crash, not a warning.
        The result is read back through `version.cached_version()`.
        """
        threading.Thread(target=warm_cache, daemon=True).start()

    @staticmethod
    def _show(window, fullscreen: bool):
        """Show *window*, sizing it first so F11/Esc has a sane windowed size.

        ``showNormal()`` restores the geometry the window had before it went
        fullscreen — with no prior resize that is a useless 100px box, so set one
        even on the kiosk path where it is never seen directly.
        """
        window.resize(1280, 720)
        window.set_fullscreen(fullscreen)
        if not fullscreen:
            window.show()

    # ── Waiting screen ─────────────────────────────────────────────────────────

    def _tick_waiting(self):
        """Refresh whichever indicator is up with a fresh elapsed count.

        Reads the strings from the *current* config every tick rather than caching
        the rendered text, so a config arriving mid-wait switches the language on
        screen immediately.

        One timer drives both indicators: the full-screen message on a cold boot, and
        the badge once a mid-meet drop has outlasted its grace period.
        """
        if self.window.link_lost:
            self.window.set_link_lost(True, self._drop_text())
            return
        strings = self.config.strings
        self.window.set_status(
            strings.get(self._waiting_key, self._waiting_key),
            f"{_host_of(self.server)} · {strings.get('retrying', 'retrying')} · "
            f"{_elapsed(time.monotonic() - self._waiting_since)}",
        )

    def _start_waiting(self, key: str):
        self._waiting_key = key
        self._waiting_since = time.monotonic()
        self._tick_waiting()
        self._wait_timer.start()

    def _stop_waiting(self):
        self._wait_timer.stop()
        self.window.set_status("")

    @property
    def _waiting(self) -> bool:
        return self._wait_timer.isActive()

    # ── Config ─────────────────────────────────────────────────────────────────

    def _on_config_failed(self, reason: str):
        """A /config fetch failed — keep retrying until the server appears.

        Only noisy about it before the first success; after that the board already
        has usable config and a failed refresh is not worth a log line per retry.
        """
        if not self._have_config:
            print(f"[scoreboard] config fetch failed ({reason}) — retrying", flush=True)
            self._config_timer.start()

    def _on_config(self, raw: dict):
        """Apply a freshly fetched config.

        A lane-count change alters the number of rows, which means rebuilding the
        window rather than restyling it — so it is handled separately from a
        pure theme change.
        """
        self._config_timer.stop()
        self._have_config = True
        save_cached_config(raw)
        new_config = Config(raw)

        if (new_config.num_lanes, new_config.first_lane) != (
            self.config.num_lanes,
            self.config.first_lane,
        ):
            was_full = self.window.isFullScreen()
            snapshot = dict(self.window.snapshot)
            status = self.window.status_text()
            detail = self.window.status_detail.text()

            # Build and show the replacement BEFORE closing the old window.
            # Closing the only visible window emits QApplication::lastWindowClosed,
            # which quits the app under the default quitOnLastWindowClosed — and
            # because that is a *clean* exit (status 0), start-scoreboard.sh would
            # treat it as a deliberate quit and not restart. Overlapping the two
            # windows keeps the count above zero and the signal unfired.
            old_window = self.window
            self.window = BoardWindow(new_config)
            # Carry the things that belong to the display rather than to the old
            # widget: its git ref, and the menu's way of asking for an update. The
            # signal was connected to the window we are about to throw away, so
            # without this F1 → Update silently does nothing after a lane-count
            # change — the one path with no error to show for it.
            self.window.own_version = old_window.own_version
            self.window.update_requested.connect(self._on_menu_update)
            self.window.snapshot.update(snapshot)
            self.window.refresh()
            self.window.set_lane_direction(old_window.lane_direction)
            self.window.set_event_name_style(old_window.event_name_style)
            self.window.set_canvas(old_window.canvas)
            self.window.set_alternate(old_window.alternate)
            self.window.set_pixel_face(old_window.cfg.pixel_face)
            self.window.set_name_style(old_window.name_style)
            self.window.set_lane_times("splits" if old_window.splits else "running")
            self.window.set_split_places("on" if old_window.split_places else "off")
            if self.view != "live":
                self.window.set_view_mode(self.view)
                if self.view == "results" and self._last_results:
                    self.window.show_results(self._last_results, self.sort)
                if self.view == "next" and self._last_next:
                    self.window.show_next(self._last_next)
                if self.view == "schedule":
                    self._paint_schedule()
            self.window.set_alert(not self.ready)
            if not self.ready:
                self._show_not_ready()
            self.window.set_status(status, detail)
            self._show(self.window, was_full)
            old_window.close()
            old_window.deleteLater()
        else:
            self.window.set_config(new_config)

        # After any rebuild, so the surviving window is the one that gets it.
        self.window.splash.apply_config(new_config, self.server)

        self.config = new_config
        # A language change lands here too — repaint the waiting screen so it
        # switches immediately instead of at the next tick.
        if self._waiting:
            self._tick_waiting()

    # ── Self-update ────────────────────────────────────────────────────────────

    def _on_update(self, data):
        """Server asked us to move to its ref.

        Refused mid-race: a successful update restarts the app, and a black TV
        while somebody is swimming is worse than being a version behind.
        """
        target = (data or {}).get("target", "")
        if not target:
            self.link.send(
                "update_log",
                {"text": "No target ref given.", "error": True, "done": False},
            )
            return
        if self.window.any_lane_running:
            self.link.send(
                "update_log",
                {
                    "text": "A race is running — not updating now.",
                    "error": True,
                    "done": False,
                },
            )
            return
        if not self.updater.start(target):
            return  # already updating; ignore the repeat
        self.link.send(
            "update_log",
            {"text": f"Updating to {target}…", "error": False, "done": None},
        )

    def _on_identify(self, data: dict):
        """Settings → Displays → TVs: turn the clock green for a while, or stop."""
        try:
            seconds = float(data.get("seconds", 0))
        except (TypeError, ValueError):
            seconds = 0
        if data.get("active") and seconds > 0:
            self._identify_timer.start(int(min(seconds, _IDENTIFY_MAX_S) * 1000))
            self.window.set_identify(True)
        else:
            self._identify_timer.stop()
            self.window.set_identify(False)

    def _on_menu_update(self, target: str):
        """The operator asked for an update from the menu on the display itself.

        The same `Updater`, deliberately: `start()` refuses while one is already
        running, so the menu and the server's button cannot start two at once —
        whichever gets there first wins and the other is a no-op. The board has
        already refused a running race and a missing target before emitting.
        """
        if not self.updater.start(target):
            return
        print(f"[scoreboard] update requested at the display → {target}", flush=True)
        # Told to the server too, so Settings → Network shows this display updating
        # even though nobody pressed the button there.
        self.link.send(
            "update_log",
            {"text": f"Updating to {target}…", "error": False, "done": None},
        )

    def _on_update_line(self, text: str, error: bool):
        print(f"[scoreboard] update: {text}", flush=True)
        self.link.send("update_log", {"text": text, "error": error, "done": None})
        # And on the TV, which is the only progress an operator standing at the
        # display can see — the server's log is on the other Pi.
        self.window.menu.add_output(text)

    def _on_update_done(self, ok: bool):
        self.link.send(
            "update_log",
            {
                "text": "Restarting on the new version."
                if ok
                else "Update failed — still on the old version.",
                "error": not ok,
                "done": ok,
            },
        )
        if not ok:
            # Hand the menu back: the display is still on the old version and the
            # operator needs to read why before deciding what to do about it.
            self.window.menu.set_busy(False)
            self.window.menu.set_note("Update failed — still on the old version.")
            return
        # Exit non-zero so start-scoreboard.sh relaunches us on the new code.
        # Give the frame above a moment to reach the server first, or the operator
        # never learns how it ended.
        QTimer.singleShot(1000, lambda: os._exit(1))

    # ── Splash ─────────────────────────────────────────────────────────────────

    def _dismiss_splash_if_racing(self):
        """A race starting takes the splash down, without the operator acting.

        We tell the server rather than just hiding locally, so the toggle on
        /operator and every browser client agree with the TV. Hiding silently
        would leave the button lit with nothing behind it, and the next press
        would appear to do nothing.
        """
        if not (self.window.splash_visible and self.window.any_lane_running):
            return
        self.window.hide_splash()
        self.link.send("set_overlay", {"active": False})

    # ── Server events (docs/api.md §2 `/ws/scoreboard`) ────────────────────────

    def _on_connected(self, ok: bool):
        """Cold boot and a mid-meet drop are different problems, so they look different.

        * **Never connected.** The board is empty. The full-screen message is right:
          there is nothing to cover, and whoever is setting up needs to know why the
          TV is blank.
        * **Dropped mid-meet.** The board is holding a real start list or a real set
          of results. Covering those is worse than the outage, so it gets a badge —
          and only once the drop has outlasted `_DROP_GRACE_MS`, since most are over
          in a second or two.

        The clock freezes immediately either way. That is not cosmetic: the ticker
        interpolates between console frames, so left running it fabricates a race
        time for as long as the link is down.
        """
        if ok:
            self._ever_connected = True
            self._drop_timer.stop()
            self._stop_waiting()
            self.window.set_link_lost(False)
            # The server's per-connection state (theme, lane count) may have moved
            # while we were away; a reconnect is the cheapest place to resync.
            self.config_loader.request()
            return

        if not self._ever_connected:
            self._start_waiting("waiting_server")
            return
        if self.window.link_lost:
            # Already handling this outage. The receive loop reports a failure on
            # every reconnect attempt — every few seconds — and re-stamping the
            # start time here made the badge's counter restart on each one, so it
            # never showed how long the link had actually been down.
            return
        # Detecting a dead link costs `_STALE` seconds of silence, so by the time we
        # hear about it the outage is already that old. Backdate to when the server
        # actually went quiet: the badge then counts from the truth rather than from
        # whenever the receive loop happened to give up.
        silent = self.link.silent_seconds()
        self._waiting_since = time.monotonic() - silent
        self.window.set_link_lost(True)  # freeze now, announce later

        # And spend only the grace period that is left. A pulled cable has already
        # outlasted it by the time it is noticed, so the badge goes up at once;
        # what the grace still buys is the case detected instantly — the server
        # closing the socket cleanly on a restart, which is usually back in seconds.
        remaining = _DROP_GRACE_MS - int(silent * 1000)
        if remaining > 0:
            self._drop_timer.start(remaining)
        else:
            self._announce_drop()

    def _announce_drop(self):
        """The drop outlasted the grace period — put the badge up."""
        if not self.window.link_lost:
            return  # reconnected while the timer was pending
        self.window.set_link_lost(True, self._drop_text())
        self._wait_timer.start()  # ticks the elapsed count on the badge

    def _drop_text(self) -> str:
        headline = self.config.strings.get("connection_lost", "⚠ CONNECTION LOST")
        return f"{headline} · {_elapsed(time.monotonic() - self._waiting_since)}"

    # ── Views (Settings → Displays → TVs) ──────────────────────────────────────

    def _on_display_view(self, data: dict):
        """The server's word on this TV: its view, lane order, results order,
        event name length and the part of the screen it draws in."""
        self.window.set_canvas(_canvas_of(data.get("canvas")))
        self.window.set_lane_direction(str(data.get("lane_direction", "up")))
        self.window.set_event_name_style(str(data.get("event_name", "short")))
        self.window.set_alternate(data.get("alternate") == "on")
        self.window.set_pixel_face(str(data.get("pixel_font", "")))
        self.window.set_name_style(str(data.get("short_names", "off")))
        self.window.set_lane_times(str(data.get("lane_times", "running")))
        self.window.set_split_places(str(data.get("split_places", "off")))
        sort = "place" if data.get("results_sort") == "place" else "lane"
        resort = sort != self.sort
        self.sort = sort
        was_ready, self.ready = self.ready, bool(data.get("ready", True))
        self._set_view(str(data.get("view", "live")))
        if resort and self.ready and self.view == "results" and self._last_results:
            self.window.show_results(self._last_results, self.sort)
        self.window.set_alert(not self.ready)
        if not self.ready:
            self._show_not_ready()
        elif not was_ready:
            # What feeds the view goes out on the other socket and may well be
            # here already — kept while the notice was up, painted now.
            self._paint_kept()

    def _show_not_ready(self):
        """Say why the view is empty: no timing console for Results, no meet
        file for Next heat. The clock cell is already red (set_alert)."""
        if self.view == "results":
            text = self.config.strings.get("no_console", "No timing console")
        else:
            text = self.config.strings.get("no_meet", "No meet file loaded")
        self.window.show_notice(text)

    def _paint_kept(self):
        if self.view == "results" and self._last_results:
            self.window.show_results(self._last_results, self.sort)
        elif self.view == "next" and self._last_next:
            self.window.show_next(self._last_next)
        elif self.view == "schedule" and self._last_next:
            self._clear_view()
            self._paint_schedule()
            self.schedule_loader.request()  # the list may predate the meet
        else:
            self._clear_view()

    # ── Schedule ───────────────────────────────────────────────────────────────

    def _next_key(self):
        """(event, heat) of the next heat to swim, ``None`` at the end of the meet."""
        heats = (self._last_next or {}).get("heats") or []
        first = heats[0] if heats and isinstance(heats[0], dict) else None
        return (first.get("event"), first.get("heat")) if first else None

    def _on_schedule_loaded(self, heats: list):
        self._schedule_heats = heats
        if self.view == "schedule" and self.ready:
            self._paint_schedule()

    def _paint_schedule(self):
        """From the next heat on. Waits for both halves; an end-of-meet
        `next_heats` is the waiting line whatever the list says. A list that
        does not hold the next heat predates it — the fetch already asked for
        will replace it — so nothing is repainted from it."""
        if self._last_next is None:
            return
        key = self._next_key()
        if key is None:
            self.window.show_schedule([])
            return
        if self._schedule_heats is None:
            return
        heats = upcoming(self._schedule_heats, key)
        if heats:
            self.window.show_schedule(heats)

    def _clear_view(self):
        """Back to the view's waiting line — or its notice, while not ready."""
        self.window.clear_results()
        if not self.ready:
            self._show_not_ready()

    def _set_view(self, view: str):
        """Live, Results or Next heat. Each starts empty: the server follows
        `display_view` with the live board, and `/ws/results` — which carries
        both of the others — opens with its last snapshot and next heats."""
        view = view if view in ("live", "results", "next", "schedule") else "live"
        if view == self.view:
            return
        self.view = view
        self._stop_results_link()
        self.window.set_view_mode(view)
        if view != "live":
            self._start_results_link()

    def _start_results_link(self):
        link = ServerLink(self.server, path="/ws/results")
        link.frame.connect(self._on_results_frame)
        link.connected.connect(self._on_results_connected)
        self.results_link = link
        link.start()

    def _stop_results_link(self):
        """Stop the link and cut it off first, so a frame already queued from its
        thread cannot paint over the view that replaced it."""
        link, self.results_link = self.results_link, None
        self._last_results = self._last_next = None
        self._schedule_heats = None
        if link is None:
            return
        link.frame.disconnect(self._on_results_frame)
        link.connected.disconnect(self._on_results_connected)
        link.stop()

    def _on_results_frame(self, event: str, data):
        if self.view == "schedule":
            # Every heat change and every meet change sends one: the next heat
            # moves, or the start list itself may have.
            if event == "next_heats" and isinstance(data, dict):
                self._last_next = data
                if self._next_key() is not None:
                    self.schedule_loader.request()
                if self.ready:
                    self._paint_schedule()
            return
        if self.view == "next":
            if event == "next_heats" and isinstance(data, dict):
                self._last_next = data
                if self.ready:
                    self.window.show_next(data)
            return
        if event == "results_snapshot" and isinstance(data, dict):
            if data.get("lanes"):
                self._last_results = data
            if self.ready:
                self.window.show_results(data, self.sort)
        elif event == "meet_live" and not (data or {}).get("live"):
            # Nothing feeds the results any more: back to the waiting line rather
            # than holding times that now read as current (docs/app.md `R-02`).
            self._last_results = None
            self._clear_view()

    def _on_results_connected(self, ok: bool):
        if not ok:
            self._last_results = self._last_next = None
            self._clear_view()

    def _on_frame(self, event: str, data):
        if event == "display_view":
            self._on_display_view(data or {})
            return
        if self.view != "live" and event in (
            "update_scoreboard",
            "race_finished",
            "columns_state",
        ):
            return  # the live board's; this TV is showing something else
        if self.view in ("next", "schedule") and event in ("reset", "test_mode"):
            # The heat to come does not go stale with the board: a test's start
            # lists, in or out, bring a fresh `next_heats` of their own. Only the
            # badge follows.
            if event == "test_mode":
                self.window.set_test_mode(bool((data or {}).get("active")))
            return
        if event == "update_scoreboard":
            self.window.apply_update(data or {})
            self._dismiss_splash_if_racing()
        elif event == "reload":
            # Settings or theme changed — re-fetch config and redraw.
            self.config_loader.request()
        elif event == "reset":
            # The board is stale and the server knows it — a test session just
            # ended and the real meet is back. Separate from `test_mode`, which
            # only means the badge goes up or down.
            if self.view == "results":
                self._clear_view()
            else:
                self.window.reset()
        elif event == "test_mode":
            active = bool((data or {}).get("active"))
            # Wipe the board before the badge goes up, as `live.html` does
            # (`reset_state(); mode_to_intro()`). A recording replays the same
            # event and heat every run, so on a re-run the heat key never changes
            # and nothing else would clear the previous run: its times, places and
            # podium tints would sit under the new start list with the badge on
            # top saying the whole thing is a test.
            if active:
                self.window.reset()
                if self.view != "live":
                    self._clear_view()
            self.window.set_test_mode(active)
        elif event == "display_overlay":
            # The carousel button on /operator. Shows the splash over the board.
            if (data or {}).get("active"):
                self.window.show_splash()
            else:
                self.window.hide_splash()
        elif event == "race_finished":
            # Results are confirmed. Belt-and-braces: the console normally clears
            # every `lane_running` flag first, but if a frame were missed the
            # ticker would keep counting up over the final times.
            self.window.stop_clock()
            # And the same backstop for the podium, which the browser also reveals
            # from this event. It is a no-op once the reveal has already run. It is
            # also the end of a validation wait: the places are final now.
            self.window.results_pending = False
            self.window.highlight_podium()
        elif event == "update":
            self._on_update(data)
        elif event == "identify":
            self._on_identify(data or {})
        elif event == "columns_state":
            # The operator's manual toggle on /operator, same mechanism as the
            # automatic reveal at race start.
            self.window.set_columns_visible(not (data or {}).get("hidden", False))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="scoreboard", description="Splouch Qt scoreboard (TV display)"
    )
    parser.add_argument(
        "--server",
        default=DEFAULT_SERVER,
        help=f"Splouch server base URL (default: {DEFAULT_SERVER})",
    )
    parser.add_argument(
        "--windowed",
        action="store_true",
        help="run in a window instead of fullscreen (development)",
    )
    args = parser.parse_args(argv)

    # Crisp text on a 4K TV: scale by the display's real DPI rather than
    # rendering at 1080p and upscaling, which is what the browser kiosk did.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)

    qt_app = QApplication(sys.argv[:1])
    qt_app.setApplicationName("Splouch Scoreboard")
    load_app_fonts()  # needs the QApplication — Qt has no font database before it

    app = ScoreboardApp(args.server, fullscreen=not args.windowed)
    try:
        return qt_app.exec()
    finally:
        app.link.stop()
        app._stop_results_link()
