"""`/ws/scoreboard`: open to every LAN client, its commands gated by role.

A malformed frame is ignored: it used to raise in the handler (`.get` on a list,
`int("x")`, `int(Infinity)`), which dropped that client's socket with a traceback.

The heat and operator commands need a signed-in user with the page that sends them
(docs/api.md §2). Until they did, any phone on the venue's Wi-Fi could step the
heat, clear the boards or change a lane's lap count.
"""

import asyncio

import pytest
from fastapi import WebSocketDisconnect

import app
import state
import web


@pytest.fixture(autouse=True)
def _accounts(monkeypatch):
    monkeypatch.setattr(state, "settings", {**state.settings, "username": "score"})
    monkeypatch.setattr(state, "save_settings", lambda: None)
    state.set_password("owner-pw")
    state.settings["users"] = []
    state.add_user("deck", "deck-pw", ["operator"])
    state.add_user("desk", "desk-pw", ["manual"])


def _session(user):
    return {"user": user, "cred": web.credentials_stamp(user)}


class _Socket:
    """Just what `ws_scoreboard` and the bus use of a WebSocket."""

    headers: dict = {}
    client = None

    def __init__(self, *frames, session=None):
        self.inbox = list(frames)
        self.sent: list = []
        self.session = session or {}

    async def accept(self):
        pass

    async def close(self, code=1000):
        pass

    async def send_json(self, msg):
        self.sent.append(msg)

    async def send_text(self, text):
        pass

    async def receive_json(self):
        if self.inbox:
            return self.inbox.pop(0)
        raise WebSocketDisconnect


def _run(monkeypatch, *frames, user="score"):
    """Feed *frames* then a ping as *user* (None: not signed in); what reached the
    worker, and every frame the socket sent back."""
    monkeypatch.setattr(state, "main_thread", object())  # no worker for this test
    monkeypatch.setattr(app, "send_event_info", lambda: None)
    queued: list = []
    monkeypatch.setattr(state._worker_cmds, "put", queued.append)
    monkeypatch.setattr(app.bus, "emit", lambda *a, **k: None)
    session = _session(user) if user else {}
    ws = _Socket(*frames, {"event": "ping"}, session=session)
    asyncio.run(app.ws_scoreboard(ws))  # ty: ignore[invalid-argument-type]
    return queued, ws.sent


def _answered(sent):
    return {"event": "pong", "data": None} in sent


def _refused(sent):
    return [m["data"]["command"] for m in sent if m["event"] == "not_allowed"]


@pytest.mark.parametrize(
    "frame",
    [
        [1, 2],
        "text",
        {"event": "adjust_splits", "data": [1]},
        {"event": "adjust_splits", "data": {"lane": "x", "delta": 1}},
        {"event": "adjust_splits", "data": {"lane": 1, "delta": float("inf")}},
        {"event": "goto_heat", "data": {"event": None, "heat": "2"}},
        {"event": "register", "data": "kiosk"},
    ],
)
def test_a_malformed_frame_is_ignored(monkeypatch, frame):
    queued, sent = _run(monkeypatch, frame)
    assert queued == []
    assert _answered(sent), "the socket stopped reading at the bad frame"


def test_a_well_formed_command_still_goes_to_the_worker(monkeypatch):
    frame = {"event": "adjust_splits", "data": {"lane": "3", "delta": -1}}
    queued, sent = _run(monkeypatch, frame)
    assert len(queued) == 1 and _answered(sent)


HEAT = [{"event": e, "data": {}} for e in ("next_heat", "prev_heat", "clear_heat")]
HEAT.append({"event": "goto_heat", "data": {"event": 1, "heat": 1}})
LAPS = {"event": "adjust_splits", "data": {"lane": 1, "delta": 1}}


def test_a_client_not_signed_in_cannot_drive_the_board(monkeypatch):
    frames = [
        *HEAT,
        LAPS,
        {"event": "set_columns", "data": {"hidden": True}},
        {"event": "set_overlay", "data": {"active": True}},
    ]
    queued, sent = _run(monkeypatch, *frames, user=None)
    assert queued == []
    assert _refused(sent) == [f["event"] for f in frames]
    assert _answered(sent), "a refusal must not close the socket"


def test_each_page_s_commands_need_that_page(monkeypatch):
    queued, sent = _run(monkeypatch, *HEAT, LAPS, user="deck")  # Operator only
    assert len(queued) == 1 and _refused(sent) == [f["event"] for f in HEAT]
    queued, sent = _run(monkeypatch, *HEAT, LAPS, user="desk")  # Manual only
    assert len(queued) == 4 and _refused(sent) == ["adjust_splits"]


def test_the_kiosk_may_take_the_overlay_down_without_a_session(monkeypatch):
    """The Qt display hides it when a race starts and says so, and has no session."""
    down = {"event": "set_overlay", "data": {"active": False}}
    _, sent = _run(monkeypatch, down, user=None)
    assert _refused(sent) == []
    assert state._overlay_active is False


def test_the_kiosk_s_own_frames_need_no_session(monkeypatch):
    frames = [
        {"event": "register", "data": {"role": "kiosk"}},
        {"event": "update_log", "data": {"text": "x"}},
    ]
    _, sent = _run(monkeypatch, *frames, user=None)
    assert _refused(sent) == []


def test_a_password_change_stops_the_commands_at_once(monkeypatch):
    session = _session("deck")
    state.update_user("deck", password="new-pw")
    monkeypatch.setattr(state, "main_thread", object())
    monkeypatch.setattr(app, "send_event_info", lambda: None)
    queued: list = []
    monkeypatch.setattr(state._worker_cmds, "put", queued.append)
    ws = _Socket(LAPS, session=session)
    asyncio.run(app.ws_scoreboard(ws))  # ty: ignore[invalid-argument-type]
    assert queued == [] and _refused(ws.sent) == ["adjust_splits"]
