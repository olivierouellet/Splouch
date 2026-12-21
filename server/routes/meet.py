import glob
import os
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import state
from meet_data import (
    _build_meet_data,
    build_heats,
    meet_changed,
    schedule_rounds,
    send_event_info,
)
from meet_parsers.meet_file import meet_files
from routes.dropbox import last_received
from routes.mm_database import status as mm_database_status
from web import client_strings, redirect, render, require_login, require_role

router = APIRouter(tags=["Meet"])


class MeetStatus(BaseModel):
    file_list: list[str]
    active: str
    preview_url: str
    playing: bool


def pool_details(meet_info, strings):
    """What the meet file says of its pool, after its name: ``["25 m", "8 lanes"]``.

    A yard course is in yards; an `OPEN` course, or none, gives no length."""
    details = []
    length = int(meet_info.get("pool_length_lenex") or 0)
    if length:
        unit = "yd" if meet_info.get("course", "").startswith("SCY") else "m"
        details.append(f"{length} {unit}")
    lanes = meet_info.get("lanes_lenex")
    if lanes:
        count = lanes[1] - lanes[0] + 1
        details.append(strings.get("lanes", "{n} lanes").format(n=count))
    return details


def print_sessions(rounds, strings):
    """``[(number, label)]``: the sessions /meet can print on their own, in the
    order their headings come. A round with no session (`0`) has no heading, so
    nothing to pick."""
    sessions = {}
    for r in rounds:
        if r["session"] and r["session"] not in sessions:
            sessions[r["session"]] = r["session_name"] or (
                f"{strings.get('session', 'Session')} {r['session']}"
            )
    return list(sessions.items())


@router.get("/meet")
def route_meet(request: Request):
    data = _build_meet_data()
    strings = state.load_preview_strings()
    # Every round, as the Schedule's `?rounds=1` lists them (docs/app.md `S-24`):
    # a seeded final does not take its prelims off the printed start list, and
    # one not seeded yet says so (`S-25`). The officials' copy: no Settings box
    # hides a heat's age group, a round or a gender here.
    rounds = schedule_rounds(all_rounds=True, everything=True)
    return render(
        request,
        "meet.html",
        strings=strings,
        pool_details=pool_details(data["meet_info"], strings),
        kiosk="kiosk" in request.query_params,
        rounds=rounds,
        print_sessions=print_sessions(rounds, strings),
        not_seeded=state._mobile_strings().get("not_seeded", "Not seeded yet"),
        **data,
    )


@router.get("/full_schedule")
def route_full_schedule(request: Request):
    data = _build_meet_data()
    return render(
        request,
        "full_schedule.html",
        t=state._mobile_strings(),
        labels=state.load_locale(),
        theme_colors={
            **state.DEFAULT_THEME_COLORS,
            **state.settings.get("theme_colors", {}),
        },
        theme_fonts={
            **state.DEFAULT_THEME_FONTS,
            **state.settings.get("theme_fonts", {}),
        },
        **data,
    )


@router.get("/schedule.json")
def route_schedule_json(request: Request):
    """The start list as JSON — what `/schedule` embeds, for native clients.

    The Pi's twin of the cloud's `GET /meet/{id}/schedule` (docs/api.md §4): one
    meet, so no id in the path. An empty `heats` means no meet file is loaded,
    which is not an error — the client shows its no-schedule state and waits for
    `schedule_update` on `/ws/schedule`. `?rounds=1` lists every round of a number
    several share; without it, only the live one (docs/api.md §5.8)."""
    return {"heats": build_heats(request.query_params.get("rounds") == "1")}


@router.get("/schedule")
def route_schedule(request: Request):
    heats_out = build_heats(all_rounds=True)
    meet_name = (
        state.meet.meet_info.get("name") or state.settings.get("meet_title") or ""
    )

    return render(
        request,
        "schedule.html",
        heats=heats_out,
        has_meet=bool(heats_out),
        meet_name=meet_name,
        theme_colors={
            **state.DEFAULT_THEME_COLORS,
            **state.settings.get("theme_colors", {}),
        },
        theme_fonts={
            **state.DEFAULT_THEME_FONTS,
            **state.settings.get("theme_fonts", {}),
        },
        # Short on the cards whatever the board says, long for a screen reader
        # (docs/app.md `S-01`).
        spoken_labels=client_strings(request).get("labels"),
        **client_strings(request, style="short"),
    )


def _mm_progress():
    """Heats official out of heats with swimmers, and when the meet file was last
    updated (`HH:MM:SS`, "" if not since it was loaded)."""
    heats = build_heats()
    swum = [h for h in heats if any(lane["name"] for lane in h["lanes"])]
    updated = state._meet_file_updated_at
    return {
        "official": sum(1 for h in swum if h["official"]),
        "total": len(swum),
        "updated_at": time.strftime("%H:%M:%S", time.localtime(updated))
        if updated
        else "",
    }


@router.get("/mm", dependencies=[Depends(require_role("mm"))])
def route_mm(request: Request):
    """Where the person running Meet Manager re-uploads the meet file as heats are
    validated (docs/architecture/meet-manager-results.md). The upload itself is
    `/meet_update_file`, which refuses another meet and keeps the live heat. A
    file saved into the drop box (routes/dropbox.py) lands the same way; the page
    asks `/mm_status` to see it arrive.
    """
    return render(
        request,
        "mm.html",
        has_meet=bool(state._active_meet_file),
        meet_name=(
            state.meet.meet_info.get("name") or state.settings.get("meet_title") or ""
        ),
        **_mm_progress(),
        dropbox=last_received(),
        database=mm_database_status(),
        theme_colors={
            **state.DEFAULT_THEME_COLORS,
            **state.settings.get("theme_colors", {}),
        },
        theme_fonts={
            **state.DEFAULT_THEME_FONTS,
            **state.settings.get("theme_fonts", {}),
        },
        t=state.mm_strings(),
    )


@router.get("/mm_status", dependencies=[Depends(require_role("mm"))])
def route_mm_status(request: Request):
    """What `/mm` shows, for the page to refresh itself while a drop box file may
    arrive."""
    return {
        **_mm_progress(),
        "has_meet": bool(state._active_meet_file),
        "dropbox": last_received(),
        "database": mm_database_status(),
    }


@router.get("/hytek_preview")
def route_hytek_preview():
    return redirect("/meet")


@router.get("/lenex_preview")
def route_lenex_preview(request: Request):
    return redirect("/meet" + ("?kiosk" if "kiosk" in request.query_params else ""))


@router.get(
    "/meet_status", response_model=MeetStatus, dependencies=[Depends(require_login)]
)
def route_meet_status():
    file_list = sorted(os.path.basename(f) for f in meet_files(state.MEET_FOLDER))
    return {
        "file_list": file_list,
        "active": state._active_meet_file,
        "preview_url": "/meet",
        "playing": state._test_session is not None,
    }


@router.get("/meet_delete", dependencies=[Depends(require_login)])
def route_meet_delete(request: Request):
    filename = os.path.basename(request.query_params.get("file", "").strip())
    if filename:
        filepath = os.path.join(state.MEET_FOLDER, filename)
        if os.path.isfile(filepath):
            os.remove(filepath)
            if state._active_meet_file == filename:
                state.discard_console_times()
                state.discard_mm_db_results()
                state.clear_meet()
                state._active_meet_file = ""
                state._active_meet_uid = ""
                state.settings["last_meet_file"] = ""
                state.save_settings()
                send_event_info()
                meet_changed()
                import relay as _relay

                _relay.update_metadata()
    return redirect("/settings#tab-meet")


@router.post("/meet_keep_listed", dependencies=[Depends(require_login)])
def route_meet_keep_listed():
    """Keep a meet past its dates on the cloud's picker, up to three days past its
    end (docs/app.md `P-01`): held, so it is never done by a stray tap."""
    import relay as _relay

    if not _relay.can_keep_listed():
        return JSONResponse({"ok": False}, status_code=409)
    state.settings["cloud_keep_listed"] = state.meet_uid()
    state.save_settings()
    _relay.update_metadata()
    return {"ok": True}


@router.get("/meet_clear", dependencies=[Depends(require_login)])
def route_meet_clear():
    for f in meet_files(state.MEET_FOLDER):
        os.remove(f)
    # Every meet file is gone, so every meet's console times go with them.
    for f in glob.glob(os.path.join(state.CONSOLE_TIMES_DIR, "*.jsonl")):
        os.remove(f)
    state.clear_meet()
    state._active_meet_file = ""
    state._active_meet_uid = ""
    state.settings["last_meet_file"] = ""
    state.save_settings()
    send_event_info()
    meet_changed()
    import relay as _relay

    _relay.update_metadata()
    return redirect("/settings#tab-meet")
