"""`/ws/scoreboard` takes unauthenticated LAN input: a malformed frame is ignored.

It used to raise in the handler (`.get` on a list, `int("x")`, `int(Infinity)`),
which dropped that client's socket with a traceback in the log.
"""

import asyncio

import pytest
from fastapi import WebSocketDisconnect

import app
import state


class _Socket:
    """Just what `ws_scoreboard` and the bus use of a WebSocket."""

    headers: dict = {}
    client = None
    session: dict = {}

    def __init__(self, *frames):
        self.inbox = list(frames)
        self.sent: list = []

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


def _run(monkeypatch, *frames):
    """Feed *frames* then a ping; what reached the worker, and whether it answered."""
    monkeypatch.setattr(state, "main_thread", object())  # no worker for this test
    monkeypatch.setattr(app, "send_event_info", lambda: None)
    queued: list = []
    monkeypatch.setattr(state._worker_cmds, "put", queued.append)
    ws = _Socket(*frames, {"event": "ping"})
    asyncio.run(app.ws_scoreboard(ws))  # ty: ignore[invalid-argument-type]
    return queued, {"event": "pong", "data": None} in ws.sent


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
    queued, answered = _run(monkeypatch, frame)
    assert queued == []
    assert answered, "the socket stopped reading at the bad frame"


def test_a_well_formed_command_still_goes_to_the_worker(monkeypatch):
    frame = {"event": "adjust_splits", "data": {"lane": "3", "delta": -1}}
    queued, answered = _run(monkeypatch, frame)
    assert len(queued) == 1 and answered
