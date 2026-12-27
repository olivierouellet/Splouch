"""The pixel face: an LED wall's rows are too short for a smooth font, which
smears into grey half-lit LEDs. Below `_PIXEL_ROW` every shrink-to-fit cell
takes the TV's LED font (theme.PIXEL_FACES: Silkscreen, Tiny5, Pixelify Sans —
Settings → Displays → TVs → LED font, `display_view` → `pixel_font`) at whole
multiples of its grid and unsmoothed, so each stroke is whole LEDs. The header
shortens EV/HT to a blue E/H and loses its lines; a club gets its column only
when it fits. A TV never sees any of it. Qt tests skip without PySide6.
"""

import asyncio
import os

import pytest

import state
from routes import displays
from test_display_views import ID_A, _connect, server  # noqa: F401 — the fixture

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONTS = os.path.join(REPO, "shared", "static", "fonts")


@pytest.mark.parametrize(
    "font, licence, name",
    [
        ("Silkscreen-Regular.ttf", "Silkscreen-OFL.txt", "Silkscreen"),
        ("Tiny5[BLED,JITT,ROND,wdth,wght].ttf", "Tiny5-OFL.txt", "Tiny5"),
        ("PixelifySans[wght].ttf", "PixelifySans-OFL.txt", "Pixelify Sans"),
    ],
)
def test_each_face_ships_with_its_licence(font, licence, name):
    assert os.path.isfile(os.path.join(FONTS, font))
    assert os.path.isfile(os.path.join(FONTS, "licenses", licence))
    with open(os.path.join(REPO, "docs", "development.md"), encoding="utf-8") as f:
        assert f"| {name} | SIL OFL 1.1 |" in f.read()


def _set_option(key, value):
    return asyncio.run(
        displays.route_display_option(
            displays.OptionBody(device_id=ID_A, key=key, value=value)
        )
    )


def test_a_new_tv_starts_on_silkscreen(server):  # noqa: F811
    ws = _connect()
    assert ws.sent[0]["data"]["pixel_font"] == "silkscreen"
    assert state.settings["displays"][ID_A]["pixel_font"] == "silkscreen"


def test_the_led_font_reaches_the_tv(server):  # noqa: F811
    ws = _connect()
    ws.sent.clear()
    assert _set_option("pixel_font", "tiny5") == {"ok": True}
    assert ws.sent[0]["data"]["pixel_font"] == "tiny5"
    assert _set_option("pixel_font", "comic").status_code == 409


def test_the_server_offers_what_the_board_draws():
    from scoreboard.theme import PIXEL_FACES

    assert set(displays.OPTIONS["pixel_font"]) == set(PIXEL_FACES)


@pytest.mark.parametrize("code", ["en", "fr", "es"])
def test_the_led_font_choice_is_translated(code):
    assert state.settings_strings(code).get("tvs_pixel_font")


@pytest.fixture
def board(qt_app):
    from scoreboard.board import BoardWindow
    from scoreboard.theme import Config

    window = BoardWindow(Config({"num_lanes": 8}))
    window.resize(1920, 1080)
    window.show()
    qt_app.processEvents()
    yield window
    window.stop_clock()
    window.close()


def _settle(qt_app):
    for _ in range(3):
        qt_app.processEvents()


def _fill(board):
    snapshot = {"current_event": "12", "current_heat": "3"}
    for lane in range(1, 9):
        snapshot[f"lane_name{lane}"] = "Côté Anne"
        snapshot[f"lane_club{lane}"] = "CNQ"
        snapshot[f"lane_time{lane}"] = "1:02.34"
    board.apply_update(snapshot)


def test_a_tv_keeps_the_theme_fonts(board, qt_app):
    _settle(qt_app)
    assert not board.pixel
    assert board.rows[0].name_label.font().family() != "Silkscreen"


@pytest.mark.parametrize("face", ["silkscreen", "tiny5", "pixelify"])
@pytest.mark.parametrize("size", [(192, 96), (384, 192)])
def test_a_wall_draws_the_pixel_face_on_its_grid(board, qt_app, size, face):
    from PySide6.QtGui import QFont

    from scoreboard.theme import PIXEL_FACES

    family, grid = PIXEL_FACES[face]
    _fill(board)
    board.set_pixel_face(face)
    board.set_canvas((0, 0, *size))
    _settle(qt_app)
    assert board.pixel
    for row in board.rows:
        for label in (row.lane_label, row.name_label, row.time_label):
            font = label.font()
            assert font.family() == family
            assert font.pixelSize() % grid == 0, (size, font.pixelSize())
            assert font.styleStrategy() & QFont.StyleStrategy.NoAntialias
    for label in (board.name_label, board.event_cell.value):
        assert label.font().pixelSize() % grid == 0


def test_a_face_change_reaches_a_wall_at_once(board, qt_app):
    _fill(board)
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    board.set_pixel_face("tiny5")
    _settle(qt_app)
    assert board.rows[0].name_label.font().family() == "Tiny5"


def test_an_unknown_face_is_silkscreen(board):
    board.set_pixel_face("tiny5")
    board.set_pixel_face("comic")
    assert board.cfg.pixel_face == "silkscreen"


@pytest.mark.parametrize("face", ["silkscreen", "tiny5", "pixelify"])
def test_each_step_fits_its_row(board, qt_app, face):
    """The size is the largest step whose whole line, descenders and all, fits."""
    from PySide6.QtGui import QFontMetrics

    _fill(board)
    board.set_pixel_face(face)
    board.set_canvas((0, 0, 384, 192))
    _settle(qt_app)
    for row in board.rows:
        font = row.name_label.font()
        assert QFontMetrics(font).height() <= row.height() or font.pixelSize() == (
            board.cfg.pixel_grid
        )


def test_the_name_and_time_read_on_a_small_wall(board, qt_app):
    """192×96, eight lanes: 8px capitals, whole names and times."""
    _fill(board)
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    row = board.rows[0]
    assert row.name_label.font().pixelSize() == 8
    assert row.name_label.displayed_text() == "Côté Anne"
    assert row.time_label.displayed_text() == "1:02.34"


def test_a_bigger_wall_takes_a_bigger_step(board, qt_app):
    _fill(board)
    board.set_canvas((0, 0, 384, 192))
    _settle(qt_app)
    assert board.rows[0].name_label.font().pixelSize() == 16
    assert board.rows[0].time_label.font().pixelSize() == 16
    assert board.compact, "a 16px time does not fit six columns at 384"


@pytest.mark.parametrize("size", [(192, 96), (384, 192)])
def test_the_header_says_e_and_h_and_drops_the_clock(board, qt_app, size):
    _fill(board)
    board.set_canvas((0, 0, *size))
    _settle(qt_app)
    assert board.event_cell.label.text() == "E"
    assert board.heat_cell.label.text() == "H"
    assert board.event_cell.value.displayed_text() == "12"
    assert not board.wall_clock.isVisible()


def test_no_letter_when_it_does_not_fit(board, qt_app):
    board.apply_update({"current_event": "1234", "current_heat": "3"})
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert board.event_cell.label.text() == ""
    assert board.event_cell.value.displayed_text() == "1234"


def test_the_header_has_no_lines_on_a_wall(board, qt_app):
    _fill(board)
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert "border-bottom" not in board.header.styleSheet()
    assert "border-left" not in board.name_label.styleSheet()
    assert "border-left" not in board.heat_cell.styleSheet()
    board.set_canvas(None)
    _settle(qt_app)
    assert "border-bottom" in board.header.styleSheet()
    assert "border-left" in board.heat_cell.styleSheet()


@pytest.mark.parametrize("size", [(192, 96), (384, 192)])
def test_a_club_that_fits_gets_its_column(board, qt_app, size):
    _fill(board)
    board.set_canvas((0, 0, *size))
    _settle(qt_app)
    club = board.rows[0].club_label
    assert club.isVisible()
    assert club.displayed_text() == "CNQ"


def test_a_club_that_does_not_fit_gives_its_room_to_the_name(board, qt_app):
    _fill(board)
    board.set_pixel_face("tiny5")
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert not board.compact
    assert not board.rows[0].club_label.isVisible()
    assert board.rows[0].place_label.isVisible(), "diff and place keep theirs"


def test_alternating_keeps_the_club_in_the_time_cell(board, qt_app):
    board.set_alternate(True)
    board.apply_update(
        {"current_event": "12", "lane_name1": "Roy", "lane_club1": "CNQ"}
    )
    board.set_canvas((0, 0, 384, 192))
    _settle(qt_app)
    assert not board.rows[0].club_label.isVisible()
    assert board.rows[0].time_label.text() == "CNQ"


def test_back_to_the_theme_on_a_tv(board, qt_app):
    from PySide6.QtGui import QFont

    _fill(board)
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    board.set_canvas(None)
    _settle(qt_app)
    assert not board.pixel
    name = board.rows[0].name_label
    assert not name.font().styleStrategy() & QFont.StyleStrategy.NoAntialias
    assert board.event_cell.label.text() == "EV"
    assert board.wall_clock.isVisible()


def test_a_config_reload_keeps_the_pixel_face(board, qt_app):
    from scoreboard.theme import Config

    _fill(board)
    board.set_pixel_face("tiny5")
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    board.set_config(Config({"num_lanes": 8}))
    _settle(qt_app)
    assert board.pixel
    assert board.rows[0].name_label.font().family() == "Tiny5"


def test_the_app_hands_the_led_font_to_the_board(qt_app, monkeypatch):
    from scoreboard.app import ScoreboardApp
    from scoreboard.client import ServerLink

    monkeypatch.setattr(ServerLink, "start", lambda self: None)
    app = ScoreboardApp("http://127.0.0.1:1", fullscreen=False)
    try:
        app._on_frame("display_view", {"view": "live", "pixel_font": "pixelify"})
        assert app.window.cfg.pixel_face == "pixelify"
    finally:
        app.link.stop()


def test_a_pixel_label_never_draws_between_steps(qt_app):
    from scoreboard.widgets import FitLabel

    label = FitLabel("Tremblay-Bouchard Julie")
    label.resize(60, 20)
    label.set_pixel_grid(8)
    label.set_max_px(20)
    assert label.font().pixelSize() == 8, "one step, then elided"
    assert label.displayed_text().endswith("…")


# ── No slide on a wall ─────────────────────────────────────────────────────────
# A 500ms slide moves in whole-LED jumps on a wall: the columns are simply there.


def test_nothing_slides_on_a_wall_of_six_columns(board, qt_app):
    board.set_pixel_face("tiny5")
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert not board.compact, "Tiny5 keeps six columns at 192"
    board.set_columns_visible(False, animate=False)
    _settle(qt_app)
    assert list(board._animated_cells()) == []
    assert board.rows[0].time_label.maximumWidth() > 10_000


def test_a_tv_still_slides(board, qt_app):
    _settle(qt_app)
    assert list(board._animated_cells())
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    board.set_canvas(None)
    _settle(qt_app)
    assert list(board._animated_cells()), "back on a TV, the slide comes back"
