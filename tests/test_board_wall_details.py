"""The rest of the board on an LED wall.

On a wall every text takes the pixel face — the status message, the badges, the
operator menu, the carousel title, the Schedule — clubs are cut at their
column's edge without a `…`, the header's clock cell fits SCHEDULE, and the
header bar is at least one line tall, which is what lets four lanes fit 50
pixels (docs/led-walls.md has the table this file checks). Qt tests skip without
PySide6.
"""

import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_cut_to_drops_letters_not_adds_dots(qt_app):
    from PySide6.QtGui import QFont, QFontMetrics

    from scoreboard.widgets import cut_to

    font = QFont("Silkscreen")
    font.setPixelSize(8)
    metrics = QFontMetrics(font)
    width = metrics.horizontalAdvance("ROUG")
    assert cut_to("ROUGE", metrics, width) == "ROUG"
    assert cut_to("CNQ", metrics, width) == "CNQ"


# ── The board ──────────────────────────────────────────────────────────────────


@pytest.fixture
def make_board(qt_app):
    from scoreboard.board import BoardWindow
    from scoreboard.theme import Config

    made = []

    def make(lanes=8, **raw):
        window = BoardWindow(Config({"num_lanes": lanes, **raw}))
        window.resize(1920, 1080)
        window.show()
        qt_app.processEvents()
        made.append(window)
        return window

    yield make
    for window in made:
        window.stop_clock()
        window.close()


def _settle(qt_app):
    for _ in range(4):
        qt_app.processEvents()


def _crisp(font, cfg):
    from PySide6.QtGui import QFont

    return (
        font.family() == cfg.pixel_family
        and font.pixelSize() % cfg.pixel_grid == 0
        and bool(font.styleStrategy() & QFont.StyleStrategy.NoAntialias)
    )


def test_the_status_and_badges_take_the_pixel_face(make_board, qt_app):
    board = make_board()
    board.set_canvas((0, 0, 192, 96))
    board.set_status("WAITING FOR SERVER", "192.168.1.10")
    board.set_test_mode(True)
    board.set_link_lost(True, "CONNECTION LOST")
    _settle(qt_app)
    for label in (
        board.status,
        board.status_detail,
        board.test_badge,
        board.link_badge,
    ):
        assert _crisp(label.font(), board.cfg), label.text()
    board.set_canvas(None)
    _settle(qt_app)
    assert board.status.font().family() != board.cfg.pixel_family


def test_the_menu_fills_the_wall_in_the_pixel_face(make_board, qt_app):
    board = make_board()
    board.set_canvas((0, 0, 192, 96))
    board.open_menu()
    _settle(qt_app)
    assert board.menu.panel.width() == 192
    for label in (board.menu.title, *board.menu.items):
        assert _crisp(label.font(), board.cfg)
        assert not label.font().bold()


def test_the_carousel_title_takes_the_pixel_face(make_board, qt_app):
    board = make_board(meet_title="Championnats")
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert board.splash.title.font().family() == board.cfg.pixel_family
    board.set_canvas(None)
    _settle(qt_app)
    assert board.splash.title.font().family() != board.cfg.pixel_family


def test_the_schedule_fits_a_whole_heat_on_a_wall(make_board, qt_app):
    board = make_board()
    board.set_canvas((0, 0, 192, 96))
    board.set_view_mode("schedule")
    _settle(qt_app)
    lanes = [{"lane": i, "name": f"Swimmer {i}", "club": "ROUGE"} for i in range(1, 9)]
    board.show_schedule([{"event": 1, "heat": 1, "lanes": lanes}])
    _settle(qt_app)
    assert board.schedule.line_count() == 9, "a title and eight lanes"
    assert len(board.schedule.heats) == 1


def test_a_wall_cuts_long_clubs_without_dots(make_board, qt_app):
    board = make_board()
    board.set_canvas((0, 0, 384, 192))
    board.apply_update(
        {
            "current_event": "1",
            "lane_name1": "Roy",
            "lane_club1": "ROUGE",
            "lane_name2": "Lee",
            "lane_club2": "CNQ",
        }
    )
    _settle(qt_app)
    first, second = board.rows[0].club_label, board.rows[1].club_label
    assert first.displayed_text() == "ROUG"
    assert first.font().pixelSize() == second.font().pixelSize(), "one size for all"
    board.set_canvas(None)
    _settle(qt_app)
    assert board.rows[0].club_label.displayed_text() == "ROUGE", "a TV shrinks it"


def test_the_header_clock_cell_fits_its_word(make_board, qt_app):
    board = make_board()
    board.set_canvas((0, 0, 192, 96))
    board.set_view_mode("schedule")
    board.show_schedule([])
    _settle(qt_app)
    assert board.chrono_label.displayed_text() == board.chrono_label.text()
    assert "…" not in board.chrono_label.displayed_text()


def test_four_lanes_fit_a_wall_64_pixels_tall(make_board, qt_app):
    from PySide6.QtGui import QFontMetrics

    board = make_board(lanes=4)
    board.set_canvas((0, 0, 128, 64))
    board.apply_update({"current_event": "12", "lane_name1": "Roy Emma"})
    _settle(qt_app)
    line = board.cfg.pixel_line()
    assert board.header.height() >= line
    for row in board.rows:
        assert row.height() >= line
        assert QFontMetrics(row.name_label.font()).height() <= row.height()


def _min_height(cfg, lanes, step):
    """The least wall height that gives every row and the bar one line."""
    from PySide6.QtGui import QFont, QFontMetrics

    from scoreboard.board import _H_BAR

    font = QFont(cfg.pixel_family)
    font.setPixelSize(cfg.pixel_grid * step)
    need = QFontMetrics(font).height()
    base = cfg.pixel_line()
    height = 1
    while True:
        bar = max(int(height * _H_BAR), base)
        if (height - bar) / lanes >= need:
            return height
        height += 1


def test_the_height_table_in_the_docs_is_the_boards(qt_app):
    from scoreboard.theme import PIXEL_FACES, Config

    with open(os.path.join(REPO, "docs", "led-walls.md"), encoding="utf-8") as f:
        page = f.read()
    names = {"silkscreen": "Silkscreen", "tiny5": "Tiny5", "pixelify": "Pixelify Sans"}
    for face in PIXEL_FACES:
        cfg = Config()
        cfg.pixel_face = face
        row = re.search(rf"^\| {names[face]} \| [^|]+\|(.*)\|$", page, re.MULTILINE)
        assert row, f"no row for {names[face]}"
        documented = [int(cell) for cell in row.group(1).split("|")]
        assert documented == [_min_height(cfg, n, 1) for n in (4, 6, 8, 10, 12)]
