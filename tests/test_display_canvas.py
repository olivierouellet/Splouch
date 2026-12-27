"""Settings → Displays → TVs → Screen area: the rectangle of a TV's picture the
board draws in, for an LED wall whose HDMI sending card shows only that part.

The server keeps it per TV and sends it in `display_view` → `canvas`
(server/routes/displays.py); the board lays itself out in it and takes every
size from it rather than from the window (scoreboard/board.py `set_canvas`).
With the fixed font floors gone, a wall-sized canvas fits: nothing is drawn
taller than the row it is in. Qt tests skip without PySide6.
"""

import asyncio
import os

import pytest

import state
from routes import displays
from test_display_views import ID_A, _connect, server  # noqa: F401 — the fixture

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _set_canvas(**box):
    return asyncio.run(
        displays.route_display_canvas(displays.CanvasBody(device_id=ID_A, **box))
    )


def test_a_new_tv_draws_its_whole_screen(server):  # noqa: F811
    ws = _connect()
    assert ws.sent[0]["data"]["canvas"] is None
    assert "canvas" not in state.settings["displays"][ID_A]


def test_a_canvas_reaches_the_tv_and_is_kept(server):  # noqa: F811
    ws = _connect()
    ws.sent.clear()
    assert _set_canvas(x=0, y=0, width=192, height=96) == {"ok": True}
    box = {"x": 0, "y": 0, "width": 192, "height": 96}
    assert state.settings["displays"][ID_A]["canvas"] == box
    assert ws.sent[0]["event"] == "display_view"
    assert ws.sent[0]["data"]["canvas"] == box
    assert displays.display_rows()[0]["canvas"] == box


def test_a_size_of_zero_gives_the_whole_screen_back(server):  # noqa: F811
    ws = _connect()
    _set_canvas(x=10, y=20, width=256, height=128)
    ws.sent.clear()
    assert _set_canvas() == {"ok": True}
    assert "canvas" not in state.settings["displays"][ID_A]
    assert ws.sent[0]["data"]["canvas"] is None


@pytest.mark.parametrize(
    "box",
    [
        {"width": 8, "height": 96},  # smaller than one panel
        {"width": 192, "height": 9000},  # past 8K
        {"x": -1, "width": 192, "height": 96},
        {"x": 7600, "width": 192, "height": 96},  # runs off the picture
    ],
)
def test_a_rectangle_that_cannot_be_is_refused(server, box):  # noqa: F811
    _connect()
    response = _set_canvas(**box)
    assert response.status_code == 409
    assert "canvas" not in state.settings["displays"][ID_A]


def test_a_broken_stored_canvas_is_the_whole_screen(server):  # noqa: F811
    _connect()
    state.settings["displays"][ID_A]["canvas"] = {"x": 0, "width": "wide"}
    assert displays.canvas_of(ID_A) is None


def test_an_unknown_tv_is_not_found(server):  # noqa: F811
    response = asyncio.run(
        displays.route_display_canvas(
            displays.CanvasBody(device_id="0" * 8 + "-0000-0000-0000-" + "0" * 12)
        )
    )
    assert response.status_code == 404


def _render():
    from jinja2 import Environment, FileSystemLoader

    env = Environment(
        loader=FileSystemLoader(os.path.join(REPO, "server", "templates"))
    )
    return env.get_template("settings/fetched/displays.html").render(
        displays=displays.display_rows(),
        views=displays.available_views(),
        VIEWS=displays.VIEWS,
        canvas_presets=displays.CANVAS_PRESETS,
        unlisted=0,
        t=state.settings_strings("en"),
    )


def test_settings_shows_the_tvs_screen_area(server):  # noqa: F811
    _connect()
    page = _render()
    assert '<option value="full" selected>' in page
    assert 'data-hold-fn="canvasDisplay"' in page
    _set_canvas(x=0, y=0, width=192, height=96)
    page = _render()
    assert '<option value="192x96" selected>' in page
    assert 'data-canvas-key="width" value="192"' in page
    _set_canvas(x=4, y=0, width=200, height=90)
    assert '<option value="custom" selected>' in _render()


@pytest.mark.parametrize("code", ["en", "fr", "es"])
def test_the_screen_area_is_translated(code):
    strings = state.settings_strings(code)
    for key in ("", "_hint", "_full", "_custom", "_width", "_height", "_left"):
        assert strings.get(f"tvs_canvas{key}"), f"{code} missing tvs_canvas{key}"
    for key in ("_top", "_at", "_apply"):
        assert strings.get(f"tvs_canvas{key}"), f"{code} missing tvs_canvas{key}"


# ── The TV ─────────────────────────────────────────────────────────────────────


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


def _inside(widget, area, board):
    from PySide6.QtCore import QPoint, QRect

    top_left = widget.mapTo(board, QPoint(0, 0))
    return area.contains(QRect(top_left, widget.size()))


def _fill(board):
    snapshot = {"current_event": "12", "current_heat": "3", "event_name": "200 Free"}
    for lane in range(1, 9):
        snapshot[f"lane_name{lane}"] = f"Swimmer Number{lane}"
        snapshot[f"lane_club{lane}"] = "CLUB"
        snapshot[f"lane_time{lane}"] = "1:02.34"
    board.apply_update(snapshot)


def test_the_board_draws_in_its_canvas(board, qt_app):
    from PySide6.QtCore import QRect

    _fill(board)
    board.set_canvas((40, 30, 192, 96))
    _settle(qt_app)
    area = QRect(40, 30, 192, 96)
    assert board.area() == area
    assert _inside(board.header, area, board)
    for row in board.rows:
        assert _inside(row, area, board), "a lane outside the canvas"
    assert board.header.height() == int(96 * 0.105)


@pytest.mark.parametrize("size", [(192, 96), (256, 128), (384, 192)])
def test_no_text_is_taller_than_its_row_on_a_wall(board, qt_app, size):
    """The floors (8px a cell, 10px a header value, 48px the bar) used to draw
    text taller than its row once the canvas was a wall's. Eight lanes on 64
    pixels are rows under 7 pixels, shorter than the pixel face's smallest size
    (8px): there is no drawing them, and that wall is left out."""
    _fill(board)
    board.set_canvas((0, 0, *size))
    _settle(qt_app)
    for row in board.rows:
        for label in (row.lane_label, row.name_label, row.time_label):
            assert label.font().pixelSize() <= row.height(), (size, label.text())
    for label in (board.name_label, board.chrono_label, board.wall_clock):
        assert label.font().pixelSize() <= board.header.height(), size


def test_a_canvas_off_the_picture_draws_the_whole_screen(board, qt_app):
    """Typed for a bigger output, it must not leave the TV black."""
    board.set_canvas((4000, 3000, 192, 96))
    _settle(qt_app)
    assert board.area() == board.rect()


def test_back_to_the_whole_screen(board, qt_app):
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    board.set_canvas(None)
    _settle(qt_app)
    assert board.area() == board.rect()
    assert board.header.height() == int(1080 * 0.105)
    assert board.rows[0].width() == 1920


def test_the_badges_sit_in_the_canvas(board, qt_app):
    from PySide6.QtCore import QRect

    board.set_canvas((100, 50, 384, 192))
    board.set_test_mode(True)
    _settle(qt_app)
    assert QRect(100, 50, 384, 192).contains(board.test_badge.geometry())


@pytest.mark.parametrize(
    "raw, box",
    [
        (None, None),
        ({"x": 0, "y": 0, "width": 192, "height": 96}, (0, 0, 192, 96)),
        ({"x": 0, "y": 0, "width": 0, "height": 96}, None),
        ({"x": -5, "y": 0, "width": 192, "height": 96}, None),
        ({"x": 0, "width": 192}, None),
        ("192x96", None),
    ],
)
def test_the_app_reads_the_canvas(raw, box):
    pytest.importorskip("PySide6")
    from scoreboard.app import _canvas_of

    assert _canvas_of(raw) == box


def test_the_app_hands_the_canvas_to_the_board(qt_app, monkeypatch):
    from scoreboard.app import ScoreboardApp
    from scoreboard.client import ServerLink

    monkeypatch.setattr(ServerLink, "start", lambda self: None)
    app = ScoreboardApp("http://127.0.0.1:1", fullscreen=False)
    try:
        frame = {"view": "live", "canvas": {"x": 0, "y": 0, "width": 192, "height": 96}}
        app._on_frame("display_view", frame)
        assert app.window.canvas == (0, 0, 192, 96)
        app._on_frame("display_view", {"view": "live", "canvas": None})
        assert app.window.canvas is None
    finally:
        app.link.stop()


@pytest.mark.parametrize("size", [(384, 192), (1920, 1080)])
def test_the_wall_clock_is_whole(board, qt_app, size):
    """A 10px floor elided `18:27` to `18:2…` in a 384-pixel-wide canvas; the
    floor comes down with the ceiling there, and stays at 10px on a TV."""
    board.set_canvas((0, 0, *size))
    _settle(qt_app)
    clock = board.wall_clock
    assert clock.displayed_text() == clock.text()


def test_the_floor_is_half_the_ceiling_only_on_a_small_canvas():
    pytest.importorskip("PySide6")
    from scoreboard.widgets import floor_px

    assert floor_px(10, 62) == 10, "a TV row keeps its readability floor"
    assert floor_px(10, 11) == 5
    assert floor_px(10, 1) == 1
