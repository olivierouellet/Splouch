"""The order at each wall for a TV on Lap places (server/split_places.py).

A lane standing at wall N is placed among those that stopped there and those
already past it; the place goes when its clock runs again, and none is given for
the last length, whose place is the console's finish.
"""

import asyncio

import pytest

import state
import worker
from routes import displays
from split_places import SplitPlaces
from test_display_views import ID_A, _connect, server  # noqa: F401 — the fixture

TIMES = {}


def _set_option(key, value):
    return asyncio.run(
        displays.route_display_option(
            displays.OptionBody(device_id=ID_A, key=key, value=value)
        )
    )


def _packet(places, updates, running=(), expected=8, at_split=()):
    places.on_updates(
        updates,
        running=set(running),
        at_split=lambda row: row in at_split,
        expected=expected,
        hundredths=lambda row: TIMES.get(row),
    )
    return {k: v for k, v in updates.items() if k.startswith("lane_split_place")}


def test_each_lane_is_placed_at_the_wall_it_reaches():
    places = SplitPlaces()
    TIMES.update({2: 1500, 4: 1520})
    assert _packet(places, {"lane_splits2": 1}) == {"lane_split_place2": "1"}
    # Lane 2 is still standing there: it keeps first, lane 4 is second.
    assert _packet(places, {"lane_splits4": 1}) == {
        "lane_split_place2": "1",
        "lane_split_place4": "2",
    }


def test_a_faster_lane_reported_late_moves_the_others_back():
    places = SplitPlaces()
    TIMES.update({2: 1500, 4: 1520, 1: 1490})
    _packet(places, {"lane_splits2": 1})
    _packet(places, {"lane_splits4": 1})
    assert _packet(places, {"lane_splits1": 1}) == {
        "lane_split_place1": "1",
        "lane_split_place2": "2",
        "lane_split_place4": "3",
    }


def test_a_lane_already_past_the_wall_is_ahead():
    places = SplitPlaces()
    TIMES.update({3: 1400, 5: 1600})
    _packet(places, {"lane_splits3": 1})
    _packet(places, {"lane_running3": True}, running={3})
    TIMES[3] = 2900
    _packet(places, {"lane_splits3": 2})
    # Lane 3 is at its second wall: lane 5, at its first, is second there.
    assert _packet(places, {"lane_splits5": 1}) == {"lane_split_place5": "2"}


def test_the_place_goes_when_the_clock_runs_again():
    places = SplitPlaces()
    TIMES[2] = 1500
    _packet(places, {"lane_splits2": 1})
    assert _packet(places, {"lane_running2": True}, running={2}) == {
        "lane_split_place2": ""
    }
    # Gone once: nothing more to say while it swims.
    assert _packet(places, {"lane_running2": True}, running={2}) == {}


def test_no_place_for_the_last_length_or_a_console_s_own():
    places = SplitPlaces()
    TIMES.update({2: 3000, 4: 1500})
    assert _packet(places, {"lane_splits2": 2}, expected=2) == {}
    assert _packet(places, {"lane_splits4": 1}, at_split={4}) == {}


def test_a_finish_place_or_a_new_heat_takes_it_off():
    places = SplitPlaces()
    TIMES.update({2: 1500, 4: 1520})
    _packet(places, {"lane_splits2": 1})
    assert _packet(places, {"lane_place2": "1"}) == {"lane_split_place2": ""}
    _packet(places, {"lane_splits4": 1})
    updates = {}
    places.reset(updates)
    assert updates == {"lane_split_place4": ""}
    assert _packet(places, {"lane_splits4": 0}) == {}


def test_the_worker_sends_it_with_the_packet(monkeypatch):
    """`_apply_updates` adds the place to the frame the boards get (§5.1)."""
    monkeypatch.setattr(worker, "_split_places", SplitPlaces())
    monkeypatch.setattr(state, "_running_lanes", set())
    monkeypatch.setattr(state._decoder, "get_lane_time", lambda row: "15.00")
    monkeypatch.setattr(state._decoder, "lane_at_split", lambda row: False)
    monkeypatch.setattr(state, "board", {"expected_splits": 4})
    updates = {"lane_running3": False, "lane_splits3": 1}
    worker._add_split_places(updates)
    assert updates["lane_split_place3"] == "1"


# ── On the TV (Settings → Displays → TVs → Lap places) ───────────────────────


def test_a_new_tv_shows_only_the_console_s_places(server):  # noqa: F811
    ws = _connect()
    assert ws.sent[0]["data"]["split_places"] == "off"
    ws.sent.clear()
    assert _set_option("split_places", "on") == {"ok": True}
    assert ws.sent[0]["data"]["split_places"] == "on"


@pytest.mark.parametrize("code", ["en", "fr", "es"])
def test_the_lap_places_choice_is_translated(code):
    strings = state.settings_strings(code)
    for key in ("tvs_split_places", "tvs_split_places_off", "tvs_split_places_on"):
        assert strings.get(key), f"{code} missing {key}"


@pytest.fixture
def board(qt_app):
    from scoreboard.board import BoardWindow
    from scoreboard.theme import Config

    window = BoardWindow(Config({"num_lanes": 6}))
    window.resize(1280, 720)
    yield window
    window.close()


def test_the_board_shows_the_order_at_the_wall_when_on(board):
    """In the place's cell while the lane stands at the wall, and never as its
    finish: no podium tint, nothing for the heat being over to count."""
    board.apply_update({"lane_name2": "Roy", "lane_running2": False})
    board.apply_update({"lane_splits2": 1, "lane_split_place2": "3"})
    row = board.rows[1]
    assert row.place_label.text() == "", "off: only the console's places"
    board.set_split_places("on")
    assert row.place_label.text() == "3"
    assert row.podium_place() is None
    board.apply_update({"lane_split_place2": ""})
    assert row.place_label.text() == ""


def test_the_app_hands_lap_places_to_the_board(qt_app, monkeypatch):
    from scoreboard.app import ScoreboardApp
    from scoreboard.client import ServerLink

    monkeypatch.setattr(ServerLink, "start", lambda self: None)
    app = ScoreboardApp("http://127.0.0.1:1", fullscreen=False)
    try:
        app._on_frame("display_view", {"view": "live", "split_places": "on"})
        assert app.window.split_places
        assert app.window.rows[0].split_places
    finally:
        app.link.stop()
