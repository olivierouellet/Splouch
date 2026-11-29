"""Shared FastAPI web helpers for the local Splouch server.

Centralises Jinja templating (with the global template context injected into
every render), the login dependency, and small shared helpers (``redirect``,
``save_upload``) so the route modules stay lean.
"""

import functools
import hashlib
import ipaddress
import os
import secrets
import shutil
import traceback
from collections.abc import Mapping
from typing import Protocol
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import state


class ActionResult(BaseModel):
    """Standard body for endpoints that just report success/failure.

    Used as ``response_model`` so the ``{ok, error}`` shape shows up in /docs.
    ``error`` is only present on failure. Handlers that need to return extra
    fields (a filename, a path, …) should not use this model, since a
    ``response_model`` filters the response down to the declared fields.
    """

    ok: bool
    error: str | None = None


class EnabledFlag(BaseModel):
    """Standard body for endpoints reporting / toggling a single on-off flag."""

    enabled: bool


class LogLine(BaseModel):
    """One line of a long-running job's output, as the panel renders it."""

    text: str
    error: bool


class LogTail(BaseModel):
    """What a log-polling endpoint returns: the lines so far, and whether it ended.

    Shared by the app update, the OS update and the RTC install — three panels that
    poll the same way, which is why this lives here rather than with any one of them.
    """

    lines: list[LogLine]
    done: bool | None = None
    # Only the app-update log sets this: the run stopped on a dirty checkout, so the
    # panel should offer "Repair checkout". Defaulted, so the OS-update and RTC logs
    # that share this model are unaffected.
    repair: bool = False


class NotAuthenticated(Exception):
    """Raised by :func:`require_role` when no session user is set.

    The app registers an exception handler that turns this into a redirect to
    /login, keeping the auth check as a clean dependency (no redirect plumbing
    smuggled through an HTTPException).
    """


class NotAllowed(Exception):
    """Raised by :func:`require_role` for a signed-in user without the page."""


# Two roots: this server's own templates, then shared/templates for the ones the
# cloud renders too — scoreboard_base.html, which live-mobile.html extends on both
# sides. Own-first, so a name here always wins over a shared one.
templates = Jinja2Templates(
    directory=[
        os.path.join(state.app_dir, "templates"),
        os.path.join(state.REPO_DIR, "shared", "templates"),
    ]
)


def _url_for(name, **kw):
    """``url_for`` helper for the handful of endpoints templates use."""
    if name == "static":
        return "/static/" + kw.get("filename", "")
    if name == "appearance.serve_image":
        return "/images/" + kw.get("filename", "")
    return "/" + (kw.get("filename") or "")


# ty reads the type of `globals` off the namespace Jinja seeds it with (range,
# dict, lipsum, cycler…), so adding anything of a new type looks like a bad
# assignment. It is a general namespace — that is the whole point of it.
templates.env.globals["url_for"] = _url_for  # ty: ignore[invalid-assignment]


def _globals():
    """Global template values merged into every render.

    Recomputed per render so live settings changes take effect immediately.
    """
    return {
        "splash_url": state.settings.get("splash_url", ""),
        "labels": state.load_locale(),
        # The vocabulary `event_name_parts` composes against, in the same language
        # `labels` is read in (docs/app.md `T-11`).
        "event_vocab": state.load_event_translations(),
        # BCP-47 tag for <html lang>, from the same setting `labels` is read in.
        # Display pages only — the admin UI has its own per-device language
        # (`ui_lang`), so those templates deliberately keep lang="en".
        "lang": state.settings.get("locale", "en"),
        "show_lane_header": state.settings.get("show_lane_header", True),
        "show_name_header": state.settings.get("show_name_header", True),
        "show_club_header": state.settings.get("show_club_header", True),
        "show_time_header": state.settings.get("show_time_header", True),
        "show_delta_header": state.settings.get("show_delta_header", True),
        "show_position_header": state.settings.get("show_position_header", True),
        "show_name": state.settings.get("show_name", True),
        "show_club": state.settings.get("show_club", True),
        "show_delta": state.settings.get("show_delta", True),
        "show_position": state.settings.get("show_position", True),
        "show_podium": state.settings.get("show_podium", True),
        "show_laps": state.settings.get("show_laps", False),
        "lap_direction": state.settings.get("lap_direction", "up"),
        # A phone's starting lane order for this meet (docs/app.md `L-26`).
        "lane_direction": state.settings.get("lane_direction", "up"),
        "num_lanes": int(state.settings.get("num_lanes", 6)),
        # Row i of a board is lane i + first_lane - 1 (0 for a pool from lane 0).
        "first_lane": state.first_lane(),
        "finish_debounce": float(state.settings.get("finish_debounce", 3.0)),
        # The Timing pane warns when the delay is off the default and offers it
        # back, so the default has to reach the template rather than be retyped.
        "finish_debounce_default": state.FINISH_DEBOUNCE_DEFAULT,
        "split_min_duration": float(state.settings.get("split_min_duration", 1.0)),
        "split_min_duration_default": state.SPLIT_MIN_DEFAULT,
        "pool_length": int(state.settings.get("pool_length", 25)),
        "touchpad_sides": int(state.settings.get("touchpad_sides", 1)),
        "lenex_pool_length": int(state.meet.meet_info.get("pool_length_lenex") or 0),
        "lenex_lanes": state.meet.meet_info.get("lanes_lenex"),
        "theme_colors": {
            **state.DEFAULT_THEME_COLORS,
            **state.settings.get("theme_colors", {}),
        },
        "theme_fonts": {
            **state.DEFAULT_THEME_FONTS,
            **state.settings.get("theme_fonts", {}),
        },
        "provision_stale": state.provisioning_stale(),
        # Cache key for the page's own static JS. This Pi updates itself, so a
        # browser can hold a cached script against markup deployed since; the ref
        # changes with every update and `git_describe()` is cached, so this costs
        # nothing per render.
        "server_version": state.git_describe()["version"],
        # Shown as a banner on the settings panel until the login is changed off
        # the one every install ships with (and that the docs print).
        "default_credentials": state.using_default_credentials(),
    }


# The visitor's choice lives in these cookies, one per device and per server
# (docs/app.md `T-08`). A year, because the choice is meant to outlive the meet.
# `theme` is the cloud picker's Appearance (docs/app.md `P-15`); nothing sets it
# on a Pi, which has no picker, so its phone pages keep the operator's palette.
PREF_COOKIES = {
    "lang": "splouch_lang",
    "style": "splouch_style",
    "theme": "splouch_theme",
}
PREF_MAX_AGE = 365 * 24 * 3600


class HasHeaders(Protocol):
    """A request, as far as anything that only reads a header is concerned.

    These protocols exist so the web layer can ask for what it actually uses
    instead of a whole `Request`. A real FastAPI request satisfies all of them, so
    callers are unaffected; the tests get to pass a two-line stand-in rather than
    assembling ASGI scope to read one mapping.

    Only for helpers. A path operation or a `Depends()` keeps `Request`: FastAPI
    reads those signatures to build the request, and a Protocol there is taken for
    a query parameter — the endpoint still imports, and breaks when called.
    """

    @property
    def headers(self) -> Mapping[str, str]: ...


class HasClientPrefs(Protocol):
    """What the preference readers need of a request: a query string and cookies.

    Narrower than `Request` on purpose — none of this touches the body, the
    method or the ASGI scope — so the tests can pass a small stand-in rather than
    assembling a Starlette request to read two mappings off.
    """

    @property
    def query_params(self) -> Mapping[str, str]: ...

    @property
    def cookies(self) -> Mapping[str, str]: ...


def _pref(request: HasClientPrefs, name, valid):
    """`?name=` for this request, else the cookie, else '' — invalid values ignored.

    The query string still wins for one request so a shared link opens the way its
    sender saw it and an old bookmark keeps working; `remember_prefs` then writes
    it to the cookie so the next page needs no parameter at all.
    """
    for value in (
        request.query_params.get(name, ""),
        request.cookies.get(PREF_COOKIES[name], ""),
    ):
        if value in valid:
            return value
    return ""


def client_prefs(request: HasClientPrefs):
    """The visitor's language for a phone page, else this meet's, and the style.

    Unknown values fall back rather than erroring — a stale bookmark or a cookie
    for a language this server no longer ships must not break the board
    (docs/app.md `T-06`, `T-08`).

    The style is always long (`T-09`), as in the apps, whatever the kiosk's
    `label_style`: that setting is for the operator's board, not a phone. A
    `splouch_style` cookie or `?style=` link is ignored rather than cleared, so a
    control that comes back finds each visitor's choice where they left it.
    """
    lang = _pref(
        request, "lang", dict(state.available_locales())
    ) or state.settings.get("locale", "en")
    return lang, "long"


def remember_prefs(request: Request, response):
    """Turn a valid `?lang=` on this request into the device cookie.

    Called by the shell, the one page a shared link lands on: after it, the tabs
    and every later visit read the cookie and the URL carries nothing. Not
    `?style=`: the phone pages' style is fixed (`client_prefs`), so there is no
    choice to remember.
    """
    value = request.query_params.get("lang", "")
    if value in dict(state.available_locales()) and value != request.cookies.get(
        PREF_COOKIES["lang"]
    ):
        response.set_cookie(
            PREF_COOKIES["lang"], value, max_age=PREF_MAX_AGE, samesite="lax"
        )
    return response


def client_strings(request: HasClientPrefs, style: str = ""):
    """`t`, `labels`, `lang` and `ui_style` for a phone page, honouring `client_prefs`.

    With no language chosen these are what `_mobile_strings()` produces, with the
    labels in the board's long style. With one, they come from the same bundle
    `GET /i18n/{lang}` serves — this Pi's custom wording included, since it reads
    the files directly. `style` overrides the labels' style for a page that needs
    the other one — the schedule's cards are short (docs/app.md `S-01`).
    `short_labels` is the short table whatever `style` is: the board header sets
    EVENT / HEAT inline on a short window, where the long words do not fit.
    `event_vocab_short` is the vocabulary the schedule's cards compose names from.
    """
    lang, board_style = client_prefs(request)
    style = style or board_style
    if lang == state.settings.get("locale", "en"):
        return {
            "t": state._mobile_strings(),
            "labels": state.load_locale(style=style),
            "short_labels": state.load_locale(style="short"),
            "event_vocab": state.load_event_translations(),
            "event_vocab_short": state.load_event_translations(short=True),
            "lang": lang,
            "ui_style": board_style,
        }
    bundle = state.i18n_bundle(lang)
    return {
        "t": bundle["mobile"],
        "labels": bundle["labels"][style],
        "short_labels": bundle["labels"]["short"],
        "event_vocab": bundle["event_name"],
        "event_vocab_short": bundle["event_name_short"],
        "lang": lang,
        "ui_style": board_style,
    }


def render(request: Request, name: str, **ctx):
    """Render a template, merging in the global context."""
    return templates.TemplateResponse(request, name, {**_globals(), **ctx})


def display_config():
    """Machine-readable display config for native clients (see docs/api.md §6).

    The same values ``_globals()`` injects into templates, plus the meet title —
    lane count, visible columns, theme colours/fonts, labels — so a native client
    (the Qt TV display) can theme itself without scraping a rendered page.
    """
    cfg = _globals()
    cfg["meet_title"] = state.settings.get("meet_title", "")
    # The display's own status strings ("waiting for the server"), plus the locale
    # code that selected them. Templates get these from Jinja; a native client has
    # no template, so they ride along here.
    cfg["locale"] = state.settings.get("locale", "en")
    cfg["display_strings"] = state.display_strings()
    # Carousel overlay: the same list `/live` builds for its template, so a native
    # client can show the same splash. Filenames only — the images themselves come
    # from GET /images/{filename}.
    try:
        cfg["carousel_images"] = sorted(
            f
            for f in os.listdir(state.IMAGES_DIR)
            if os.path.isfile(os.path.join(state.IMAGES_DIR, f))
        )
    except OSError:
        cfg["carousel_images"] = []
    cfg["carousel_interval"] = int(state.settings.get("carousel_interval", 10))
    # Which console is feeding this server, and whether it produces times at all
    # (docs/api.md §6). The cloud's twin of this is the relay `settings` block, so a
    # client connecting straight to a Pi gates its Results screen on the same fact.
    cfg["console"] = state.console_state()
    # The ref this server is running, so a display can say whether it is in step and
    # update itself to match without the operator going to a browser. The same value
    # `/displays_update` broadcasts as `target` — a commit, never a branch, so the
    # two ends stay pinned together (docs/api.md §2, §6).
    cfg["server_version"] = state.git_describe()["version"]
    return cfg


def redirect(url: str, status_code: int = 303):
    """See-Other redirect (GET on the target) for post-action navigation."""
    return RedirectResponse(url, status_code=status_code)


def failure(what: str) -> str:
    """Log the exception being handled, traceback and all, and say what failed.

    For a route's catch-all `except`. The traceback goes to the console log the
    operator downloads from Settings; the reply carries only this fixed sentence, so
    nothing from inside the exception reaches the browser.
    """
    traceback.print_exc()
    return f"{what} failed — see the log"


class CrossSiteRequest(Exception):
    """Raised by :func:`require_login` for a request another site set off."""


@functools.cache
def _stamp_key() -> str:
    return state.session_secret()  # a file read: once per process, not per request


def credentials_stamp(user: str | None = None) -> str:
    """A fingerprint of *user*'s login, kept in each session it signed in.

    The session is a signed cookie, so nothing on the Pi can revoke one: a cookie
    copied off a laptop stayed good for its full lifetime, through a logout and
    through the very password change meant to shut it out. Tying it to the login
    it was issued under makes changing a password end every other session of that
    user, and changing their pages or deleting them end all of theirs. Keyed with
    the session secret, so the cookie does not carry a plain hash of the password.
    Without *user*, the owner's.
    """
    if user is None:
        user = str(state.settings.get("username", ""))
    material = state.user_credential(user)
    if material is None:
        return ""
    return hashlib.sha256(f"{_stamp_key()}\0{material}".encode()).hexdigest()[:24]


def signed_in(session) -> bool:
    """True for a session signed in under a login that is current now."""
    user = session.get("user")
    if not user:
        return False
    stamp = credentials_stamp(str(user))
    return bool(stamp) and secrets.compare_digest(str(session.get("cred", "")), stamp)


def has_role(session, role: str) -> bool:
    """True for a current session whose user may open *role*'s pages."""
    return signed_in(session) and role in state.user_roles(str(session["user"]))


def own_request(request: HasHeaders) -> bool:
    """True unless another page set this request off: `Sec-Fetch-Site` is absent
    (not a browser), `same-origin`, or `none` (typed, a bookmark, the home screen).

    `same-site` is refused with `cross-site`. A site is the registrable domain,
    so a page on any sibling name — `printer.splouch.local`, another service on
    this Pi's address at another port, `www.club.org` next to an `allowed_hosts`
    name like `scores.club.org` — is same-site, and as able to forge a request as
    any page on the internet.
    """
    return request.headers.get("sec-fetch-site") in (None, "same-origin", "none")


class require_role:
    """FastAPI dependency: allow the request only to a user with *role*.

    Not signed in raises :class:`NotAuthenticated` (a redirect to /login); signed
    in without the page raises :class:`NotAllowed` (a 403 that says so).

    Cross-site requests are refused even when the session is valid. Several
    destructive endpoints here are plain GETs (`/meet_clear`, `/theme_delete_all`,
    …), and the session cookie is SameSite=Lax, which still attaches it to a
    top-level navigation — so a link handed to a signed-in operator was enough to
    wipe the meet files. `Sec-Fetch-Site` is set by the browser, cannot be
    overridden by the page, and is absent on every non-browser client (the Qt
    display, curl, the native apps), which is why absence has to mean allow.

    A callable instance rather than a closure so `role` stays readable on it: the
    tests pin which page needs what.
    """

    def __init__(self, role: str):
        self.role = role

    def __call__(self, request: Request):
        if not own_request(request):
            raise CrossSiteRequest
        if not signed_in(request.session):
            raise NotAuthenticated
        if self.role not in state.user_roles(str(request.session["user"])):
            raise NotAllowed


# The Settings panel and everything behind it.
require_login = require_role("admin")


def same_origin(ws) -> bool:
    """True unless this WebSocket handshake came from another site.

    The same-origin policy does not cover WebSockets: any page, anywhere, may open
    a socket to this Pi, and the browser attaches our cookies to the handshake. So
    the check every other request gets for free has to be made by hand here, or a
    visitor's browser becomes a bridge from the open internet onto the pool-deck
    LAN — see `/ws/terminal`, which carries a live shell.

    A missing Origin is allowed on purpose: only browsers send one. The Qt display
    and the native clients (docs/api.md §2) do not, and they are the reason this is
    a check on mismatch rather than a requirement.
    """
    origin = ws.headers.get("origin")
    if origin is None:
        return True
    try:
        netloc = urlparse(origin).netloc
    except ValueError:
        return False
    return bool(netloc) and netloc == ws.headers.get("host", "")


# Name suffixes that only resolve on a local network: mDNS, and the ones home and
# venue routers hand out. None of them can be registered on the public internet,
# which is the whole test — see `local_host`.
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa")


def local_host(host: str, extra=()) -> bool:
    """True when a request's Host names this Pi the way only the LAN can.

    The defence against DNS rebinding. A page on `evil.example` can point that name
    at this Pi's address once the browser has loaded it; from then on its requests
    and sockets are same-origin to the browser, carry `Host: evil.example`, and pass
    every Origin check here — `same_origin` compares Origin with Host, and the
    attacker chose both. What it cannot choose is a name only the LAN resolves, or a
    bare address, so those are what this accepts: `splouch.local` and its aliases,
    the hostname, any IP literal. `extra` is the operator's own (`allowed_hosts` in
    settings.json), for a Pi given a real DNS name on the venue's network.
    """
    host = (host or "").strip().lower()
    if host.startswith("["):  # IPv6 literal, with or without a port
        return "]" in host
    name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    name = name.rstrip(".")
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if "." not in name or name.endswith(_LOCAL_SUFFIXES):
        return True
    return name in {str(h).strip().lower().rstrip(".") for h in extra}


async def ws_guard(ws, login_required: bool = False) -> bool:
    """Close a WebSocket that fails the origin (and optionally session) check.

    Returns True when the handler may go on to accept the socket. Closes with 1008
    (policy violation) rather than accepting-then-closing, so a rejected client
    never sees a single frame.
    """
    if not same_origin(ws) or (login_required and not has_role(ws.session, "admin")):
        await ws.close(code=1008)
        return False
    return True


def save_upload(upload, dest: str):
    """Persist a Starlette UploadFile to *dest*."""
    upload.file.seek(0)
    with open(dest, "wb") as f:
        shutil.copyfileobj(upload.file, f)
