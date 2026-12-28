"""Splash Meet Manager's tables as the Lenex document Meet Manager would export
(docs/architecture/meet-manager-database.md).

`routes/mm_database.py` reads the tables; `document` writes them as Lenex, and
`lenex_parser.read_lenex` reads that as it reads a meet file. Every rule the
parser has (the live round of a shared number, swim-offs, fastest heats, extra
heats, finals per age group, A and B finals, event names) then holds for the
database too, and the check is mechanical: MM's own export and the document
written from its database at the same moment must read the same.

The tables come as rows of dicts, one list per table, with the columns
`routes/mm_database.py` selects:

* `meetvalues`: `bsglobal`'s `MEETVALUES` text, one `KEY=TYPE;value` a line;
* `sessions`: `swimsessionid`, `sessionnumber`, `name`, `date` (`YYYY-MM-DD`),
  `daytime`, `endtime`, `warmupfrom`, `warmupuntil` (`HH:MM`, None for none),
  `course`, `lanemin`, `lanemax`;
* `events`: `swimeventid`, `eventnumber`, `round`, `gender`, `sortcode`,
  `preveventid`, `swimsessionid`, and its `swimstyle`'s `distance`,
  `relaycount`, `stroke`, `stylename`, `stylecode`, `styleuid`;
* `agegroups`: `agegroupid`, `swimeventid`, `agemin`, `agemax`, `name`;
* `heats`: `heatid`, `swimeventid`, `seedeventid`, `heatnumber`, `racestatus`,
  `daytime` (`HH:MM`), `agegroupid`, `finalcode`;
* `entries` (`swimresult`, seeded ones): `heatid`, `lane`, `athleteid`,
  `entrytime`, `entrycourse`, `swimtime`, `resultstatus`;
* `relays`: `relayid`, `clubid`, `name`, `teamnumber`, `heatid`, `lane`,
  `entrytime`, `entrycourse`, `swimtime`, `resultstatus`;
* `legs` (`relayposition`): `relayid`, `relaynumber`, `athleteid`;
* `athletes`: `athleteid`, `clubid`, `firstname`, `lastname`, `nameprefix`;
* `clubs`: `clubid`, `code`, `shortname`, `name`.

What the document leaves out, MM's export leaves out too: the rounds that are
not swum (a ceremony, a break), the age group MM makes for an event that has
none, a heat at midnight's time, Splash's `F` for an age group's only final.
"""

import xml.etree.ElementTree as ET

from meet_parsers.lenex_parser import NOT_SWIMMING_ENTRY_STATUSES

# `swimevent.round` → Lenex EVENT `round`. 1, 2, 3, 6, 8, 9, 17 and 18 are the
# captures'; 4, 5 and 7 follow MM's own list of round names, whose order matches
# the six captured. 10 is a ceremony, 11 a break and 12 to 16 `ROUND2` to
# `ROUND6`: none is swum, and MM's export leaves them out (`NOT_SWUM_ROUNDS`).
ROUNDS = {
    1: "TIM",
    2: "PRE",
    3: "SOP",
    4: "QUA",
    5: "SOQ",
    6: "SEM",
    7: "SOS",
    8: "FHT",
    9: "FIN",
    17: "TIMETRIAL",
    18: "EXTRAHEATS",
}
NOT_SWUM_ROUNDS = range(10, 17)
GENDERS = {1: "M", 2: "F", 3: "X"}
STROKES = {0: "UNKNOWN", 1: "FREE", 2: "BACK", 3: "BREAST", 4: "FLY", 5: "MEDLEY"}
# A session's or the meet's `course`; 0 for a session is the meet's. 1 and 2 are
# the captures', the rest MM's list of course names.
POOL_COURSES = {
    1: "LCM",
    2: "SCM",
    3: "SCY",
    4: "SCM33",
    5: "SCM16",
    6: "SCM20",
    7: "OPEN",
    8: "SCM12",
}
# `MEETVALUES` `TIMING`: 1 and 3 are the captures', the rest MM's list.
TIMINGS = {1: "AUTOMATIC", 2: "MANUAL3", 3: "MANUAL1", 4: "SEMIAUTOMATIC", 5: "MANUAL2"}
# `heat.racestatus` → the Lenex HEAT status MM exports. NULL is a heat with no
# status (or "created", which MM does not keep), exported without one; 2 is set
# by a Lenex import, and 0 and 1 never occurred.
HEAT_STATUSES = {2: "SEEDED", 3: "RUNNING", 4: "UNOFFICIAL", 5: "OFFICIAL"}
# `resultstatus` → the Lenex status the meet file would carry, none for a finish
# (see `lenex_parser.NON_FINISH_STATUSES`). 1 (`EXH`) and 14 (`ADV`, a caution)
# are finishes; 5 is a disqualification for unsportsmanlike conduct, written
# `DSQ` in Lenex too. 7 to 11 are Swiss disqualifications and reductions, known
# only from MM's list of status names and read as `DSQ` so that none counts as a
# finish. A code not listed reads as a finish, as the parser reads a status it
# does not know.
STATUSES = {
    2: "DSQ",
    3: "DNS",
    4: "DNF",
    5: "DSQ",
    6: "WDR",
    7: "DSQ",
    8: "DSQ",
    9: "DSQ",
    10: "DSQ",
    11: "DSQ",
    12: "SICK",
    13: "OTL",
    99: "RJC",
}
# `entrycourse` → Lenex course, from its low byte: MM sets 256 on some entries
# (257, 258) for a reason the export does not show. 1 and 2 are the captures'; 3
# follows MM's list of course names. MM's own schema upgrade sets 4 to 8 back to
# 0, so an entry course is never one of those.
COURSES = {1: "LCM", 2: "SCM", 3: "SCY"}
COURSE_MASK = 0xFF
# MM's "no entry time", which an ENTRY writes as `entrytime="NT"`.
NO_TIME = 2147483647


def wire_time(ms):
    """MM's milliseconds as `HH:MM:SS.hh`; "" for none (0, NULL or `NO_TIME`)."""
    if not ms or ms <= 0 or ms >= NO_TIME:
        return ""
    hundredths = ms // 10
    h, rest = divmod(hundredths, 360000)
    m, rest = divmod(rest, 6000)
    s, hh = divmod(rest, 100)
    return f"{h:02d}:{m:02d}:{s:02d}.{hh:02d}"


def meet_values(text):
    """`bsglobal`'s `MEETVALUES` as {key: value}: one `KEY=TYPE;value` a line,
    the type (`S`, `I`, `D`) dropped."""
    values = {}
    for line in (text or "").splitlines():
        key, _, rest = line.partition("=")
        if key.strip():
            values[key.strip()] = rest.partition(";")[2].strip()
    return values


def meet_name(text):
    """The meet's name from `MEETVALUES`."""
    return meet_values(text).get("NAME", "")


def meet_info(tables):
    """The meet's name and session dates, all `state.uid_from_meet_info` needs."""
    dates = sorted({s["date"] for s in tables.get("sessions", []) if s.get("date")})
    return {
        "name": meet_name(tables.get("meetvalues")),
        "sessions": [{"date": d} for d in dates],
    }


def _number(value):
    """A `MEETVALUES` integer, None for none."""
    value = (value or "").strip()
    return int(value) if value.lstrip("-").isdigit() else None


def _deadline(value):
    """A `D;` date, `YYYYMMDDhhmmssfff`, as a Lenex date; "" for none."""
    value = (value or "").strip()
    if len(value) < 8 or not value[:8].isdigit() or value[:8] == "00000000":
        return ""
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}"


def _text(value):
    return "" if value is None else str(value).strip()


def _add(parent, tag, **attrs):
    """A child element with the attributes that have a value: `lane="0"` is one,
    None and "" are not."""
    el = ET.SubElement(parent, tag)
    for key, value in attrs.items():
        value = _text(value)
        if value:
            el.set(key, value)
    return el


def _positive(value):
    return value if isinstance(value, int) and value > 0 else None


def _pool(parent, lanemin, lanemax):
    """A POOL with the lanes MM keeps. `lanemin` 0 is a file that gave only
    `lanemax`: the parser then reads lane 0 from the entries, as for that file."""
    if _positive(lanemax):
        _add(parent, "POOL", lanemin=_positive(lanemin), lanemax=lanemax)


def _seed(ms):
    return "NT" if ms == NO_TIME else wire_time(ms)


def _course(code):
    return COURSES.get((code or 0) & COURSE_MASK, "")


def document(tables):
    """The Lenex root element MM would export for *tables* (see the module)."""
    values = meet_values(tables.get("meetvalues"))
    root = ET.Element("LENEX", version="3.0")
    meet = _add(
        _add(root, "MEETS"),
        "MEET",
        name=values.get("NAME"),
        city=values.get("CITY"),
        nation=values.get("NATION"),
        state=values.get("STATE"),
        organizer=values.get("ORGANIZER"),
        hostclub=values.get("HOSTCLUB"),
        course=POOL_COURSES.get(_number(values.get("COURSE"))),
        timing=TIMINGS.get(_number(values.get("TIMING"))),
        deadline=_deadline(values.get("DEADLINE")),
    )
    if values.get("FACILITYNAME"):
        _add(meet, "FACILITY", name=values["FACILITYNAME"])
    _pool(meet, _number(values.get("LANEMIN")), _number(values.get("LANEMAX")))

    events = {
        e["swimeventid"]: e
        for e in tables.get("events", [])
        if e.get("swimeventid") is not None
        and e.get("eventnumber") is not None
        and e.get("round") not in NOT_SWUM_ROUNDS
    }
    # A heat is written under the event it is swum in: an extra heat's
    # `seedeventid`, else its own event (`heat.swimeventid`, the timed final).
    heats = {}
    for h in tables.get("heats", []):
        if h.get("heatnumber") is None or h.get("swimeventid") not in events:
            continue
        seed_event = h.get("seedeventid")
        under = seed_event if seed_event in events else h["swimeventid"]
        heats[h["heatid"]] = {**h, "under": under}
    # Who swims in each heat, for the EVENT status MM exports.
    seated = {
        r["heatid"]
        for table in ("entries", "relays")
        for r in tables.get(table, [])
        if r.get("heatid") in heats
        and r.get("lane") is not None
        and STATUSES.get(r.get("resultstatus") or 0) not in NOT_SWIMMING_ENTRY_STATUSES
    }

    sessions = sorted(
        tables.get("sessions", []),
        key=lambda s: (s.get("sessionnumber") or 0, s.get("date") or ""),
    )
    session_events = {}
    for e in events.values():
        session_events.setdefault(e.get("swimsessionid"), []).append(e)
    for evs in session_events.values():
        evs.sort(
            key=lambda e: (e.get("sortcode") or 0, e["eventnumber"], e["swimeventid"])
        )

    holder = _add(meet, "SESSIONS")
    known = {s.get("swimsessionid") for s in sessions}
    for s in sessions:
        session = _add(
            holder,
            "SESSION",
            number=s.get("sessionnumber"),
            name=s.get("name"),
            date=s.get("date"),
            daytime=s.get("daytime"),
            endtime=s.get("endtime"),
            warmupfrom=s.get("warmupfrom"),
            warmupuntil=s.get("warmupuntil"),
            course=POOL_COURSES.get(s.get("course") or 0),
        )
        _pool(session, s.get("lanemin"), s.get("lanemax"))
        _events(
            _add(session, "EVENTS"),
            session_events.get(s.get("swimsessionid"), []),
            tables,
            heats,
            seated,
        )
    # An event in no session MM has: kept, outside any session, so its heats
    # still reach the board.
    orphans = [
        e for sid, evs in session_events.items() if sid not in known for e in evs
    ]
    if orphans:
        _events(_add(meet, "EVENTS"), orphans, tables, heats, seated)

    _clubs(meet, tables, heats)
    return root


def _events(parent, events, tables, heats, seated):
    groups = {}
    for g in tables.get("agegroups", []):
        groups.setdefault(g.get("swimeventid"), []).append(g)
    under = {}
    for h in heats.values():
        under.setdefault(h["under"], []).append(h)
    for e in events:
        eid = e["swimeventid"]
        own = sorted(under.get(eid, []), key=lambda h: h["heatnumber"])
        # The EVENT status MM exports: `OFFICIAL` once every heat with swimmers
        # is, else `SEEDED`; none without a heat.
        swum = [h for h in own if h["heatid"] in seated]
        if swum and all(h.get("racestatus") == 5 for h in swum):
            status = "OFFICIAL"
        else:
            status = "SEEDED" if own else ""
        prev = e.get("preveventid")
        event = _add(
            parent,
            "EVENT",
            eventid=eid,
            number=e["eventnumber"],
            round=ROUNDS.get(e.get("round") or 0),
            gender=GENDERS.get(e.get("gender") or 0),
            preveventid=prev if isinstance(prev, int) and prev > 0 else None,
            status=status,
        )
        style = e.get("stroke")
        _add(
            event,
            "SWIMSTYLE",
            distance=e.get("distance"),
            relaycount=e.get("relaycount"),
            stroke=STROKES.get(style) if style is not None else None,
            name=e.get("stylename"),
            code=e.get("stylecode"),
            swimstyleid=_positive(e.get("styleuid")),
        )
        # MM gives an event the file had no age group for one of its own, open
        # both ways and unnamed, which its export leaves out.
        own_groups = [
            g
            for g in sorted(
                groups.get(eid, []),
                key=lambda g: (g.get("sortcode") or 0, g.get("agegroupid") or 0),
            )
            if _text(g.get("name"))
            or (g.get("agemin") or -1) > 0
            or (g.get("agemax") or -1) > 0
        ]
        if own_groups:
            holder = _add(event, "AGEGROUPS")
            for g in own_groups:
                _add(
                    holder,
                    "AGEGROUP",
                    agegroupid=g.get("agegroupid"),
                    agemin=g.get("agemin"),
                    agemax=g.get("agemax"),
                    name=g.get("name"),
                )
        if own:
            holder = _add(event, "HEATS")
            for h in own:
                final = _text(h.get("finalcode")).upper()
                _add(
                    holder,
                    "HEAT",
                    heatid=h["heatid"],
                    number=h["heatnumber"],
                    daytime=h.get("daytime"),
                    status=HEAT_STATUSES.get(h.get("racestatus")),
                    agegroupid=_positive(h.get("agegroupid")),
                    # Splash's `F`, an age group's only final, is exported as
                    # no letter at all.
                    final=final if final != "F" else None,
                )


def _swims(parent, swims, heats):
    """The ENTRY and RESULT of each seeded swim, an athlete's or a relay's:
    *swims* is `(row, legs)`, *legs* a relay's `(number, athleteid)`."""
    entries, results = _add(parent, "ENTRIES"), _add(parent, "RESULTS")
    for row, legs in swims:
        heat = heats[row["heatid"]]
        status = STATUSES.get(row.get("resultstatus") or 0, "")
        entry = _add(
            entries,
            "ENTRY",
            eventid=heat["swimeventid"],
            heatid=row["heatid"],
            lane=row["lane"],
            entrytime=_seed(row.get("entrytime")),
            entrycourse=_course(row.get("entrycourse")),
            status=status if status in NOT_SWIMMING_ENTRY_STATUSES else None,
        )
        if legs:
            holder = _add(entry, "RELAYPOSITIONS")
            for number, athlete in legs:
                _add(holder, "RELAYPOSITION", athleteid=athlete, number=number)
        _add(
            results,
            "RESULT",
            eventid=heat["swimeventid"],
            heatid=row["heatid"],
            lane=row["lane"],
            swimtime=wire_time(row.get("swimtime")) or "NT",
            status=status,
        )


def _clubs(meet, tables, heats):
    """Every club, with its athletes and relays and their seeded swims. Every
    athlete is written, for a relay's swimmers too; one of no club MM knows goes
    under a club with no name."""
    clubs = {c["clubid"]: c for c in tables.get("clubs", [])}
    members, teams = {}, {}
    for a in tables.get("athletes", []):
        club = a.get("clubid") if a.get("clubid") in clubs else None
        members.setdefault(club, []).append(a)
    for r in tables.get("relays", []):
        club = r.get("clubid") if r.get("clubid") in clubs else None
        teams.setdefault(club, []).append(r)
    swims = {}
    for r in tables.get("entries", []):
        if r.get("heatid") in heats and r.get("lane") is not None:
            swims.setdefault(r.get("athleteid"), []).append(r)
    legs = {}
    for p in tables.get("legs", []):
        if (p.get("relaynumber") or 0) >= 1 and p.get("athleteid") is not None:
            legs.setdefault(p["relayid"], []).append((p["relaynumber"], p["athleteid"]))

    holder = _add(meet, "CLUBS")
    for cid in [*sorted(clubs), None]:
        if not members.get(cid) and not teams.get(cid):
            continue
        c = clubs.get(cid, {})
        club = _add(
            holder,
            "CLUB",
            code=c.get("code"),
            shortname=c.get("shortname"),
            name=c.get("name"),
        )
        if members.get(cid):
            athletes = _add(club, "ATHLETES")
            for a in sorted(members[cid], key=lambda a: a["athleteid"]):
                athlete = _add(
                    athletes,
                    "ATHLETE",
                    athleteid=a["athleteid"],
                    lastname=a.get("lastname"),
                    firstname=a.get("firstname"),
                    nameprefix=a.get("nameprefix"),
                )
                if swims.get(a["athleteid"]):
                    _swims(
                        athlete, [(row, None) for row in swims[a["athleteid"]]], heats
                    )
        if teams.get(cid):
            relays = _add(club, "RELAYS")
            for r in sorted(teams[cid], key=lambda r: r["relayid"]):
                relay = _add(
                    relays,
                    "RELAY",
                    relayid=r["relayid"],
                    number=_positive(r.get("teamnumber")),
                    name=r.get("name"),
                )
                if r.get("heatid") in heats and r.get("lane") is not None:
                    _swims(relay, [(r, sorted(legs.get(r["relayid"], [])))], heats)
