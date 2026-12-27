"""The three-column board: lane, name, and one time cell for the rest.

A canvas too narrow for a time to stay readable in the six-column board's time
cell (an LED wall — see test_display_canvas.py) drops the club, gap and place
columns and gives their room to the time. A TV set to alternate (Settings →
Displays → TVs → Time column, `display_view` → `alternate`) takes the same three
columns at any size, and its time cell shows the club before the start, the race
clock while the lane swims, then the time, gap and place in turn — every lane on
the same beat. Nothing slides open at the start: the time cell is always there.
Qt tests skip without PySide6.
"""

import asyncio

import pytest

import state
from routes import displays
from test_display_views import ID_A, _connect, server  # noqa: F401 — the fixture


def _set_option(key, value):
    return asyncio.run(
        displays.route_display_option(
            displays.OptionBody(device_id=ID_A, key=key, value=value)
        )
    )


def test_a_new_tv_does_not_alternate(server):  # noqa: F811
    ws = _connect()
    assert ws.sent[0]["data"]["alternate"] == "off"
    assert state.settings["displays"][ID_A]["alternate"] == "off"


def test_alternating_reaches_the_tv(server):  # noqa: F811
    ws = _connect()
    ws.sent.clear()
    assert _set_option("alternate", "on") == {"ok": True}
    assert ws.sent[0]["data"]["alternate"] == "on"


@pytest.mark.parametrize("code", ["en", "fr", "es"])
def test_the_time_column_choice_is_translated(code):
    strings = state.settings_strings(code)
    for key in ("tvs_alternate", "tvs_alternate_off", "tvs_alternate_on"):
        assert strings.get(key), f"{code} missing {key}"


# ── The TV ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def board(qt_app):
    from scoreboard.board import BoardWindow
    from scoreboard.theme import Config

    window = BoardWindow(Config({"num_lanes": 4}))
    window.resize(1920, 1080)
    window.show()
    qt_app.processEvents()
    yield window
    window.stop_clock()
    window.close()


def _settle(qt_app):
    for _ in range(3):
        qt_app.processEvents()


START_LIST = {
    "current_event": "12",
    "current_heat": "3",
    "lane_name1": "Roy Emma",
    "lane_club1": "CNQ",
    "lane_name2": "Lee Jun",
    "lane_club2": "MAKO",
}
FINISHED = {
    "lane_time1": "1:01.34",
    "lane_place1": "1",
    "lane_delta_seconds1": -0.52,
    "lane_delta_better1": True,
    "lane_time2": "1:02.10",
    "lane_place2": "2",
}


def test_a_tv_keeps_six_columns(board, qt_app):
    _settle(qt_app)
    assert not board.compact
    row = board.rows[0]
    assert row.club_label.isVisible() and row.place_label.isVisible()


@pytest.mark.parametrize("size", [(192, 96), (256, 128)])
def test_a_narrow_wall_takes_three_columns(board, qt_app, size):
    board.set_canvas((0, 0, *size))
    _settle(qt_app)
    assert board.compact
    row = board.rows[0]
    assert not row.club_label.isVisible()
    assert not row.delta_label.isVisible()
    assert not row.place_label.isVisible()


def test_a_wide_enough_wall_keeps_six(board, qt_app):
    board.set_canvas((0, 0, 384, 192))
    _settle(qt_app)
    assert not board.compact


def test_back_to_six_columns(board, qt_app):
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    board.set_canvas(None)
    _settle(qt_app)
    assert not board.compact
    assert board.rows[0].place_label.isVisible()


def test_compact_without_alternating_shows_only_the_time(board, qt_app):
    board.set_canvas((0, 0, 192, 96))
    board.apply_update(START_LIST)
    _settle(qt_app)
    assert board.rows[0].time_label.text() == "", "no club without alternating"
    board.apply_update(FINISHED)
    board.set_columns_visible(True, animate=False)
    _settle(qt_app)
    assert board.rows[0].time_label.text() == "1:01.34"


def test_the_club_waits_in_the_time_cell_before_the_start(board, qt_app):
    board.set_alternate(True)
    board.apply_update(START_LIST)
    _settle(qt_app)
    assert board.rows[0].time_label.text() == "CNQ"
    assert board.rows[1].time_label.text() == "MAKO"
    assert not board.rows[0].club_label.isVisible()


def test_a_swimming_lane_runs_no_clock_of_its_own(board, qt_app):
    """The header's clock is the race's; the lane waits for its first split,
    neither the clock nor the club in its cell."""
    board.set_alternate(True)
    board.apply_update(START_LIST)
    board.apply_update({"running_time": "12.30", "lane_running1": True})
    _settle(qt_app)
    board._tick_clock()
    assert board.chrono_label.text()
    assert board.rows[0].time_label.text() == ""


def test_a_finished_lane_turns_time_gap_place_together(board, qt_app):
    board.set_alternate(True)
    board.apply_update(START_LIST)
    board.apply_update(FINISHED)
    _settle(qt_app)
    first, second = board.rows[0], board.rows[1]
    assert (first.time_label.text(), second.time_label.text()) == ("1:01.34", "1:02.10")
    board._next_phase()
    assert first.time_label.text() == "-0.52"
    assert second.time_label.text() == "1:02.10", "no diff: its time stays up"
    board._next_phase()
    assert (first.time_label.text(), second.time_label.text()) == ("1", "2")
    board._next_phase()
    assert first.time_label.text() == "1:01.34", "and round again"


def test_the_gap_takes_the_diffs_colour(board, qt_app):
    board.set_alternate(True)
    board.apply_update({**START_LIST, **FINISHED})
    board._next_phase()
    row = board.rows[0]
    assert board.cfg.color("delta_better") in row.time_label.styleSheet()
    board._next_phase()
    assert board.cfg.color("row_text") in row.time_label.styleSheet()
    board._next_phase()
    assert board.cfg.color("time") in row.time_label.styleSheet()


def test_the_board_still_reads_the_real_times(board, qt_app):
    """Results and the podium read a lane's time and place, not the cell."""
    board.set_alternate(True)
    board.apply_update({**START_LIST, **FINISHED})
    board._next_phase()
    board._next_phase()
    assert board.rows[0].time_text() == "1:01.34"
    assert board._has_results()
    assert board.heat_is_done()


def test_nothing_slides_on_three_columns(board, qt_app):
    board.set_alternate(True)
    board.apply_update(START_LIST)
    board.set_columns_visible(False, animate=False)
    _settle(qt_app)
    assert list(board._animated_cells()) == []
    assert board.rows[0].time_label.maximumWidth() > 10_000, "no collapse"


def test_leaving_three_columns_restores_the_slide(board, qt_app):
    board.set_columns_visible(False, animate=False)
    board.set_alternate(True)
    board.set_alternate(False)
    _settle(qt_app)
    assert board.rows[0].time_label.maximumWidth() == 0, "still collapsed"


def test_the_phase_timer_runs_only_when_alternating(board):
    from scoreboard.board import _PHASE_MS

    assert not board._phase_timer.isActive()
    board.set_alternate(True)
    assert board._phase_timer.isActive()
    assert board._phase_timer.interval() == _PHASE_MS[0]
    board._next_phase()
    assert board._phase_timer.interval() == _PHASE_MS[1]
    board.set_alternate(False)
    assert not board._phase_timer.isActive()


def test_the_next_heat_puts_the_clubs_back(board, qt_app):
    board.set_alternate(True)
    board.apply_update({**START_LIST, **FINISHED})
    board.rows[0].clear()
    board.rows[0].update_from({"lane_name1": "Tran", "lane_club1": "UL"})
    assert board.rows[0].time_label.text() == "UL"


def test_the_app_hands_alternating_to_the_board(qt_app, monkeypatch):
    from scoreboard.app import ScoreboardApp
    from scoreboard.client import ServerLink

    monkeypatch.setattr(ServerLink, "start", lambda self: None)
    app = ScoreboardApp("http://127.0.0.1:1", fullscreen=False)
    try:
        app._on_frame("display_view", {"view": "live", "alternate": "on"})
        assert app.window.alternate
        app._on_frame("display_view", {"view": "live"})
        assert not app.window.alternate
    finally:
        app.link.stop()


@pytest.mark.parametrize("size", [(192, 96), (384, 192)])
def test_the_time_cell_is_as_wide_as_a_time(board, qt_app, size):
    """Sized to `00:00.00` at the row's size, not a share: a 1500 m time fits,
    and the rest of the width is the name's."""
    from PySide6.QtGui import QFontMetrics

    board.set_canvas((0, 0, *size))
    board.apply_update({**START_LIST, "lane_time1": "15:21.34"})
    _settle(qt_app)
    time = board.rows[0].time_label
    assert time.displayed_text() == "15:21.34"
    used = QFontMetrics(time.font()).horizontalAdvance("15:21.34")
    assert time.width() < used * 1.6, "no room to spare around the time"
