"""Theme + config helpers.

``GET /config`` returns exactly what ``web._globals()`` injects into the browser
templates, so the Qt display themes itself from the same settings the operator
edits in the admin UI — no second source of truth.

The defaults here are a *fallback only*, for the seconds between kiosk boot and
the server answering. They intentionally duplicate ``state.DEFAULT_THEME_*``
rather than importing it: the display is a remote client of the API, not a
sibling of the server package.
"""

from .fonts import resolve_family

DEFAULT_COLORS = {
    "bg": "#0d0d0d",
    "header_bg": "#1a1a1a",
    "header_border": "#2e2e2e",
    # The accent blue: the EV/HT words and the wall clock. Mirrors `header_label`
    # in `shared/py/splouch_i18n.py` — this file is the fallback for the seconds
    # before `/config` answers, so the two must agree or the board changes colour
    # on boot.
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
    "schedule_event": "#3b9eff",
    "schedule_time": "#FFD700",
    "schedule_name": "#e0e0e0",
    "schedule_club": "#666666",
    "schedule_seed": "#e0e0e0",
}

DEFAULT_FONTS = {
    "family": "Overpass Mono",
    "digits": "DSEG7Classic",
    "timing": "Overpass Mono",
}

# Until the server answers. Short, as the server resolves them for the TV board: its
# EVENT / HEAT words sit inline beside their number (`EV 12`), and there is no long
# style on a TV any more (server `state.load_locale`).
DEFAULT_LABELS = {
    "event": "EV",
    "heat": "HT",
    "lane": "LN",
    "place": "PL",
    "time": "TIME",
    "name": "NAME",
    "club": "CLUB",
    "delta": "DELTA",
    "chrono": "CHRONO",
}

# Status messages, from the locale file's [display] section. Translated by the
# server per Settings → Display → Scoreboard language; these English values are
# the floor for a first-ever boot with no cached config yet.
DEFAULT_STRINGS = {
    "waiting_server": "Waiting for the timing server",
    # A dropped link is badged, never a full-screen message, so this is pill-sized
    # rather than a sentence. Only a cold boot — where there is nothing to cover —
    # takes the whole screen, and that uses `waiting_server`.
    "connection_lost": "⚠ CONNECTION LOST",
    "retrying": "retrying",
    "test_session": "⚠ TEST SESSION",
    # The results view before its first heat (docs/app.md `R-01`).
    "waiting_results": "Waiting for results…",
    # The Next heat view: the race clock's cell, and the line with no heat left.
    "next_heat": "NEXT HEAT",
    "schedule": "SCHEDULE",
    "no_upcoming": "No upcoming heats",
    # A view the meet cannot feed — said with the clock cell red: Results with no
    # timing console, Next heat with no meet file loaded.
    "no_console": "No timing console",
    "no_meet": "No meet file loaded",
    # The operator menu (F1 at the display). Reachable only with a keyboard at the
    # TV, which is exactly the case where the server's own UI is out of reach — so
    # these have to work off the cached config, with no server at all.
    "menu_title": "Display",
    "menu_update": "Update to the server's version",
    "menu_restart": "Restart the display",
    "menu_quit": "Quit to the desktop",
    "menu_close": "Esc to close · ↑↓ to choose · Enter to confirm",
    "menu_arrows": "up/down",
    "menu_keys": "Esc · ↑↓ · Enter",
    "menu_this": "This display",
    "menu_server": "Server",
    "menu_link": "Link",
    "menu_link_up": "connected",
    "menu_link_down": "no connection",
    "menu_up_to_date": "up to date",
    "menu_out_of_date": "out of date",
    "menu_unknown": "unknown",
    "menu_no_target": "The server has not said which version to use.",
    "menu_race_on": "A race is running — not updating now.",
    "menu_updating": "Updating…",
}

# Column visibility flags. The server's `show_*_header` keys are not read: the board
# has no column titles (the phones' title row still has them, always on).
_SHOW_FLAGS = (
    "show_name",
    "show_club",
    "show_delta",
    "show_position",
    "show_podium",
)

# Flags that default *off*, so they need their own default rather than the True that
# every column above is entitled to. `show_laps` is one because the lap count is not
# a column but a stand-in for one, and because only a console that reports a lap
# number on the wire is exact — see `state.settings['show_laps']`, which must agree.
# A server too old to send the key has to read as off, not as on.
_SHOW_FLAGS_OFF = ("show_laps",)


# The faces a cell can take on an LED wall's canvas (BoardWindow.pixel), as
# (family, grid): each is drawn on a pixel grid, so at whole multiples of it every
# stroke is whole LEDs, with no smoothing. Chosen per TV (Settings → Displays →
# TVs → LED font, `display_view` → `pixel_font`).
#   silkscreen  wide capitals, 8px (5px capitals) — the most legible at a distance
#   tiny5       narrow, with lower-case, 8px — a third more letters to the row
#   pixelify    lower-case, 11px — rounder, for walls with rows of 13px and up
PIXEL_FACES = {
    "silkscreen": ("Silkscreen", 8),
    "tiny5": ("Tiny5", 8),
    "pixelify": ("Pixelify Sans", 11),
}
DEFAULT_PIXEL_FACE = "silkscreen"


class Config:
    """Normalised view of ``GET /config`` with defaults filled in.

    Every field the board reads goes through here, so a server that predates a
    given key (or a first-boot fallback with no server at all) degrades to a
    sensible default instead of raising mid-render.
    """

    # The show_* flags __init__ sets through setattr(), named here so they are
    # greppable and so a reader can see the board's switches without unrolling the
    # two loops below. Keep in step with _SHOW_FLAGS / _SHOW_FLAGS_OFF.
    show_name: bool
    show_club: bool
    show_delta: bool
    show_position: bool
    show_podium: bool
    show_laps: bool

    def __init__(self, raw: dict | None = None):
        raw = raw or {}
        self.raw = raw
        self.meet_title = raw.get("meet_title", "") or ""
        self.num_lanes = max(1, min(12, int(raw.get("num_lanes", 8) or 8)))
        # Row i shows lane i + first_lane - 1: 0 for a pool numbered from lane 0.
        self.first_lane = 0 if raw.get("first_lane", 1) == 0 else 1
        self.locale = raw.get("locale") or "en"
        self.colors = {**DEFAULT_COLORS, **(raw.get("theme_colors") or {})}
        self.fonts = {**DEFAULT_FONTS, **(raw.get("theme_fonts") or {})}
        self.labels = {**DEFAULT_LABELS, **(raw.get("labels") or {})}
        self.strings = {**DEFAULT_STRINGS, **(raw.get("display_strings") or {})}
        # The ref the server is running, for the operator menu: what this display
        # would update itself to, and what it compares its own version against.
        # '' from a server too old to send it — the menu then says it cannot tell
        # rather than offering an update with nothing to aim at.
        self.server_version = raw.get("server_version") or ""
        # Carousel overlay (Settings → Display → Splash Screen).
        self.carousel_images = list(raw.get("carousel_images") or [])
        self.carousel_interval = max(1, int(raw.get("carousel_interval") or 10))
        for flag in _SHOW_FLAGS:
            setattr(self, flag, bool(raw.get(flag, True)))
        for flag in _SHOW_FLAGS_OFF:
            setattr(self, flag, bool(raw.get(flag, False)))
        # Which way the lap count runs. Normalised against the pair rather than
        # taken as given: a server too old to send it, or one sending something
        # unknown, must land on the direction the column has always had.
        self.lap_direction = (
            raw.get("lap_direction")
            if raw.get("lap_direction") in ("up", "down")
            else "up"
        )
        # Set by the board, never by the server: True while its rows are too short
        # for the theme's fonts, and every family below is then the pixel face.
        self.pixel = False
        # Which of PIXEL_FACES, from the TV's own setting — set by the board too.
        self.pixel_face = DEFAULT_PIXEL_FACE

    def color(self, key: str) -> str:
        return self.colors.get(key) or DEFAULT_COLORS.get(key, "#ffffff")

    @property
    def pixel_family(self) -> str:
        return resolve_family(PIXEL_FACES[self.pixel_face][0])

    @property
    def pixel_grid(self) -> int:
        """The pixel face's grid: it is drawn only at multiples of this."""
        return PIXEL_FACES[self.pixel_face][1]

    @property
    def pixel_fallback(self) -> str:
        """Where the pixel face finds the characters it lacks — the menu's arrows:
        Tiny5, which has them, for a face on its grid, where they land on whole
        pixels too; '' for a face on another grid, or Tiny5 itself."""
        tiny5, grid = PIXEL_FACES["tiny5"]
        if self.pixel_face == "tiny5" or self.pixel_grid != grid:
            return ""
        return resolve_family(tiny5)

    @property
    def pixel_arrows(self) -> bool:
        """Whether the pixel face draws ↑↓, itself or from `pixel_fallback`."""
        return self.pixel_face == "tiny5" or bool(self.pixel_fallback)

    def pixel_line(self) -> int:
        """The pixel face's line at its smallest step, ascent and descent: the
        least height a row or the header bar can draw it in."""
        from PySide6.QtGui import QFont, QFontMetrics

        font = QFont(self.pixel_family)
        font.setPixelSize(self.pixel_grid)
        return QFontMetrics(font).height()

    def pixel_px(self, height: float) -> int:
        """The largest multiple of the grid whose line — ascent and descent — fits
        *height*, and never less than one step."""
        from PySide6.QtGui import QFont, QFontMetrics

        grid = self.pixel_grid
        font = QFont(self.pixel_family)
        size = grid
        while True:
            font.setPixelSize(size + grid)
            if QFontMetrics(font).height() > height:
                return size
            size += grid

    def sized(self, font, smooth_px: float, height: float):
        """*font* ready to draw text in a box *height* pixels tall: at *smooth_px*,
        smoothed, on a TV; on the pixel face at its grid step for that height
        (`pixel_px`), unsmoothed and never bold — a synthetic bold smears the very
        strokes the face keeps whole. For the plain labels and painted text that
        are not FitLabels: the status message, the badges, the menu, the Schedule."""
        from PySide6.QtGui import QFont

        font = QFont(font)
        if self.pixel:
            font.setFamily(self.pixel_family)
            if self.pixel_fallback:
                font.setFamilies([self.pixel_family, self.pixel_fallback])
            font.setBold(False)
            font.setPixelSize(self.pixel_px(height))
            font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
        else:
            font.setPixelSize(max(1, int(smooth_px)))
            font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
        return font

    @property
    def family(self) -> str:
        if self.pixel:
            return self.pixel_family
        return resolve_family(self.fonts.get("family") or DEFAULT_FONTS["family"])

    @property
    def timing_family(self) -> str:
        """Font for lane times/deltas (Settings → Display → Theme → Timing Font)."""
        timing = self.fonts.get("timing")
        return resolve_family(timing) if timing and not self.pixel else self.family

    @property
    def digits_family(self) -> str:
        """Font for the running clock (Settings → Display → Theme → Digit Font).

        Separate from ``timing_family`` because the browser treats them
        separately: the live chrono is usually a seven-segment face (DSEG7) while
        lane times stay legible in a mono face. Matching that split keeps the TV
        looking like the page it replaced.
        """
        digits = self.fonts.get("digits")
        return (
            resolve_family(digits) if digits and not self.pixel else self.timing_family
        )
