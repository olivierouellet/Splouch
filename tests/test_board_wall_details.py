"""The rest of the board on an LED wall, and lanes on splits only.

On a wall every text takes the pixel face — the status message, the badges, the
operator menu, the carousel title, the Schedule — clubs are cut at their
column's edge without a `…`, the header's clock cell fits SCHEDULE, and the
header bar is at least one line tall, which is what lets four lanes fit 50
pixels (docs/led-walls.md has the table this file checks). Settings → Displays →
TVs → Lane times → Splits only (`display_view` → `lane_times`) leaves the
header's clock the only one running. Qt tests skip without PySide6.
"""

import asyncio
import os
import re

import pytest

import state
from routes import displays
from test_display_views import ID_A, _connect, server  # noqa: F401 — the fixture

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _set_option(key, value):
    return asyncio.run(
        displays.route_display_option(
            displays.OptionBody(device_id=ID_A, key=key, value=value)
        )
    )


def test_a_new_tv_runs_its_lane_clocks(server):  # noqa: F811
    ws = _connect()
    assert ws.sent[0]["data"]["lane_times"] == "running"


def test_splits_only_reaches_the_tv(server):  # noqa: F811
    ws = _connect()
    ws.sent.clear()
    assert _set_option("lane_times", "splits") == {"ok": True}
    assert ws.sent[0]["data"]["lane_times"] == "splits"
    assert _set_option("lane_times", "stopped").status_code == 409


@pytest.mark.parametrize("code", ["en", "fr", "es"])
def test_the_lane_times_choice_is_translated(code):
    strings = state.settings_strings(code)
    for key in ("tvs_lane_times", "tvs_lane_running", "tvs_lane_splits"):
        assert strings.get(key), f"{code} missing {key}"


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


# ── Lane times: splits only ────────────────────────────────────────────────────

RACE = {
    "current_event": "12",
    "expected_splits": 8,
    "split_step": 1,
    "lane_name1": "Roy",
    "lane_name2": "Lee",
}
SPLIT = {
    "running_time": "1:12.30",
    "lane_running1": True,
    "lane_time1": "1:08.41",
    "lane_splits1": 5,
}


def test_only_the_header_clock_runs(make_board, qt_app):
    board = make_board(show_laps=True)
    board.set_lane_times("splits")
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board._tick_clock()
    _settle(qt_app)
    assert board.chrono_label.text()
    assert board.rows[0].time_label.text() != board.chrono_label.text()
    board.apply_update({"lane_running1": False, "lane_time1": "1:08.41"})
    assert board.rows[0].time_label.text() == "1:08.41", "the split, held"
    assert board.cfg.color("time") in board.rows[0].time_label.styleSheet()


def test_a_running_board_is_unchanged(make_board, qt_app):
    board = make_board(show_laps=True)
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board._tick_clock()
    assert board.rows[0].time_label.text() == board.chrono_label.text()


def test_the_split_turns_with_the_lap_without_a_diff_column(make_board, qt_app):
    board = make_board(show_laps=True)
    board.set_canvas((0, 0, 192, 96))
    board.set_lane_times("splits")
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    _settle(qt_app)
    assert board.compact
    cell = board.rows[0].time_label
    assert cell.text() == "1:08.41"
    board._next_lap_turn()
    assert cell.text() == "5"
    assert board.cfg.color("header_label") in cell.styleSheet(), "the lap in blue"
    board._next_lap_turn()
    assert cell.text() == "1:08.41"


def test_six_columns_keep_the_lap_in_its_own_column(make_board, qt_app):
    """The lap has its column: the time cell does not repeat it, and is empty
    between splits."""
    board = make_board(show_laps=True)
    board.set_lane_times("splits")
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board.set_columns_visible(True, animate=False)
    board._next_lap_turn()
    _settle(qt_app)
    assert board.rows[0].time_label.text() == ""
    assert board.rows[0].delta_label.text() == "5"


def test_laps_off_the_split_stands_for_its_hold_only(make_board, qt_app):
    """The console holds the split (`lane_running` false), then the lane swims
    on: the cell is empty until the next touch."""
    board = make_board(show_laps=False)
    board.set_canvas((0, 0, 192, 96))
    board.set_lane_times("splits")
    board.apply_update(RACE)
    board.apply_update({"running_time": "5.00", "lane_running1": True})
    _settle(qt_app)
    cell = board.rows[0].time_label
    assert cell.text() == ""
    board.apply_update({"lane_running1": False, "lane_time1": "28.41"})
    assert cell.text() == "28.41", "held"
    board.apply_update({"lane_running1": True, "running_time": "30.00"})
    board._tick_clock()
    assert cell.text() == "", "swimming on"
    board.apply_update({"lane_running1": False, "lane_time1": "58.90"})
    assert cell.text() == "58.90"


def test_a_finished_lane_keeps_its_time(make_board, qt_app):
    board = make_board(show_laps=True)
    board.set_canvas((0, 0, 192, 96))
    board.set_lane_times("splits")
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board._next_lap_turn()
    board.apply_update(
        {"lane_running1": False, "lane_time1": "2:21.50", "lane_place1": "1"}
    )
    _settle(qt_app)
    assert board.rows[0].time_label.text() == "2:21.50"
    assert board.rows[0].time_text() == "2:21.50", "not the lap it was showing"


def test_the_lap_timer_runs_only_on_splits(make_board):
    from scoreboard.board import _LAP_MS, _SPLIT_MS

    board = make_board()
    assert not board._lap_timer.isActive()
    board.set_lane_times("splits")
    assert board._lap_timer.interval() == _SPLIT_MS
    board._next_lap_turn()
    assert board._lap_timer.interval() == _LAP_MS
    board.set_lane_times("running")
    assert not board._lap_timer.isActive()


@pytest.mark.parametrize("layout", ["compact", "alternate"])
def test_three_columns_run_no_clock_in_a_lane(make_board, qt_app, layout):
    """Three columns: the header's clock is the only one. Between splits a lane
    shows its lap in blue, the split while the console holds it, its time at the
    end."""
    board = make_board(show_laps=True)
    if layout == "compact":
        board.set_canvas((0, 0, 192, 96))
    else:
        board.set_alternate(True)
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board._tick_clock()
    _settle(qt_app)
    assert not board.rows[0].delta_label.isVisibleTo(board.rows[0])
    cell = board.rows[0].time_label
    assert board.chrono_label.text()
    assert cell.text() == "5"
    assert board.cfg.color("header_label") in cell.styleSheet(), "the lap in blue"
    board._tick_clock()
    assert cell.text() == "5", "the ticker leaves it alone"
    board.apply_update({"lane_running1": False, "lane_time1": "1:12.10"})
    assert cell.text() == "1:12.10", "the split, held"
    board.apply_update({"lane_running1": True, "lane_splits1": 6})
    board._tick_clock()
    assert cell.text() == "6"
    board.apply_update(
        {"lane_running1": False, "lane_time1": "2:21.50", "lane_splits1": 8}
    )
    assert cell.text() == "2:21.50"
    assert board.rows[0].time_text() == "2:21.50"


def test_three_columns_laps_off_leave_the_lane_empty_between_splits(make_board, qt_app):
    board = make_board(show_laps=False)
    board.set_canvas((0, 0, 192, 96))
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board._tick_clock()
    _settle(qt_app)
    assert board.rows[0].time_label.text() == ""
    board.apply_update({"lane_running1": False, "lane_time1": "1:12.10"})
    assert board.rows[0].time_label.text() == "1:12.10"


def test_a_lane_stopped_by_the_board_keeps_the_clock(make_board, qt_app):
    """No time from the console: the lane freezes where the clock was, never on
    the lap it was showing."""
    board = make_board(show_laps=True)
    board.set_canvas((0, 0, 192, 96))
    board.apply_update(RACE)
    board.apply_update(SPLIT)
    board._tick_clock()
    clock = board.chrono_label.text()
    _settle(qt_app)
    assert board.rows[0].time_label.text() == "5"
    board.stop_clock()
    assert board.rows[0].time_text() == clock
    assert board.rows[0].time_label.text() == clock


def test_wall_rows_are_all_one_height(make_board, qt_app):
    """256 by 128 leaves the six rows a pixel to share: it stays unlit under the
    last lane, so no row is tall enough for the face's next size, and the bar
    keeps its own height."""
    board = make_board(lanes=6)
    board.set_canvas((0, 0, 256, 128))
    board.apply_update({f"lane_name{i}": "Nguyen An" for i in range(1, 7)})
    _settle(qt_app)
    assert len({row.height() for row in board.rows}) == 1
    assert len({row.name_label.font().pixelSize() for row in board.rows}) == 1
    assert board.header.height() == int(128 * 0.105)
    assert board.header.height() + 6 * board.rows[0].height() == 127


def test_the_app_hands_lane_times_to_the_board(qt_app, monkeypatch):
    from scoreboard.app import ScoreboardApp
    from scoreboard.client import ServerLink

    monkeypatch.setattr(ServerLink, "start", lambda self: None)
    app = ScoreboardApp("http://127.0.0.1:1", fullscreen=False)
    try:
        app._on_frame("display_view", {"view": "live", "lane_times": "splits"})
        assert app.window.splits
        assert app.window.rows[0].splits
    finally:
        app.link.stop()


# ── The diff column on a wall's six columns ─────────────────────────────────


def _wide_wall(make_board, qt_app, **raw):
    board = make_board(lanes=6, **raw)
    board.set_canvas((0, 0, 256, 128))
    board.apply_update(
        {"current_event": "12", "lane_name1": "Roy", "lane_name2": "Lee"}
    )
    board.set_columns_visible(True, animate=False)
    _settle(qt_app)
    assert board.cfg.pixel and not board.compact
    return board


def test_an_empty_diff_column_gives_its_room_to_the_names(make_board, qt_app):
    board = _wide_wall(make_board, qt_app)
    row = board.rows[1]
    assert not row.delta_label.isVisibleTo(row)
    shut = row.name_label.width()
    board.apply_update({"lane_time2": "1:02.32", "lane_delta_seconds2": 0.4})
    _settle(qt_app)
    assert row.delta_label.isVisibleTo(row), "open with the first gap"
    assert all(r.delta_label.isVisibleTo(r) for r in board.rows), "every row at once"
    assert row.name_label.width() < shut
    board.reset()
    _settle(qt_app)
    assert not row.delta_label.isVisibleTo(row), "shut again with the next heat"


def test_a_lap_opens_the_diff_column(make_board, qt_app):
    board = _wide_wall(make_board, qt_app, show_laps=True)
    board.apply_update(
        {
            "expected_splits": 8,
            "split_step": 1,
            "lane_running1": True,
            "lane_splits1": 1,
        }
    )
    _settle(qt_app)
    assert board.rows[0].delta_label.isVisibleTo(board.rows[0])
    assert board.rows[0].delta_label.text() == "1"


def test_a_tv_keeps_its_diff_column(make_board, qt_app):
    board = make_board(lanes=6)
    board.apply_update({"current_event": "12", "lane_name1": "Roy"})
    board.set_columns_visible(True, animate=False)
    _settle(qt_app)
    assert board.rows[0].delta_label.isVisibleTo(board.rows[0])


def test_a_name_shortens_when_the_diff_column_opens(make_board, qt_app):
    """The name fits whole while the column is shut; once it opens, the short
    name takes over, as for any name too long for its cell."""
    board = _wide_wall(make_board, qt_app)
    board.set_name_style("first")
    name = "Juliette Tremblay-Bouchard"
    board.apply_update({"lane_name2": name, "lane_first2": "Juliette"})
    _settle(qt_app)
    label = board.rows[1].name_label
    assert label.displayed_text().upper() == name.upper()
    board.apply_update({"lane_time2": "1:02.32", "lane_delta_seconds2": 0.4})
    _settle(qt_app)
    assert label.displayed_text().upper().startswith("J. ")


# ── What the LED fonts lack ──────────────────────────────────────────────────


def test_a_wall_badge_drops_the_warning_sign(make_board, qt_app):
    board = make_board()
    board.set_test_mode(True)
    assert board.test_badge.text().startswith("⚠")
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert (
        board.test_badge.text()
        == board.cfg.strings["test_session"].replace("⚠", "").strip()
    )
    board.set_canvas(None)
    _settle(qt_app)
    assert board.test_badge.text().startswith("⚠"), "back on the TV"


@pytest.mark.parametrize(
    "face, arrows", [("silkscreen", True), ("tiny5", True), ("pixelify", False)]
)
def test_the_menu_hint_draws_its_arrows_or_says_them(make_board, qt_app, face, arrows):
    board = make_board()
    board.set_pixel_face(face)
    board.set_canvas((0, 0, 192, 96))
    board.menu.refresh()
    _settle(qt_app)
    hint = board.menu.hint.text()
    assert ("↑↓" in hint) == arrows
    assert ("up/down" in hint) != arrows
    if face == "silkscreen":
        font = board.cfg.sized(board.menu.hint.font(), 10, 20)
        assert font.families()[1:] == [board.cfg.pixel_fallback] == ["Tiny5"]


def test_a_narrow_wall_hints_the_keys_alone(make_board, qt_app):
    """192 pixels cannot hold the sentence: the keys alone, rather than a hint
    cut off before the key it ends on. A TV keeps the sentence."""
    board = make_board()
    board.menu.refresh()
    _settle(qt_app)
    assert board.menu.hint.text() == board.cfg.strings["menu_close"]
    board.set_canvas((0, 0, 192, 96))
    board.menu.refresh()
    _settle(qt_app)
    hint = board.menu.hint
    assert hint.text() == board.cfg.strings.get("menu_keys", "Esc · ↑↓ · Enter")
    assert hint.fontMetrics().horizontalAdvance(hint.text()) <= hint.width()
