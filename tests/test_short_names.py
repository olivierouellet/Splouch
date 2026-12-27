"""Short names: a swimmer's name too long for its row, with the first name or
the last name cut to initials — Settings → Displays → TVs → Names,
`display_view` → `short_names`.

The server sends the first name on its own (`lane_first<i>`, and `first` in the
results and next-heat lanes), read from the meet file, so a compound name is
never split by guesswork; the TV shortens only a name that does not fit at the
row's size. Qt tests skip without PySide6.
"""

import asyncio

import pytest

import state
from meet_data import _build_results_snapshot, _get_next_heats, send_event_info
from routes import displays
from test_display_views import ID_A, _connect, server  # noqa: F401 — the fixture
from test_lenex_rounds import finals, pi  # noqa: F401 — the fixtures


@pytest.mark.parametrize(
    "name, first, style, short",
    [
        ("Julie Tremblay", "Julie", "first", "J. Tremblay"),
        ("Julie Tremblay", "Julie", "last", "Julie T."),
        ("Marie-Ève Côté", "Marie-Ève", "first", "M-È Côté"),
        ("Anne Marie Roy", "Anne Marie", "first", "A M Roy"),
        ("Marie-Ève Anne Roy", "Marie-Ève Anne", "first", "M-È A Roy"),
        ("Lou van den Hoogenband", "Lou", "first", "L. van den Hoogenband"),
        ("Julie Tremblay", "Julie", "off", ""),
        ("Aqua Club A", "", "first", ""),  # a relay: no first name
        ("Julie Tremblay", "Anne", "first", ""),  # not the start of the name
        ("Julie", "Julie", "last", ""),  # nothing after the first name
    ],
)
def test_short_name(name, first, style, short):
    pytest.importorskip("PySide6")
    from scoreboard.board import short_name

    assert short_name(name, first, style) == short


def test_the_live_frames_carry_the_first_name(pi, monkeypatch, finals):  # noqa: F811
    state.set_lenex(finals)
    monkeypatch.setattr(state._decoder, "last_event_sent", (15, 1))
    sent = []
    monkeypatch.setattr("meet_data.bus.emit", lambda ns, ev, d: sent.append(d))
    monkeypatch.setattr("meet_data.relay.relay_emit", lambda ev, d: None)
    send_event_info()
    row = 4 - state.first_lane() + 1
    assert sent[0][f"lane_name{row}"] == "Jane Smith"
    assert sent[0][f"lane_first{row}"] == "Jane"
    assert sent[0]["lane_first1"] == "", "an empty lane"


def test_next_heats_carry_the_first_name(pi, monkeypatch, finals):  # noqa: F811
    state.set_lenex(finals)
    heat = next(h for h in _get_next_heats(1, 1) if h["event"] == 15)
    jane = next(s for s in heat["swimmers"] if s["name"] == "Jane Smith")
    assert jane["first"] == "Jane"


def test_the_results_carry_the_first_name(pi, monkeypatch, finals):  # noqa: F811
    state.set_lenex(finals)
    monkeypatch.setattr(state._decoder, "last_event_sent", (15, 1))
    row = 4 - state.first_lane() + 1
    monkeypatch.setattr(
        state._decoder, "get_lane_time", lambda ch: "1:00.10" if ch == row else ""
    )
    monkeypatch.setattr(state._decoder, "get_lane_place", lambda ch: "1")
    lanes = _build_results_snapshot()["lanes"]
    assert lanes[0]["first"] == "Jane"


def _set_option(key, value):
    return asyncio.run(
        displays.route_display_option(
            displays.OptionBody(device_id=ID_A, key=key, value=value)
        )
    )


def test_a_new_tv_keeps_names_whole(server):  # noqa: F811
    ws = _connect()
    assert ws.sent[0]["data"]["short_names"] == "off"


def test_the_choice_reaches_the_tv(server):  # noqa: F811
    ws = _connect()
    ws.sent.clear()
    assert _set_option("short_names", "last") == {"ok": True}
    assert ws.sent[0]["data"]["short_names"] == "last"
    assert _set_option("short_names", "middle").status_code == 409


@pytest.mark.parametrize("code", ["en", "fr", "es"])
def test_the_names_choice_is_translated(code):
    strings = state.settings_strings(code)
    assert strings.get("tvs_names") and strings.get("tvs_names_full")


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


LONG = "Anne-Sophie Vandenbroucke-Mortensen"


def _names(board):
    board.apply_update(
        {
            "current_event": "1",
            "lane_name1": LONG,
            "lane_first1": "Anne-Sophie",
            "lane_name2": "Lee Jun",
            "lane_first2": "Lee",
        }
    )


def test_off_keeps_the_whole_name(board, qt_app):
    """Shrunk, and on a wall cut with `…`, but never initials."""
    _names(board)
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    shown = board.rows[0].name_label.displayed_text()
    assert shown.startswith("Anne-Sophie")
    assert "." not in shown


@pytest.mark.parametrize(
    "style, short",
    [("first", "A-S Vandenbroucke-Mortensen"), ("last", "Anne-Sophie V.")],
)
def test_a_long_name_is_shortened(board, qt_app, style, short):
    _names(board)
    board.set_name_style(style)
    board.set_canvas((0, 0, 384, 192))
    _settle(qt_app)
    shown = board.rows[0].name_label.displayed_text()
    assert shown == short or (shown.endswith("…") and short.startswith(shown[:-1]))
    assert board.rows[0].name_label.text() == LONG, "the full name is kept"


def test_a_name_that_fits_stays_whole(board, qt_app):
    _names(board)
    board.set_name_style("first")
    board.set_canvas((0, 0, 384, 192))
    _settle(qt_app)
    assert board.rows[1].name_label.displayed_text() == "Lee Jun"


def test_a_small_tv_shortens_too(board, qt_app):
    """Smooth fonts, no wall: a name too long at the row's size is still cut."""
    _names(board)
    board.set_name_style("last")
    board.set_canvas((0, 0, 560, 315))
    board.set_columns_visible(True, animate=False)  # mid-race: the times are open
    _settle(qt_app)
    assert not board.pixel
    assert board.rows[0].name_label.displayed_text() == "Anne-Sophie V."


def test_the_next_heat_list_shortens(board, qt_app):
    board.set_name_style("last")
    board.set_view_mode("next")
    board.show_next(
        {
            "heats": [
                {
                    "event": 2,
                    "heat": 1,
                    "swimmers": [{"lane": 1, "name": LONG, "first": "Anne-Sophie"}],
                }
            ]
        }
    )
    board.set_canvas((0, 0, 192, 96))
    _settle(qt_app)
    assert board.rows[0].name_label.displayed_text() == "Anne-Sophie V."


def test_the_app_hands_the_choice_to_the_board(qt_app, monkeypatch):
    from scoreboard.app import ScoreboardApp
    from scoreboard.client import ServerLink

    monkeypatch.setattr(ServerLink, "start", lambda self: None)
    app = ScoreboardApp("http://127.0.0.1:1", fullscreen=False)
    try:
        app._on_frame("display_view", {"view": "live", "short_names": "first"})
        assert app.window.name_style == "first"
        assert app.window.rows[0].name_style == "first"
    finally:
        app.link.stop()
