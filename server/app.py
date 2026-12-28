#! /usr/bin/python3
import asyncio
import datetime
import glob
import os
import time
import traceback
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

import bus
import hardware
import state
from meet_data import _get_next_heats, results_shown, send_event_info
from routes.appearance import router as appearance_router
from routes.debug import router as debug_router
from routes.displays import (
    register_display,
    router as displays_router,
    send_view,
    unregister_display,
)
from routes.dropbox import router as dropbox_router
from routes.help import router as help_router
from routes.i18n import router as i18n_router
from routes.meet import router as meet_router
from routes.mm_database import router as mm_database_router
from routes.network import router as network_router
from routes.qr import router as qr_router
from routes.scoreboard import router as scoreboard_router
from routes.settings import router as settings_router
from routes.system import router as system_router
from routes.update import router as update_router
from web import (
    CrossSiteRequest,
    NotAllowed,
    NotAuthenticated,
    credentials_stamp,
    has_role,
    local_host,
    render,
    require_login,
    ws_guard,
)
from worker import (
    _worker_adjust_splits,
    _worker_clear_heat,
    _worker_goto_heat,
    _worker_next_heat,
    _worker_prev_heat,
    main_thread_worker,
)

# Per-install, generated into the data dir on first run — never a constant here.
# This repo is public, so a literal key would be the same published key on every
# Pi, and `require_login` trusts nothing but the signature: knowing it is enough
# to mint an admin session on any install without the password.
SECRET_KEY = state.session_secret()


async def _meet_live_watchdog():
    """Publish `meet_live` whenever the console link starts or stops feeding.

    Runs on the event loop rather than in the serial worker: the worker only ticks
    while its port is open, so a dead port would never report itself dead. Only
    transitions are broadcast — a client learns the current value from the burst
    ws_scoreboard sends on connect.

    Packet arrival is the measure for every wired console, but it is the wrong one
    for a console that has no packets. A decoder may therefore answer for itself via
    `is_live`; None means "ask the packet clock" and is what all five wired decoders
    return. During a test session the recording is the source, so the packet clock
    rules again whatever console happens to be configured.
    """
    while True:
        declared = None if state._test_session else state._decoder.is_live
        live = (
            declared
            if declared is not None
            else (time.monotonic() - state._last_packet_at) < state.MEET_LIVE_STALE
        )
        if live != state._meet_live:
            state._meet_live = live
            for channel in ("/scoreboard", "/results"):
                bus.emit(channel, "meet_live", {"live": live})
        await asyncio.sleep(1)


def _reload_last_meet(load_meet_file):
    """Reopen the meet file that was loaded when the server last stopped. Parsing a
    large Lenex file takes a while on a Pi, so it runs off the event loop."""
    last = state.settings.get("last_meet_file", "")
    if last:
        path = os.path.join(state.MEET_FOLDER, last)
        if os.path.isfile(path):
            load_meet_file(path)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Capture the event loop so the serial worker thread can broadcast onto it.
    bus.set_loop(asyncio.get_running_loop())
    state.install_log_capture()
    import relay
    from console_decoders import load_custom_decoders
    from routes import dropbox, mm_database
    from routes.network import start_watch
    from routes.settings import _load_meet_file

    state.load_settings()
    load_custom_decoders(state.CUSTOM_DECODERS_FOLDER)
    relay.start()
    start_watch()
    hardware.start()
    _register_locale_aliases()
    await asyncio.to_thread(_reload_last_meet, _load_meet_file)
    # After the meet is back: a file dropped while the server was down is read
    # against it, not refused for want of one.
    dropbox.start()
    mm_database.start()
    _watchdog = asyncio.create_task(_meet_live_watchdog())
    try:
        yield
    finally:
        _watchdog.cancel()


class _LanHostsOnly:
    """Refuse any request or socket whose Host is not a name only the LAN uses.

    Pure ASGI so it covers the WebSockets too — they are what DNS rebinding is
    after: `/ws/scoreboard` drives the board for anyone the Origin check lets
    through, and under rebinding the attacker's page *is* same-origin (see
    `web.local_host`). Outermost, so nothing below it ever sees such a request.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            host = dict(scope.get("headers") or []).get(b"host", b"")
            extra = state.settings.get("allowed_hosts") or ()
            if not local_host(host.decode("latin-1"), extra):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse(
                        "Unknown host. Open this Pi by its .local name or address "
                        "(or list the name under allowed_hosts in settings.json).",
                        status_code=421,
                    )(scope, receive, send)
                return
        await self.app(scope, receive, send)


# Built-in docs are disabled here and re-served below behind `require_login`, so
# the OpenAPI schema and Swagger/ReDoc UIs are only reachable once signed in.
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY)
app.add_middleware(_LanHostsOnly)
app.mount("/static", StaticFiles(directory=state.STATIC_DIR), name="static")

app.include_router(i18n_router)
app.include_router(help_router)
app.include_router(scoreboard_router)
app.include_router(meet_router)
app.include_router(settings_router)
app.include_router(debug_router)
app.include_router(system_router)
app.include_router(update_router)
app.include_router(network_router)
app.include_router(appearance_router)
app.include_router(displays_router)
app.include_router(qr_router)
app.include_router(dropbox_router)
app.include_router(mm_database_router)


@app.exception_handler(NotAuthenticated)
async def _redirect_to_login(request: Request, exc: NotAuthenticated):
    # Back to the page asked for once signed in: someone given only /mm bookmarks
    # /mm, and landing on a Settings panel they may not open would be a dead end.
    if request.method == "GET":
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?{urlencode({'next': nxt})}", status_code=303)
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(NotAllowed)
async def _refuse_not_allowed(request: Request, exc: NotAllowed):
    resp = render(
        request, "login.html", not_allowed=True, user=request.session.get("user")
    )
    resp.status_code = 403
    return resp


@app.exception_handler(CrossSiteRequest)
async def _refuse_cross_site(request: Request, exc: CrossSiteRequest):
    # Not a redirect: following one would be the same request again from the same
    # place. The operator sees this only if another site sent them here.
    return JSONResponse(
        {"ok": False, "error": "Cross-site request refused."}, status_code=403
    )


@app.exception_handler(RequestValidationError)
async def _on_validation_error(request: Request, exc: RequestValidationError):
    """Return request-body validation failures in the app's ``{ok, error}`` shape.

    The JSON front-end reads ``d.ok`` / ``d.error`` off a parsed body and never
    inspects the HTTP status, so reshaping FastAPI's default ``{detail: [...]}``
    here lets endpoints push validation into their Pydantic models while the
    friendly single-line error the UI shows stays intact. ``detail`` is kept for
    API/`/docs` consumers.
    """
    errors = exc.errors()
    error = "Invalid request."
    if errors:
        e = errors[0]
        msg = e.get("msg", "Invalid input")
        # A field_validator raising ValueError('X') surfaces as 'Value error, X'.
        if msg.startswith("Value error, "):
            error = msg[len("Value error, ") :]
        else:
            loc = [str(x) for x in e.get("loc", ()) if x != "body"]
            field = ".".join(loc)
            error = f"{field}: {msg}" if field else msg
    # A field_validator's ValueError lands in each error's ``ctx`` as a live
    # exception object, which JSONResponse can't serialize — keep only the
    # JSON-safe fields so ``detail`` never breaks the response.
    detail = [
        {k: e[k] for k in ("type", "loc", "msg", "input") if k in e} for e in errors
    ]
    return JSONResponse(
        {"ok": False, "error": error, "detail": detail}, status_code=422
    )


# ── API docs (login-gated) ───────────────────────────────────────────────────
# Unauthenticated hits raise NotAuthenticated → redirect to /login. Once signed
# in, the session cookie also authorizes Swagger UI's fetch of /openapi.json.


@app.get(
    "/openapi.json", include_in_schema=False, dependencies=[Depends(require_login)]
)
async def route_openapi():
    return app.openapi()


@app.get("/docs", include_in_schema=False, dependencies=[Depends(require_login)])
async def route_docs():
    return get_swagger_ui_html(openapi_url="/openapi.json", title="Splouch API docs")


@app.get("/redoc", include_in_schema=False, dependencies=[Depends(require_login)])
async def route_redoc():
    return get_redoc_html(openapi_url="/openapi.json", title="Splouch API docs")


# ── Auth ───────────────────────────────────────────────────────────────────────


@app.get("/login", tags=["Auth"])
async def route_login_form(request: Request):
    # render(), not a bare TemplateResponse: the page needs `lang` from _globals()
    # to declare the scoreboard language like every other page on this server.
    return render(request, "login.html")


def _safe_next(target: str) -> str:
    """`?next=` reduced to a path on this server, or '/'.

    Anything else — an absolute URL, or the protocol-relative `//evil.example`
    that a browser reads as one — would turn the login page into an open
    redirect: a link that shows this Pi's sign-in form and lands somewhere else
    afterwards.
    """
    # A backslash too: browsers read `/\evil.example` as `//evil.example`, and strip
    # tabs and newlines from a URL before reading it — `/\t/evil.example` likewise.
    if (
        target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
        and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in target)
    ):
        return target
    return "/"


# Where each page's role lives, for `_landing`. A user sent to a page they may not
# open is sent to one they may instead, in this order.
_ROLE_PAGES = (
    ("admin", "/settings"),
    ("mm", "/mm"),
    ("manual", "/manual"),
    ("operator", "/operator"),
    ("console", "/console"),
)


def _landing(user, nxt):
    """Where to go after signing in: `next` when this user may open it, else the
    first page they may. Pages that name no role here (the API docs, …) are admin's.
    """
    roles = state.user_roles(user)
    target = _safe_next(nxt) if nxt else "/"
    path = target.split("?", 1)[0]
    needs = next((r for r, p in _ROLE_PAGES if path == p), "admin")
    if needs in roles:
        return target
    return next((p for r, p in _ROLE_PAGES if r in roles), "/")


# Failed sign-ins per address. Anyone on the pool deck can reach this form, and
# without a limit a script on any phone there gets unlimited guesses at the one
# password guarding a shell. Generous enough that a mistyped password never meets it.
_LOGIN_FAIL_MAX = 10
_LOGIN_FAIL_WINDOW = 15 * 60
_login_fails = {}  # ip -> [count, first failure, monotonic]


def _login_locked(ip):
    entry = _login_fails.get(ip)
    if entry and time.monotonic() - entry[1] > _LOGIN_FAIL_WINDOW:
        del _login_fails[ip]
        return False
    return bool(entry) and entry[0] >= _LOGIN_FAIL_MAX


def _login_failed(ip):
    now = time.monotonic()
    entry = _login_fails.get(ip)
    if entry and now - entry[1] <= _LOGIN_FAIL_WINDOW:
        entry[0] += 1
    else:
        _login_fails[ip] = [1, now]
    if len(_login_fails) > 1024:  # bounded, however many addresses try
        for k in [
            k for k, v in _login_fails.items() if now - v[1] > _LOGIN_FAIL_WINDOW
        ]:
            del _login_fails[k]


@app.post("/login", tags=["Auth"])
async def route_login(
    request: Request,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
):
    ip = request.client.host if request.client else "?"
    if _login_locked(ip):
        resp = render(request, "login.html", login_locked=True)
        resp.status_code = 429
        return resp
    # compare_digest, not ==: a plain comparison returns as soon as two characters
    # differ, which over enough tries measures out the password one character at a
    # time. Both halves are evaluated so the timing does not leak the username
    # either; the password is checked against its hash (state.check_password).
    # Off the event loop: PBKDF2 at 100k rounds takes a Pi a noticeable fraction of
    # a second, and every board and phone socket would stall for each attempt.
    # Counted as a failure *before* the hash, while still on the loop: counted
    # after, a burst of parallel guesses would all pass `_login_locked` before the
    # first of them was counted, and get the threadpool's worth past the limit.
    _login_failed(ip)
    if username and await run_in_threadpool(state.check_user, username, password):
        _login_fails.pop(ip, None)
        request.session["user"] = username
        request.session["cred"] = credentials_stamp(username)
        return RedirectResponse(
            _landing(username, request.query_params.get("next") or ""),
            status_code=303,
        )
    resp = render(request, "login.html", login_failed=True)
    resp.status_code = 401
    return resp


@app.get("/logout", tags=["Auth"])
async def route_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


# ── WebSocket endpoints ─────────────────────────────────────────────────────────


def _frame(msg):
    """`(event, data)` of a client's frame, `data` always a dict.

    These sockets take unauthenticated LAN input: a frame that is not an object, or
    whose `data` is not one, would otherwise raise on `.get` and drop the socket
    with a traceback in the log.
    """
    if not isinstance(msg, dict):
        return None, {}
    data = msg.get("data")
    return msg.get("event"), data if isinstance(data, dict) else {}


def _ints(*values):
    """*values* as ints, or None when any is not one. `OverflowError`: the JSON
    reader takes `Infinity`."""
    try:
        return tuple(int(v) for v in values)
    except (TypeError, ValueError, OverflowError):
        return None


# The role each command on `/ws/scoreboard` needs (docs/api.md §2). The channel
# stays open to every LAN client, since the boards and phones read it, but driving
# it takes a signed-in user with the page that sends the command: `/manual` the
# heat, `/operator` the lap counts and what the boards show. Checked on every
# command, not once at connect, so a sign-out or a password change ends it at
# once. Anything not listed (`register`, `update_log`, `ping`) is open.
_COMMAND_ROLES = {
    "next_heat": "manual",
    "prev_heat": "manual",
    "goto_heat": "manual",
    "clear_heat": "manual",
    "adjust_splits": "operator",
    "set_columns": "operator",
    "set_overlay": "operator",
}


def _command_allowed(ws, ev, d) -> bool:
    role = _COMMAND_ROLES.get(ev)
    if role is None:
        return True
    # The Qt kiosk hides the overlay itself when a race starts, and says so, so
    # every other client agrees with it. It has no session; taking the overlay
    # *down* is the one command that cannot be turned against the boards.
    if ev == "set_overlay" and d.get("active") is False:
        return True
    return has_role(ws.session, role)


@app.websocket("/ws/scoreboard")
async def ws_scoreboard(ws: WebSocket):
    # Open to the LAN, since every board and phone reads it; its commands are not
    # (`_command_allowed`). "The LAN" has to mean the LAN: without an origin check,
    # any web page a phone at the meet happens to open would get the read side, and
    # a signed-in operator's browser the commands, from the far side of the internet.
    if not await ws_guard(ws):
        return
    await bus.manager.connect(ws, "/scoreboard")
    state._scoreboard_clients[id(ws)] = {
        "ip": ws.client.host if ws.client else "",
        "at": datetime.datetime.now().strftime("%H:%M:%S"),
    }
    if state.main_thread is None:
        state.main_thread = bus.run_bg(main_thread_worker)
    await bus.manager.send(ws, "test_mode", {"active": state._test_session is not None})
    await bus.manager.send(ws, "display_overlay", {"active": state._overlay_active})
    await bus.manager.send(ws, "columns_state", {"hidden": state._cols_hidden})
    await bus.manager.send(ws, "meet_live", {"live": state._meet_live})
    send_event_info()
    # …and then the board itself. `send_event_info` puts the heat's names up but
    # carries no times, places, laps or deltas — it blanks the deltas outright — so
    # on its own a client that connects mid-heat shows a start list until the console
    # next moves a lane. Sent second for exactly that reason: the cache holds the
    # truth about the keys `send_event_info` has just blanked, so it must have the
    # last word. To this socket only; the broadcast above is already everyone else's.
    if state.board:
        await bus.manager.send(ws, "update_scoreboard", dict(state.board))
    try:
        while True:
            ev, d = _frame(await ws.receive_json())
            if not _command_allowed(ws, ev, d):
                # Said, not swallowed: the page sends its operator to sign in again
                # rather than leave a button that does nothing mid-heat.
                await bus.manager.send(ws, "not_allowed", {"command": ev})
                continue
            if ev == "register":
                # A native display identifying itself (docs/api.md §2). Browser
                # tabs never send this, so `role` is what tells the two apart in
                # Settings → Network — and `version` is what makes a kiosk running
                # a different git ref than the server visible at all.
                client = state._scoreboard_clients.setdefault(id(ws), {})
                client.update(
                    {
                        "role": str(d.get("role", ""))[:20],
                        "hostname": str(d.get("hostname", ""))[:64],
                        "version": str(d.get("version", ""))[:64],
                        "commit": str(d.get("commit", ""))[:16],
                        "dirty": bool(d.get("dirty", False)),
                    }
                )
                # And which TV it is, for Settings → Displays → TVs — then
                # which view that TV is on.
                device_id = await register_display(ws, client, d)
                if device_id:
                    await send_view({ws}, device_id)
            elif ev == "update_log":
                # Progress from a display updating itself (docs/api.md §2). Kept
                # per-client and capped: this is unauthenticated LAN input, and a
                # chatty or malfunctioning client must not grow state without end.
                client = state._scoreboard_clients.setdefault(id(ws), {})
                lines = client.setdefault("update_lines", [])
                lines.append(
                    {
                        "text": str(d.get("text", ""))[:400],
                        "error": bool(d.get("error", False)),
                    }
                )
                del lines[: -state.UPDATE_LOG_MAX]
                done = d.get("done")
                client["update_state"] = (
                    "updating" if done is None else "ok" if done else "failed"
                )
            elif ev == "set_overlay":
                state._overlay_active = bool(d.get("active", False))
                bus.emit(
                    "/scoreboard", "display_overlay", {"active": state._overlay_active}
                )
            elif ev == "set_columns":
                state._cols_hidden = bool(d.get("hidden", False))
                bus.emit("/scoreboard", "columns_state", {"hidden": state._cols_hidden})
            elif ev == "adjust_splits":
                lane, delta = _ints(d.get("lane", 0), d.get("delta", 0)) or (0, 0)
                if 1 <= lane <= 12 and delta != 0:
                    # Hand decoder work to the worker (its sole owner) — see worker.py.
                    state._worker_cmds.put(
                        lambda lane=lane, dl=delta: _worker_adjust_splits(lane, dl)
                    )
            elif ev == "next_heat":
                state._worker_cmds.put(_worker_next_heat)
            elif ev == "prev_heat":
                state._worker_cmds.put(_worker_prev_heat)
            elif ev == "clear_heat":
                state._worker_cmds.put(_worker_clear_heat)
            elif ev == "goto_heat":
                # Unauthenticated LAN input like the rest of this channel: coerce
                # here, then let the worker check the heat against the loaded meet,
                # where it can read `state.meet` and the decoder together.
                tgt = _ints(d.get("event", 0), d.get("heat", 0))
                if tgt:
                    state._worker_cmds.put(lambda t=tgt: _worker_goto_heat(*t))
            elif ev == "ping":
                await bus.manager.send(ws, "pong")
    except WebSocketDisconnect:
        pass
    finally:
        bus.manager.disconnect(ws, "/scoreboard")
        unregister_display(ws, state._scoreboard_clients.pop(id(ws), {}))


@app.websocket("/ws/results")
async def ws_results(ws: WebSocket):
    if not await ws_guard(ws):
        return
    await bus.manager.connect(ws, "/results")
    await bus.manager.send(ws, "meet_live", {"live": state._meet_live})
    if state._last_results_snapshot:
        await bus.manager.send(
            ws, "results_snapshot", results_shown(state._last_results_snapshot)
        )
    ev, ht = (
        state._decoder.last_event_sent
        if state._decoder.last_event_sent != (0, 0)
        else (0, 0)
    )
    await bus.manager.send(
        ws,
        "next_heats",
        {
            "heats": _get_next_heats(
                ev, ht, num_lanes=int(state.settings.get("num_lanes", 6))
            )
        },
    )
    try:
        while True:
            # Receive-only apart from the heartbeat.
            if _frame(await ws.receive_json())[0] == "ping":
                await bus.manager.send(ws, "pong")
    except WebSocketDisconnect:
        pass
    finally:
        bus.manager.disconnect(ws, "/results")


@app.websocket("/ws/schedule")
async def ws_schedule(ws: WebSocket):
    """Start-list invalidation. Carries one event, `schedule_update`, sent when a
    meet file is loaded so an open Schedule tab re-fetches instead of showing the
    previous meet's heats. Mirrors the cloud channel of the same name so the phone
    page is identical against either server (docs/api.md §2)."""
    if not await ws_guard(ws):
        return
    await bus.manager.connect(ws, "/schedule")
    try:
        while True:
            # Receive-only apart from the heartbeat.
            if _frame(await ws.receive_json())[0] == "ping":
                await bus.manager.send(ws, "pong")
    except WebSocketDisconnect:
        pass
    finally:
        bus.manager.disconnect(ws, "/schedule")


@app.websocket("/ws/settings")
async def ws_settings(ws: WebSocket):
    # Settings-page channel: login-gated like the page that opens it.
    if not await ws_guard(ws, login_required=True):
        return
    await bus.manager.connect(ws, "/settings")
    if state.main_thread is None and state._test_session is None:
        state.main_thread = bus.run_bg(main_thread_worker)
    try:
        while True:
            if _frame(await ws.receive_json())[0] == "ping":
                await bus.manager.send(ws, "pong")
    except WebSocketDisconnect:
        pass
    finally:
        bus.manager.disconnect(ws, "/settings")


# ── Locale URL aliases ─────────────────────────────────────────────────────────


def _register_locale_aliases():
    import tomllib

    seen = set()
    for path in glob.glob(os.path.join(state.LOCALES_DIR, "*.toml")):
        try:
            with open(path, "rb") as f:
                aliases = tomllib.load(f).get("aliases", {})
            for alias, target in aliases.items():
                if alias in seen:
                    continue
                seen.add(alias)

                def make_redirect(t):
                    async def view():
                        return RedirectResponse(t, status_code=303)

                    return view

                app.add_api_route("/" + alias, make_redirect(target), methods=["GET"])
        except (OSError, tomllib.TOMLDecodeError):
            pass


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    try:
        uvicorn.run(app, host="0.0.0.0", port=5000)
    except Exception:
        traceback.print_exc()
