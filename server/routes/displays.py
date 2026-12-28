"""Settings → Displays → TVs: every Qt display that has registered, by its ID.

A TV sends a `device_id` in `register` (docs/api.md §2) — a UUID it made up on
first launch and keeps (scoreboard/identity.py). The server keeps one entry per
ID in `settings["displays"]`, so a TV keeps its name across reboots and meets,
and lists the ones not connected right now too, so a TV left in the cupboard can
be forgotten.

A display too old to send an ID still shows under Network and Update; it just
cannot be listed here until it is updated.
"""

import re
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import bus
import meet_data
import state
from web import ActionResult, render, require_login

router = APIRouter(tags=["Displays"])

_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# What a TV can show, in Settings order. A view the meet cannot feed is not offered
# (available_views), but a TV already on one keeps it and says why it is empty
# (view_ready).
VIEWS = ("live", "results", "next", "schedule")
# Each TV's own choices beside its view, with what they may be. A new TV takes the
# pool's value for each once, when it first registers (`_pool_default`).
OPTIONS = {
    "lane_direction": ("up", "down"),
    "results_sort": ("lane", "place"),
    # The header's event name: long, or the Schedule's short words for a small TV
    # where the long one comes out small. No pool setting: every TV starts short.
    "event_name": ("long", "short"),
    # The time cell: the time only, or the club, time, gap and place in turn on
    # three columns — for a TV too narrow for six. No pool setting: every TV
    # starts off.
    "alternate": ("off", "on"),
    # The face the board draws on an LED wall's canvas, once its rows are too short
    # for the theme's fonts — scoreboard/theme.py PIXEL_FACES. No pool setting:
    # every TV starts on Silkscreen.
    "pixel_font": ("silkscreen", "tiny5", "pixelify"),
    # A name too long for its row: kept whole and shrunk ('off'), or with the first
    # name or the last name cut to initials. No pool setting: every TV starts off.
    "short_names": ("off", "first", "last"),
    # A swimming lane's time cell: the race clock running in it, as the browser
    # board has it, or only its last split — the header's clock alone running —
    # turning with its lap count. No pool setting: every TV starts running.
    "lane_times": ("running", "splits"),
    # A lane standing at a wall: no place but the console's ('off'), or its order
    # there as the Pi works it out (`split_places.py`). No pool setting: every TV
    # starts off.
    "split_places": ("off", "on"),
}
# A TV's canvas: the rectangle of its screen the board draws in, for an LED wall
# whose sending card shows one part of the HDMI picture. Pixels of the TV's own
# output; up to 8K, and no smaller than a single 16×16 panel.
CANVAS_MIN = 16
CANVAS_MAX = 7680
# The sizes Settings offers, as width × height: common tilings of 64×32 panels.
CANVAS_PRESETS = ((128, 64), (192, 96), (256, 128), (320, 160), (384, 192), (512, 256))
# How long Identify keeps the TV's clock green.
IDENTIFY_SECONDS = 10
NAME_MAX = 40
# How many TVs nobody has named, and that are not connected, settings.json keeps.
# `register` is unauthenticated LAN input, so without a cap a script sending fresh
# UUIDs grew the file without end. A named TV, or a connected one, is never dropped.
UNNAMED_MAX = 20


def available_views() -> list[str]:
    """The views this meet can feed. Next heat and Schedule need a meet file. Results needs a console that times
    (`console_state()['timed']`, the phones' `A-11`): with none, no result ever
    arrives. Read off the operator's console, not a test replay standing in for
    it, so a replay cannot offer Results on a manual meet for its duration."""
    decoder = state._test_saved_decoder or state._decoder
    views = ["live"]
    if getattr(decoder, "requires_serial", True):
        views.append("results")
    # Next heat and Schedule need start lists to show what comes.
    if meet_data.heat_order():
        views += ["next", "schedule"]
    return views


def _pool_default(key: str) -> str:
    """The pool's value for an option, from Displays → Appearance. The event name,
    the time cell, the LED font, short names, lane times and lap places have none
    there: a TV starts short, not alternating, on Silkscreen, with names whole,
    running, and no place at a wall but the console's."""
    if key == "event_name":
        return "short"
    if key == "alternate":
        return "off"
    if key == "pixel_font":
        return "silkscreen"
    if key == "short_names":
        return "off"
    if key == "lane_times":
        return "running"
    if key == "split_places":
        return "off"
    source = "board_lane_direction" if key == "lane_direction" else key
    value = state.settings.get(source, OPTIONS[key][0])
    return value if value in OPTIONS[key] else OPTIONS[key][0]


def option_of(device_id: str, key: str) -> str:
    entry = state.settings.get("displays", {}).get(device_id) or {}
    value = entry.get(key)
    return value if value in OPTIONS[key] else _pool_default(key)


def canvas_of(device_id: str) -> dict | None:
    """This TV's canvas as {x, y, width, height}, or None for its whole screen."""
    entry = state.settings.get("displays", {}).get(device_id) or {}
    canvas = entry.get("canvas")
    if not isinstance(canvas, dict):
        return None
    try:
        box = {key: int(canvas[key]) for key in ("x", "y", "width", "height")}
    except (KeyError, TypeError, ValueError):
        return None
    return box if _canvas_ok(**box) else None


def _canvas_ok(x: int, y: int, width: int, height: int) -> bool:
    return (
        CANVAS_MIN <= width <= CANVAS_MAX
        and CANVAS_MIN <= height <= CANVAS_MAX
        and 0 <= x <= CANVAS_MAX - width
        and 0 <= y <= CANVAS_MAX - height
    )


def view_of(device_id: str) -> str:
    """The view this TV is on — kept even while the meet cannot feed it."""
    entry = state.settings.get("displays", {}).get(device_id) or {}
    view = entry.get("view", "live")
    return view if view in VIEWS else "live"


def view_ready(device_id: str) -> bool:
    """False while the TV's view has nothing to feed it: Results with no timing
    console, Next heat with no meet file. The TV then says which and turns its
    clock red, rather than being moved off a view that will be wanted again —
    moved to Live, every TV would need setting again after the next upload."""
    return view_of(device_id) in available_views()


async def send_view(sockets, device_id: str) -> None:
    """Tell a TV which view to show. Going to Live, the board follows — the
    TV dropped it while on another view, and frames are partial (§5.1)."""
    view = view_of(device_id)
    frame = {
        "view": view,
        "ready": view_ready(device_id),
        **{key: option_of(device_id, key) for key in OPTIONS},
        "canvas": canvas_of(device_id),
    }
    for ws in list(sockets):
        await bus.manager.send(ws, "display_view", frame)
        if view == "live" and state.board:
            await bus.manager.send(ws, "update_scoreboard", dict(state.board))


def tell_views() -> None:
    """What feeds the views may have changed: every connected TV not on Live
    hears whether its view is ready now. Called when the console changes, and
    once a meet load or unload has settled (`meet_data.meet_changed`) — not
    mid-load, when the meet is briefly empty. Any thread."""
    for device_id, sockets in list(state._display_sockets.items()):
        if sockets and view_of(device_id) != "live":
            bus.submit(send_view(set(sockets), device_id))


async def register_display(ws, client: dict, payload: dict) -> str | None:
    """Note a TV's ID on its connection, and remember the TV.

    Called by `app.ws_scoreboard` on `register`, which then sends the TV its
    view. An ID that is not a UUID is ignored — the frame is unauthenticated LAN
    input, and the ID becomes a key in settings.json. Settings are written only
    for a new TV or a new hostname, not on every reconnect. Returns the ID, or
    ``None`` when there is none.
    """
    device_id = str(payload.get("device_id", "")).strip().lower()
    if not _ID.match(device_id):
        return None
    client["device_id"] = device_id
    state._display_sockets.setdefault(device_id, set()).add(ws)
    displays = state.settings.setdefault("displays", {})
    entry = displays.get(device_id)
    hostname = client.get("hostname", "")
    if entry is None:
        _drop_unnamed(displays, keep=UNNAMED_MAX - 1)
        entry = displays[device_id] = {"name": "", "hostname": hostname, "view": "live"}
        changed = True
    else:
        changed = entry.get("hostname") != hostname
        entry["hostname"] = hostname
    # Copied, not followed: the TV keeps these when the pool's change later.
    for key in OPTIONS:
        if entry.get(key) not in OPTIONS[key]:
            entry[key] = _pool_default(key)
            changed = True
    if changed:
        await state.save_settings_async()
    return device_id


def _drop_unnamed(displays: dict, keep: int) -> None:
    """Forget the oldest unnamed, unconnected TVs until *keep* are left. Oldest is
    first registered: settings.json keeps the order it was written in."""
    idle = [
        device_id
        for device_id, entry in displays.items()
        if not (entry or {}).get("name") and device_id not in state._display_sockets
    ]
    for device_id in idle[: max(0, len(idle) - keep)]:
        del displays[device_id]


def unregister_display(ws, client: dict) -> None:
    """Drop a closed connection from its TV's sockets."""
    device_id = client.get("device_id")
    sockets = state._display_sockets.get(device_id) if device_id else None
    if device_id is None or sockets is None:
        return
    sockets.discard(ws)
    if not sockets:
        del state._display_sockets[device_id]
        state._identify_until.pop(device_id, None)


def _identify_left(device_id: str) -> int:
    """Seconds of Identify left on this TV, 0 when it is not identifying."""
    until = state._identify_until.get(device_id)
    if until is None:
        return 0
    left = until - time.monotonic()
    if left <= 0:
        del state._identify_until[device_id]
        return 0
    return int(left + 0.999)


def display_rows() -> list[dict]:
    """Every known TV, connected ones first, then by name.

    Connection details come from `_scoreboard_clients`: the IP and version of
    the first connection, and how many there are — more than one is a cloned
    SD card.
    """
    connections: dict[str, list[dict]] = {}
    for client in state._scoreboard_clients.values():
        if client.get("device_id"):
            connections.setdefault(client["device_id"], []).append(client)
    rows = []
    for device_id, entry in state.settings.get("displays", {}).items():
        conns = connections.get(device_id, [])
        first = conns[0] if conns else {}
        rows.append(
            {
                "device_id": device_id,
                "name": entry.get("name", ""),
                "hostname": first.get("hostname") or entry.get("hostname", ""),
                "ip": first.get("ip", ""),
                "version": first.get("version", ""),
                "connected": bool(conns),
                "copies": len(conns),
                "identify_left": _identify_left(device_id) if conns else 0,
                "view": view_of(device_id),
                "ready": view_ready(device_id),
                **{key: option_of(device_id, key) for key in OPTIONS},
                "canvas": canvas_of(device_id),
            }
        )
    rows.sort(
        key=lambda r: (not r["connected"], str(r["name"] or r["hostname"]).lower())
    )
    return rows


def _unlisted() -> int:
    """Native displays connected without an ID — too old to be listed."""
    return sum(
        1
        for c in state._scoreboard_clients.values()
        if c.get("role") and not c.get("device_id")
    )


@router.get("/displays_fragment", dependencies=[Depends(require_login)])
async def route_displays_fragment(request: Request):
    # async: reads the connection tables the WebSocket handlers write, on the
    # same loop, so a connect cannot land mid-iteration.
    return render(
        request,
        "settings/fetched/displays.html",
        displays=display_rows(),
        views=available_views(),
        VIEWS=VIEWS,
        canvas_presets=CANVAS_PRESETS,
        unlisted=_unlisted(),
        t=state.settings_strings(state.ui_locale(request)),
    )


class DisplayRef(BaseModel):
    device_id: str


class IdentifyBody(DisplayRef):
    active: bool = True


class NameBody(DisplayRef):
    name: str = ""


class ViewBody(DisplayRef):
    view: str


class OptionBody(DisplayRef):
    key: str
    value: str


class CanvasBody(DisplayRef):
    """A width or height of 0 means the whole screen."""

    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0


def _not_found():
    return JSONResponse({"error": "No such display."}, status_code=404)


@router.post(
    "/display_identify",
    response_model=ActionResult,
    dependencies=[Depends(require_login)],
)
async def route_display_identify(body: IdentifyBody):
    """Turn a TV's clock green for `IDENTIFY_SECONDS`, or stop early.

    Allowed mid-race: it changes only the colour of the wall clock. The TV runs
    its own timer, so it goes back to normal even if the link drops.
    """
    sockets = state._display_sockets.get(body.device_id)
    if not sockets:
        return JSONResponse(
            {"error": "This display is not connected."}, status_code=409
        )
    if body.active:
        state._identify_until[body.device_id] = time.monotonic() + IDENTIFY_SECONDS
        data = {"active": True, "seconds": IDENTIFY_SECONDS}
    else:
        state._identify_until.pop(body.device_id, None)
        data = {"active": False}
    for ws in list(sockets):
        await bus.manager.send(ws, "identify", data)
    return {"ok": True}


@router.post(
    "/display_view",
    response_model=ActionResult,
    dependencies=[Depends(require_login)],
)
async def route_display_view(body: ViewBody):
    """Put a TV on Live or Results. Allowed mid-race, as Identify is; a TV not
    connected takes it on its next connect."""
    entry = state.settings.get("displays", {}).get(body.device_id)
    if entry is None:
        return _not_found()
    if body.view not in available_views():
        return JSONResponse(
            {"error": "This meet cannot show that view."}, status_code=409
        )
    entry["view"] = body.view
    await state.save_settings_async()
    sockets = state._display_sockets.get(body.device_id)
    if sockets:
        await send_view(set(sockets), body.device_id)
    return {"ok": True}


@router.post(
    "/display_option",
    response_model=ActionResult,
    dependencies=[Depends(require_login)],
)
async def route_display_option(body: OptionBody):
    """Set one of a TV's own choices (`OPTIONS`). Allowed mid-race, as the view
    is."""
    entry = state.settings.get("displays", {}).get(body.device_id)
    if entry is None:
        return _not_found()
    if body.value not in OPTIONS.get(body.key, ()):
        return JSONResponse({"error": "Not a choice for this."}, status_code=409)
    entry[body.key] = body.value
    await state.save_settings_async()
    sockets = state._display_sockets.get(body.device_id)
    if sockets:
        await send_view(set(sockets), body.device_id)
    return {"ok": True}


@router.post(
    "/display_canvas",
    response_model=ActionResult,
    dependencies=[Depends(require_login)],
)
async def route_display_canvas(body: CanvasBody):
    """Set the part of a TV's screen the board draws in, or give it the whole
    screen back. Allowed mid-race, as the view is: it is set while fitting a wall,
    and a wrong rectangle shows at once on the wall."""
    entry = state.settings.get("displays", {}).get(body.device_id)
    if entry is None:
        return _not_found()
    if body.width == 0 or body.height == 0:
        entry.pop("canvas", None)
    elif _canvas_ok(body.x, body.y, body.width, body.height):
        entry["canvas"] = {
            "x": body.x,
            "y": body.y,
            "width": body.width,
            "height": body.height,
        }
    else:
        return JSONResponse(
            {
                "error": f"A screen area is {CANVAS_MIN} to {CANVAS_MAX} pixels "
                "each way, inside the picture."
            },
            status_code=409,
        )
    await state.save_settings_async()
    sockets = state._display_sockets.get(body.device_id)
    if sockets:
        await send_view(set(sockets), body.device_id)
    return {"ok": True}


@router.post(
    "/display_name",
    response_model=ActionResult,
    dependencies=[Depends(require_login)],
)
async def route_display_name(body: NameBody):
    entry = state.settings.get("displays", {}).get(body.device_id)
    if entry is None:
        return _not_found()
    entry["name"] = " ".join(body.name.split())[:NAME_MAX]
    await state.save_settings_async()
    return {"ok": True}


@router.post(
    "/display_forget",
    response_model=ActionResult,
    dependencies=[Depends(require_login)],
)
async def route_display_forget(body: DisplayRef):
    """Drop a TV that is not connected. A connected one would only come back."""
    displays = state.settings.get("displays", {})
    if body.device_id not in displays:
        return _not_found()
    if state._display_sockets.get(body.device_id):
        return JSONResponse({"error": "This display is connected."}, status_code=409)
    del displays[body.device_id]
    await state.save_settings_async()
    return {"ok": True}


meet_data.meet_change_hooks.append(tell_views)
