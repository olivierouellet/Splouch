# Several pools, one meet file

**Status: plan, not built.** Nothing here is in the code yet. Parts 3 and 4 change the
apps' contract (`docs/api.md`, `docs/app.md`) when they land, so the
[iOS](https://github.com/olivierouellet/Splouch-ios) and
[Android](https://github.com/olivierouellet/Splouch-android) repos follow them. One
part of it, the Schedule showing one session at a time (Part 4), changes the apps for
every meet, not only meets with several pools.

## The problem

Some meets race in two or more pools at the same time from one meet file, so one
schedule. Each pool has its own timing console, so each needs its own Pi. Today:

- **Each Pi already follows its own console.** The console sends the event and heat,
  and the Pi looks them up in the file. Live times and names are right in every pool.
- **"Next heats" and the schedule are wrong.** They assume one pool working through
  the whole file ([`meet_data.heat_order`](../../server/meet_data.py)), so pool B's
  board announces pool A's heats, and the operator's Next button lands on them.
- **The cloud mixes the pools.** The meet id is `hash(organizer key, meet_uid)`
  ([`cloud_registry.meet_id_for`](../../cloud/cloud_registry.py)). Two Pis with one
  key and one file get the same id, the second register takes the relay socket
  ([`cloud_server`](../../cloud/cloud_server.py) `register`), and phones see the two
  pools' frames in turn.
- **Workaround until this ships:** one organizer key per pool. Two picker cards with
  the same name, each with only its own pool's console times.

Lenex has no field that puts an event or a heat in one of several pools: `POOL` on
`MEET` and `SESSION` describes the pool (lanes, course), not which one. The split has
to come from the operator. Organizers often name the sessions after the pool
(*Bassin A — samedi am*), which helps people read it but is free text a program
can't rely on.

## How meets split their pools

A 50 m pool split by a bulkhead into two 25 m courses (A and B) is the common case;
two separate pools are the other. The Olympics and World Championships race in one
pool and never meet this. Meets that do split share the swims in one of these ways,
and can change from one session to the next:

| Pattern | Example | Same event in both pools at once? |
| --- | --- | --- |
| **By session** (most common) | Girls in session 1, pool A, while boys swim session 2 in pool B | no |
| **By gender, in one session** | One session holds both; girls' events in A, boys' in B | no |
| **By event** | Events 21-40 in A, 41-60 in B | no |
| **By heat** | Odd heats in A, even heats in B, same event | **yes** |

A typical weekend mixes them: heats split by session or by heat in the morning,
finals all in pool A in the evening, pool B idle.

## Terms

| Term | Meaning |
| --- | --- |
| **pool** | one course with its own console and its own Pi. A bulkhead makes two |
| **pool id** | `a`, `b`, `c` or `d`, picked on the Pi. Stable, never typed, never shown alone |
| **pool name** | what people read: set on the Pi, else the name of the session the pool is swimming |
| **share** | which heats of a session a pool swims: `all`, `girls`, `boys`, `odd`, `even`, `events`, `none` |
| **split** | one pool's shares, one per session of the meet file |
| **current session** | the session of the heat on a pool's console |

A Pi with no pool id is a single-pool meet and behaves exactly as today, on the Pi,
on the cloud and on the phones, except for the one-session-at-a-time Schedule (Part
4). Everything else below is additive to that.

## Part 1 — the Pi

### Settings

In **Settings → Meet → Pool**, beside lanes, first lane, length and touchpads
([`settings/meet.html`](../../server/templates/settings/meet.html)):

```text
Pool          [ Only pool ▾]       Name [                 ]
                Only pool                 (empty: the session's name)
                A · B · C · D

This pool's swims    (shown once a pool is picked)
  Sat 15 · 1 · Bassin A — filles am   ‖ [ Whole session  ▾]
  Sat 15 · 2 · Bassin B — garçons am  ‖ [ Not this pool  ▾]
  Sat 15 · 3 · Finales                  [ Whole session  ▾]
  Sun 16 · 4 · Préliminaires            [ Girls          ▾]  ☐ mixed events too
  Sun 16 · 5 · Préliminaires 2          [ Odd heats      ▾]
  Sun 16 · 6 · Finales                  [ Some events    ▾]  [ 41-60     ]
                                                             20 events: 41 Boys 50 Free … 60 Boys 400 IM
```

- **One row per Lenex session**, read from the file: date, number, name. Choices:
  *Whole session* (default) · *Girls* · *Boys* · *Odd heats* · *Even heats* · *Some
  events* · *Not this pool*.
- **`‖` marks sessions that overlap in time** on the same day (their `daytime` to
  `endtime`): sessions that can only run side by side, in two pools. It's a hint for
  the operator, never a setting by itself.
- **Girls and Boys** go by the event's gender in the file (Lenex `EVENT gender`, `F`
  or `M`). A mixed event (`X`) or one with no gender is in neither, unless *mixed
  events too* is ticked on that row. The parser keeps the gender only inside the
  event's name today; it needs its own field.
- **Some events** takes numbers and ranges (`1-11, 25, 30-34`), with a one-line
  preview under it. A list of 60 checkboxes is too long to check by eye.
- **A file without sessions** (`.hy3`, CSV) shows one row for the whole meet with the
  same choices.
- **The name is optional.** Empty, people read the name of the session the pool is
  swimming (*Bassin A — filles am*), which is how organizers usually name them; filled
  in, the name is used everywhere instead. An empty name with a pool split by heat or by
  gender inside one session would give both pools the same label, so the Pi asks for a
  name then: *Both pools swim session 5: give this pool a name.*
- **A CTS Gen7** already has a pool (1–4) in its console options
  ([`cts_gen7.py`](../../server/console_decoders/cts_gen7.py)). Picking a pool here
  suggests the same number there, and the other way round; they stay two settings,
  since a Gen7's pool numbers follow its own course setup.
- **Labels** go in `shared/locales/` for every locale.

### Storage

Per meet, in the meet profile keyed by `meet_uid`
([`state.apply_meet_profile`](../../server/state.py)), so loading the next file
doesn't carry yesterday's split over:

```json
{ "pool": "b", "pool_name": "",
  "pool_split": { "1": {"share": "none"},
                  "4": {"share": "girls", "mixed": false},
                  "5": {"share": "odd"},
                  "6": {"share": "events", "events": "41-60"} } }
```

- **Keyed by session number**, which a re-export keeps; never by position in the
  list, which shifts when Meet Manager adds a session. A file without sessions uses
  `"0"`.
- **A session missing from `pool_split` is `all`.** That is the case for a session
  Meet Manager adds partway through the meet; the operator page says so once:
  *Session 7 is new: check which pool swims it.* No guessing from the day before.
- **A meet split into one file per day** is one meet per file, so the split is set
  each morning, as the other per-meet settings already are.

### Which heats are this pool's

One function, `meet_data.pool_heat(round, heat)`, answers it for everyone below:

- `all` → every heat of the session; `none` → none.
- `girls` / `boys` → every heat of the session's `F` / `M` events, and of its mixed or
  ungendered ones when `mixed` is set.
- `odd` / `even` → by the heat's own number within its event: E1 H1, E1 H3, E2 H1 for
  odd.
- `events` → every heat of the listed events.

### Where it applies

| Place | Change |
| --- | --- |
| `heat_order()` | unchanged: still every heat. Callers below filter |
| Next heats on the boards (`_get_next_heats`) | this pool's heats only |
| Operator Next / Previous (`heat_step`) | skips the other pools' heats |
| Picking a heat by hand | still offers every heat: the operator may need one |
| The Pi's schedule (`/schedule.json`, `/meet`) | every heat, each tagged with its pool (Part 3); the page filters |
| Console times, results | unchanged: whatever the console times |

**The console always wins.** When the console starts a heat this Pi's split gives to
another pool, the board shows it like any heat, and the operator page warns: *Heat 4
of event 12 is set for pool A.* A wrong setting never blanks the board.

### The current session on the Pi

**The clock doesn't pick it.** The current heat comes from the console, and the
session follows from it: the session of the round the heat is in. Saturday's last
heat ends, the console moves to Sunday's first, and "next heats" follows with no help
from the date.

The clock matters in one case only: **a cold start, before the console has sent a
heat.** Today "next heats" then starts at the first heat of the file
([`heat_step`](../../server/meet_data.py) on the `(0, 0)` sentinel), which is
Saturday's first heat on a Sunday morning. With the split:

1. If the Pi's clock can be trusted — NTP synchronized, or the PiRTC installed
   (Settings → System → Clock) — start at this pool's first heat in the first session
   dated today whose end time (`SESSION endtime`, else end of day) has not passed.
2. Otherwise, as today: this pool's first heat in the file.

A pool deck often has no internet and a Pi without an RTC can boot with a wrong date,
so the clock only chooses where "next heats" starts before the console speaks; it
never moves the board off what the console says. This fallback helps single-pool
meets too and can ship first.

## Part 2 — the cloud: one meet, several pools

No intermediate "one card per pool" step: the cloud goes straight to one meet. Until
it ships, the workaround above (one key per pool) stands.

The meet id stays `hash(key, meet_uid)`, with no pool in it. Each Pi registers as one
pool of that meet.

### Worker state

In [`cloud_server`](../../cloud/cloud_server.py), `_meets[meet_id]` gains `pools`,
keyed by pool id, each with what is per console today:

```text
_meets[meet_id]
  schedule_data, console_times, settings, …           # per meet, as today
  pools:
    "a": { relay_sid, name, live, last_scoreboard, clock_at,
           last_results, last_next_heats, split, current_session }
    "b": { … }
```

- **Register** replaces the socket of *that* pool only. A Pi with no pool is pool
  `""`, and a second Pi with no pool still takes over, as today.
- **Schedule.** Both Pis load the same file. The cloud keeps the newest
  `schedule_snapshot` from any pool, and tags each heat with the pool whose split
  claims it. Two pools claiming one heat: both are listed, and the admin's meet row
  shows a warning; so does a heat no pool claims (pool `""`), the usual sign of a
  mixed event left out of both a Girls and a Boys share.
- **Console times** merge into one `console_times`, keyed as today by round, event and
  heat. The splits keep heats apart. If two pools time the same heat anyway (a
  setting gone wrong), the latest wins and the cloud logs it.
- **Frames** carry their pool. A socket joins one pool's room (Part 3) and gets that
  pool's join replay: its last scoreboard, results and next heats.
- **Current session** per pool: the session of its current heat, sent to phones with
  the frames, so a phone never works it out from a heat it may not have.
- **Live.** The meet is live while any pool is connected. `meet_live` per pool tells
  a phone on that pool's scoreboard that its Pi dropped while the other still runs.
- **Rolling updates and retirement** wait while any pool is in progress; the meet
  retires when the last pool leaves.

### Control plane

In [`cloud_registry`](../../cloud/cloud_registry.py), the meet row gains `pools` (id,
name, live, last seen) for the picker and the admin's meet table. `assign` places the
meet once; a second pool's Pi is sent to the worker already holding the meet. One key
can drive every pool: the organizer is the same.

### Heat notifications

A swimmer can swim in pool A and pool B in the same session: heat 1 of event 12 in A,
heat 2 of event 14 in B. Their follows must work in both, with nothing for the parent
to set. So **a follow carries no pool**: it stays per swimmer, as today (§5.13), and
the cloud works out the pool of each of the swimmer's heats.

[`cloud_follows`](../../cloud/cloud_follows.py) holds one current heat per meet today.
It becomes one per pool, and each followed heat is watched against its own pool:

- **Upcoming** (`N-05`) counts heats, and estimates minutes, along the followed heat's
  own pool's heats, from that pool's current heat and race starts. *2 heats before* in
  pool B means two of pool B's heats.
- **Heat on the console** (`N-06`) fires on the frame from the heat's own pool, when
  that pool's console moves forward onto it.
- **Each heat is its own notification**, as now. A swimmer with a heat in A at 10:05
  and one in B at 10:20 gets both, each naming its pool: *Pool B · Event 14, heat 2,
  lane 4.*
- **A heat claimed by no pool or by both** is watched in every pool, and notifies on
  the first console to reach it.
- **One pool moving says nothing about the other.** Pool A's console passing event 14
  doesn't make pool B's heat of event 14 "past".

## Part 3 — the contract (`docs/api.md`)

All additive: a field a client doesn't know changes nothing, and a server that sends
none is a single-pool meet. Feature IDs in Part 4 are new; none is renumbered.

| Where | Change |
| --- | --- |
| §5.4 `register` | `pool`: `{"id": "b", "name": "Pool B"}` (`name` `""` → session names), or absent |
| §5.5 `schedule_snapshot` | `pool_split`: the Pi's split, as stored; absent with no pool. Each event's `gender` |
| §5.6 `GET /meets` | `pools`: `[{"id": "a", "name": "Pool A", "live": true}, …]`; absent or one entry → one pool |
| §5.8 schedule | each heat: `pool` (`"a"`, or `""` for none or a single pool). Top level: `pools` as in §5.6, and `sessions` (below) |
| §5.1 `update_scoreboard`, §5.2 `results_snapshot`, §5.3 `next_heats` | `pool` and `session` (the pool's current session number) on each frame |
| §2.1 `meet_live` | `pool`: which pool came or went; absent → the meet |
| §3 cloud sockets | `?pool=b` on `/ws/scoreboard` and `/ws/results` joins that pool's room. Without it: the first pool by id, so an app older than this sees pool A |
| §5.13 follow | unchanged: follows are per swimmer, the cloud finds their pools |
| §4 the Pi | `GET /schedule.json` tags heats and lists `sessions` as §5.8; its sockets are its own pool's |

`sessions` in §5.8, for the one-session Schedule (Part 4), sent for every meet with
Lenex sessions:

```json
"sessions": [ { "number": 1, "name": "Bassin A — filles am", "date": "2026-11-14",
                "start": "2026-11-14T08:30:00-05:00", "end": "2026-11-14T12:00:00-05:00",
                "pools": ["a"] } ]
```

`start` and `end` are aware times, worked out with the Pi's UTC offset, so a phone in
another time zone compares them with its own clock as is. Either is `null` when the
file gives no time. `pools` lists the pools that swim some of it. A meet without
sessions (Hy-Tek) sends `[]`, and the Schedule stays one list, as today.

## Part 4 — the phone apps (`docs/app.md`)

### The Schedule shows one session at a time

For **every meet with sessions**, one pool or several. Today the Schedule is the
whole file with a heading per session (`S-26`); a weekend meet is hundreds of cards,
most of them from another day.

- **A session picker** heads the tab: the sessions by day, by name (`S-26`'s text),
  the current one marked. The list below shows that session's heats only.
- **The current session by default.** The session of the heat on the console — of the
  chosen pool's console when the meet has several (`session` on its frames).
- **It follows the meet on its own.** When the console moves into the next session,
  the Schedule moves with it, scrolled to the current heat (`S-06`). A spectator who
  picked another session by hand (tomorrow's, to look ahead) keeps it until the
  current session changes; then the Schedule follows again.
- **Before any heat**, or with the Pi offline: the device's clock against `sessions`'
  `start` and `end`. The session under way, else the next to start, else the last. A
  phone's clock is right, which a Pi's may not be.
- **Search and filters** (`S-09` to `S-15`) still index the whole meet. With a filter
  on, each session in the picker shows how many heats match there (*Dimanche am · 2*),
  so "when does my kid swim?" is still one look. `S-16` *All heats* and `S-17`
  *Upcoming* work inside the session shown.
- **A notification tapped** (`N-08`) opens the heat's session and pool, scrolled to it.

### The pool choice

Only for a meet whose `pools` has two or more entries. Everyone else sees no control,
no badge, no change.

One choice per meet: *All pools* or one pool, as a segmented control (iOS) or chips
(Android) under the top bar. The Scoreboard and Results need one pool; the Schedule
adds *All*.

- **Labels** are the pool's name; with no name, the name of the session it is swimming
  now, shortened to fit, with the letter in front: *A · filles am*.
- **Remembered per meet** on the device, until the meet leaves the picker. A parent
  sits at one pool all weekend; making them pick again each launch is wrong. This is
  unlike the Schedule filters, which stay session-only (`S-20`).
- **First choice.** With nothing remembered: the pool of the next heat of a followed
  swimmer (`N-02`) if there is one, else the first pool. The Schedule starts on *All*.
- **Schedule with *All*:** the sessions under way in every pool, together. With pools
  split by session, that is two sessions at once (girls in A, boys in B), each under
  its heading; with pools split by heat, one session, each card labelled with its pool.
  Running order is the file's.
- **Schedule with one pool:** that pool's heats, from that pool's current session. The
  other pools' heats are hidden like heats with no filter match (`S-15`).
- **Words** for *Pool*, *All pools* and *Session* are app words (`T-05`); pool and
  session names come from the server as the organizer wrote them, never translated.
- **The web phone page** (`live-mobile.html`, `/meet`) gets the same controls, so a
  phone without the app is not worse off; the pool choice goes in a cookie as other
  web choices do.

### New feature IDs

| ID | Feature | Driven by | Scope | Level |
| --- | --- | --- | --- | --- |
| `S-28` | Schedule: one session at a time, chosen from a session picker at the top; a meet without sessions stays one list | §5.8 `sessions`, `heat.session` | all | must |
| `S-29` | Schedule: opens on the current session and follows it into the next with no tap; a session picked by hand holds until the current session changes. Before any heat, the device clock against `sessions[].start` / `end` | frames' `session`; `sessions[]` | all | must |
| `S-30` | Schedule, filters on: the session picker shows each session's count of matching heats | the whole-meet index of `S-09` | all | should |
| `S-31` | Schedule: each heat card shows its pool's label in the heading, after the time, when the meet has several pools | `heat.pool`, `pools[]` | all | must |
| `S-32` | Schedule: a pool filter, *All* by default; *All* shows every pool's current session together | `heat.pool`, each pool's `session` | all | must |
| `S-33` | Current heat (`S-05`): with *All*, one highlighted heat per pool, each that pool's own current heat | each pool's frames | all | should |
| `P-24` | Picker card of a meet with several pools lists their labels under its name, a struck-through one for a pool that is offline | `GET /meets` → `pools` | all | should |
| `L-27` | Scoreboard: a pool switch above the lane table; one pool at a time, never merged. Switching rejoins `/ws/scoreboard?pool=` | `pools`; `?pool=`; `meet_live.pool` | all | must |
| `L-28` | Scoreboard of a pool whose Pi dropped while the meet is still live: the pool's last frame dimmed, one line that it is offline | `meet_live` with `pool` | all | should |
| `R-12` | Results follow the Scoreboard's pool | `/ws/results?pool=` | all | must |
| `N-14` | A followed swimmer's heats notify in whichever pool each is in, with no pool to set; the text names the pool when the meet has several | the cloud (Part 2), §5.13 unchanged | native | must |

## Order of work

| Step | What | Size | Contract change |
| --- | --- | --- | --- |
| 1 | Pi: cold-start fallback to today's session (Part 1) | small | no |
| 2 | `sessions` in the schedule, and `session` on frames; the apps' one-session Schedule (`S-28`–`S-30`) | medium, per app | additive, new IDs |
| 3 | Pi: pool, name, split per session (Girls and Boys included); next heats, Next button, warnings | medium | no |
| 4 | Cloud: one meet, pool rooms, merged times, per-pool follows | large | additive |
| 5 | Apps and web page: pool choice, labels, filter (`S-31`–`S-33`, `P-24`, `L-27`, `L-28`, `R-12`, `N-14`) | medium, per app | new IDs |

Steps 1 and 2 help every meet, single pool included, and can ship on their own. Step
3 makes each pool's own board right; until step 4, the cloud needs the one-key-per-pool
workaround.

### Tests to add

- `pool_heat` for each share; Girls and Boys with and without mixed events; a file
  without sessions; a session missing from the split.
- The parser keeps each event's gender.
- Next heats and `heat_step` skip the other pool's heats; a heat set for the other
  pool still shows when the console starts it.
- The cold-start fallback with a trusted clock, an untrusted one, and a day with no
  session.
- `sessions` in the schedule: aware times from the Pi's offset, `null` without a time,
  `[]` for a Hy-Tek meet.
- Cloud: two registers with one key and two pools keep both sockets; a second
  register with the same pool replaces only that one; console times from two pools
  merge; a heat claimed by no pool is flagged.
- Follows: one swimmer with heats in both pools gets each notification from its own
  pool's console; *Upcoming* counts along that pool only; pool A passing an event
  doesn't skip pool B's heat of it.

## Open questions

- **Lanes per pool.** Two courses of one bulkhead pool usually have the same lanes,
  but not always. The phone board already reads `num_lanes` from the meet's settings;
  per pool it would come from the pool's `register`.
- **Long session names as labels.** *Bassin A — filles, préliminaires samedi am* won't
  fit a segmented control. The plan shortens it with the letter in front; a real meet's
  names will tell whether that reads well or the Pi should ask for a short name.
- **Mixed events in a Girls/Boys split.** The plan puts them in neither pool unless
  ticked. A meet that runs them will tell which default is right.
