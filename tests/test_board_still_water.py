"""An empty lane on the Qt board: still water (docs/app.md `L-25`).

Which rows: nothing in any cell, not running, and only against a lane that has a
name. How: the browser's wave on a TV, faded at both ends; on an LED wall a wave on
whole pixels, in one colour at the TV's strength, stepping a pixel at a time. Qt
tests skip without PySide6.
"""

import pytest


@pytest.fixture
def board(qt_app):
    from scoreboard.board import BoardWindow
    from scoreboard.theme import Config

    window = BoardWindow(Config({"num_lanes": 6}))
    window.resize(1280, 720)
    window.show()
    qt_app.processEvents()
    yield window
    window.stop_clock()
    window.close()


def _still(board):
    return [row.lane for row in board.rows if row.still]


def test_an_empty_lane_is_still_water(board):
    board.apply_update({f"lane_name{i}": f"Swimmer {i}" for i in (1, 2, 4, 5, 6)})
    assert _still(board) == [3]
    assert board._still_timer.isActive()
    board.apply_update({"lane_name3": "Late entry"})
    assert _still(board) == []
    assert not board._still_timer.isActive(), "no wave, no timer"


def test_a_feed_with_no_names_claims_nothing(board):
    board.apply_update({"lane_time2": "31.20"})
    assert _still(board) == []


def test_a_running_lane_with_no_name_is_a_swimmer(board):
    board.apply_update({"lane_name1": "Roy", "lane_running3": True})
    assert 3 not in _still(board)
    assert 2 in _still(board)


def test_an_unfilled_rank_on_results_is_still_water(board):
    """`R-06`: by place, the rows past the last result are no lane at all."""
    board.set_results_mode(True)
    board.show_results(
        {
            "event": "3",
            "heat": "1",
            "lanes": [
                {"channel": 4, "place": "1", "place_int": 1, "time": "58.10",
                 "name": "Roy"},
                {"channel": 2, "place": "2", "place_int": 2, "time": "59.30",
                 "name": "Lee"},
            ],
        },
        sort="place",
    )  # fmt: skip
    assert _still(board) == [3, 4, 5, 6]


def _painted(board, qt_app, lane=3):
    """The pixels the wave changes in its row: the row grabbed without it, then
    with it, and the colours it put there."""
    from PySide6.QtGui import QColor

    board.apply_update({f"lane_name{i}": "Roy" for i in range(1, 7) if i != lane})
    qt_app.processEvents()
    row = board.rows[lane - 1]
    assert row.still
    row.still_water.hide()
    bare = row.grab().toImage()
    row.still_water.show()
    drawn = row.grab().toImage()
    left = row.lane_label.geometry().right() + 1
    colours, xs = set(), set()
    for y in range(drawn.height()):
        for x in range(drawn.width()):
            if drawn.pixel(x, y) != bare.pixel(x, y):
                colours.add(QColor(drawn.pixel(x, y)).name())
                xs.add(x)
    return row, left, colours, xs


def test_the_wave_runs_from_the_lane_number_to_the_end(board, qt_app):
    row, left, colours, xs = _painted(board, qt_app)
    assert xs, "a wave is drawn"
    assert min(xs) >= left, "never over the lane number (`L-12` pulses there)"
    # Faded at both ends: the middle is drawn brighter than the edges.
    assert len(colours) > 3


def test_on_a_wall_it_is_drawn_on_whole_pixels(board, qt_app):
    board.set_canvas((0, 0, 192, 96))
    qt_app.processEvents()
    assert board.pixel
    from PySide6.QtGui import QColor

    row, left, colours, xs = _painted(board, qt_app)
    assert len(colours) == 1, "one colour, no blur"
    # The TV's strength: 35% of the way from the row's ground to the titles' colour.
    ink, ground = QColor(row.cfg.color("th_text")), QColor(row._base_bg)
    drawn = QColor(colours.pop())
    assert drawn.red() == round(ground.red() + (ink.red() - ground.red()) * 0.35)
    assert xs and min(xs) >= left


def test_every_empty_lane_drifts_as_one(board, qt_app, monkeypatch):
    """The drift is the wall clock's, so two lanes empty at different moments sit
    in the same place; on a wall it moves a whole pixel at a time."""
    from scoreboard import still_water

    monkeypatch.setattr(still_water.time, "time", lambda: 1003.3)
    board.apply_update({"lane_name1": "Roy"})
    frames = {row.still_water._frame() for row in board.rows if row.still}
    assert len(frames) == 1
    board.set_canvas((0, 0, 192, 96))
    qt_app.processEvents()
    frame = next(row for row in board.rows if row.still).still_water._frame()
    assert frame == int(frame)
