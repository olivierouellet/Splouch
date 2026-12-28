# Meet Manager's database server: the whole meet, live

> **Built** (`server/routes/mm_database.py`), from MM 11.85476: items 1 to 4 of the
> [Decision gate](#decision-gate-is-the-schema-readable-and-stable) pass on one real meet
> database, with every result and heat status MM offers (see
> [Capture findings](#capture-findings-2026-12)). Whether the schema holds across MM
> versions is answered from MM's schema history and release notes
> ([MM versions](#5-mm-versions)), from 11.75980 on; a layout that differs still stops the
> reader rather than being guessed at. It
> is the live path for official results, with the Samba drop box
> ([meet-manager-dropbox.md](meet-manager-dropbox.md)) and `/mm` alongside, and the FTP
> receiver ([meet-manager-ftp.md](meet-manager-ftp.md)) is no longer needed. Not yet run
> on a Pi.
>
> It reads the whole meet: sessions, events, rounds, age groups and finals, each heat's
> lanes, times and statuses, and the results, written as the Lenex MM would export
> (`server/meet_parsers/mm_export.py`) and read by the meet file's parser
> ([The whole schedule from the database](#the-whole-schedule-from-the-database)). The
> meet file names the meet and stands in for the database when it cannot be read. The
> document it writes is checked against MM's export on a made-up meet only: the check
> against the captures is still to run.

## Context

Official results reach the Pi as a Lenex file: uploaded on `/mm`
([meet-manager-results.md](meet-manager-results.md)) or saved into the drop box. Either
way, someone at the Meet Manager (MM) PC has to export the meet, or MM's Live Results has
to write a Lenex file. When Live Results writes that file is still unknown: it may only
happen once every event is official.

MM can keep a meet in a database server instead of its Access `.mdb` file. If the server
Pi read that database, it would see each heat's results the moment they are entered, and
nobody would have to export anything.

[meet-manager-results.md](meet-manager-results.md) set the database server aside as
"too hard for operators who aren't technical". That still holds for a site that runs on
the default `.mdb`. This note is for sites that already run, or are willing to run, a
database server for MM, usually larger meets with several MM clients.

## Source: MM on a database server

From Splash's *Using a database server* guide
([Database_Server.pdf](https://wiki.swimrankings.net/images/f/f8/Database_Server.pdf),
April 2024):

- **Servers:** PostgreSQL (Splash ships a 15.5 Windows installer), MariaDB or MySQL.
  PostgreSQL is the author's preferred choice.
- **One database per meet.** MM creates the tables in an empty database the first time it
  opens it, and opens only empty databases or MM ones. Database names are lowercase
  `a-z0-9` and start with a letter.
- **Live writes:** "All changes done on one computer should immediately be visible on all
  other client computers." MM's clients don't need to reload, so a reader that polls sees
  what MM sees.
- **Setup:** the default install, then one line in `pg_hba.conf` (the guide's example is
  `host all all 0.0.0.0/0 scram-sha-256`). MM logs in as `postgres` (or `root` for
  MariaDB), through *File → Open Meet from Server…*.
- **Migration:** MM's restore dialog takes a `.smb` backup or a `.mdb` file and writes it
  into a server database.
- **Not covered by the guide:** the table schema, access by third-party programs, and
  whether the feature depends on the MM licence.

## Decision gate: is the schema readable and stable?

The tables are MM's internal ones and nothing documents them. Before building anything:

**Capture.** On a Windows PC with MM and PostgreSQL 15, restore a real meet (a `.smb`
backup or a `.mdb`) into a new database. Swim it partly: some heats official, one
entered but not official, one DSQ, one relay. Then `pg_dump --schema-only` and a
`pg_dump --data-only` of that database, and note the MM version. Keep both dumps as test
fixtures.

From the dump, record:

1. the tables and columns behind each Lenex concept used by
   `server/meet_parsers/lenex_parser.py`: meet, session, event, heat, lane/entry,
   athlete, relay, result time, result status (`DSQ`, `DNS`, …), and heat or event
   status (`OFFICIAL` vs `INOFFICIAL`);
2. how times are stored (hundredths as an integer, text, an interval) and how a "no time"
   is written;
3. the meet name and session dates, which must give the same `meet_uid` as the start-list
   export;
4. whether there is a cheap change marker (a timestamp, a version or sequence column) to
   poll, or whether each poll must reread the results;
5. whether the same schema is in the `.mdb` (open it with `mdb-tables` and `mdb-schema`
   from mdbtools).

**Then a second dump** of the same meet from a later MM release, to see how much the
schema drifts between versions.

- **Build it** if items 1 to 3 map cleanly and the two versions agree, or differ in ways
  a version check can handle.
- **Don't build it** if the results or the official flag can't be found without guessing,
  or if the schema moves between minor releases. The drop box stays the path.

The second dump was not needed: MM's own schema history and its release notes answer the
question (see [MM versions](#5-mm-versions)).

## Capture findings (2026-12)

**Source.** One real one-session meet (December 2026, 22 events, 84 heats, 424
individual results, 14 relays), swum to the end. MM 11.85476, `BSDB_DDL_VERSION_APPLICATION`
`20260901` and `DB_DDL_VERSION_BASE` `20260801` in `bsglobal`. The site ran
PostgreSQL **18** (EDB's Windows installer), not Splash's 15.5. MM's Lenex results export
of the same database was compared lane by lane: all 438 results agree, with the same
time and status. Two more copies of the same meet, edited by hand in MM to set every result
status and every heat status it offers, were compared the same way with their own
exports. None of the databases is in the repository: they hold real swimmers and the meet's
settings (see *Security* below).

### 1. Lenex concepts → tables

| Lenex | Table | Columns used |
| --- | --- | --- |
| MEET | `bsglobal`, row `MEETVALUES` | `NAME=S;…` in a `KEY=TYPE;value` text block, one per line |
| SESSION | `swimsession` | `startdate` (date), `daytime` (time of day, on a dummy date), `sessionnumber` |
| EVENT | `swimevent` | `eventnumber`, `round`, `swimsessionid`, `officialat` |
| HEAT | `heat` | `swimeventid`, `heatnumber`, `racestatus` |
| RESULT (individual) | `swimresult` | `heatid`, `lane`, `swimtime`, `resultstatus`, `athleteid` |
| RESULT (relay) | `relay` | the same columns as `swimresult`: a relay row is its own entry and result |
| SPLIT | `split`, `relaysplit` | `swimresultid`, `distance`, `swimtime` |

`swimresult` and `relay` also carry `padtime` (the touchpad time) and `backuptime1` to `3`,
so the official time and the console's can be told apart.

### 2. Times and statuses

- **Times** are integer milliseconds (`140110` is 2:20.11). `0` is no time. `padtime`
  and `entrytime` use `2147483647` for none; an ENTRY writes that entry time as
  `entrytime="NT"`, and so does the reader.
- **`resultstatus`**, confirmed against the Lenex exports (`swimresult` and `relay` alike),
  except 7 to 11:

  | Value | Lenex `status` | MM's menu (en / fr / es) | In Lenex 3.0 | In `NON_FINISH_STATUSES` |
  | --- | --- | --- | --- | --- |
  | 0 | (none: a finish) | valid result / résultat valide / resultado válidos | — | — |
  | 1 | `EXH` | exhibition swim / hors concours / exhibición | yes | no: a finish, on purpose |
  | 2 | `DSQ` | disqualified / disqualifié / descalificado | yes | yes |
  | 3 | `DNS` | did not start / forfait non déclaré / no presentado | yes | yes |
  | 4 | `DNF` | did not finish / abandon / retirado | yes | yes |
  | 5 | `DSQ` | disqualified (full) / disqualifié (antisport.) / disqualified (full) | yes | yes |
  | 6 | `WDR` | withdrawn / forfait déclaré / baja | yes | yes |
  | 7 | `SUI.DSQ10`, read as `DSQ` | DQ. 10 | no: Splash's | yes, as `DSQ` |
  | 8 | `SUI.DSQ20`, read as `DSQ` | DQ. 20 | no: Splash's | yes, as `DSQ` |
  | 9 | `SUI.RED10`, read as `DSQ` | Red.10 | no: Splash's | yes, as `DSQ` |
  | 10 | `SUI.RED20`, read as `DSQ` | Red.20 | no: Splash's | yes, as `DSQ` |
  | 11 | `SUI.RED60`, read as `DSQ` | Red.60 | no: Splash's | yes, as `DSQ` |
  | 12 | `SICK` | sick / malade / baja por enfermedad | yes | yes |
  | 13 | `OTL` | out of time limit / temps hors limite / tiempo fuera de límite | no: Splash's | yes |
  | 14 | `ADV` | adverted / annoncé / amonestado | no: Splash's | no: a finish |
  | 99 | `RJC` | rejected / rejeté / inscripciones rechazadas | no: Splash's | yes |

  - 5 is a disqualification for unsportsmanlike conduct (the French label is short for
    *disqualifié pour un comportement antisportif*). Lenex has no code for it, so the
    export writes a plain `DSQ`, and the database is the only place that tells the two
    apart.
  - 7 to 11 are in no capture. MM's own list of status names (in `Meet.exe` of the
    demo, January 2023) runs `EXH`, `DSQ`, `DNS`, `DNF`, `WDR`, `SUI.DSQ10`,
    `SUI.DSQ20`, `SUI.RED10`, `SUI.RED20`, `SUI.RED60`, `SICK`, `OTL`, `ADV`: with 5,
    which has no name of its own, after `DNF`, every captured code falls in its place.
    The labels are MM's short ones (`DQ. 10`, `Red.10`). They look like Swiss
    disqualifications and reductions; what the export writes for them is not known,
    and the reader reads them all as `DSQ`, so that none counts as a finish.
  - In French, `DNS` is *forfait non déclaré* and `WDR` *forfait déclaré*: both are a
    swimmer who did not swim, told apart by whether the withdrawal was announced.
  - MM keeps the time typed or timed on the lane whatever the status, and the export
    writes it too (in the edited copy, a `DNS` with 2:00.63). The reader drops it for a
    non-finish, as the Lenex parser does.
  - `OTL`, `ADV` and `RJC` are Splash's own codes. `ADV` (*amonestado*: cautioned) is a
    warning on a swim that still counts; `OTL` is a swim over the event's time limit and
    `RJC` a rejected entry. The Lenex parser counts `OTL` and `RJC` as non-finishes and
    `ADV` as a finish, and the reader does the same.
  - `swimresult.lateentry` `T` is Lenex `late="yes"`.
- **Times of day** (`heat.daytime`, `swimevent.officialat`) are stored on the date
  `1000-01-01`: only the time part means anything. The day comes from the session.

### 3. When a result is official

How MM is used at the pool (from the site's operator):

1. When every heat of an event is official, MM shows a green check with `???` beside it.
2. The results are printed and taken to the referee.
3. Once the referee accepts them, the operator double-clicks `???`, and MM shows the time
   of that approval in its place. This is `swimevent.officialat`.
4. Coaches then have 30 minutes to ask for a correction. After that, the results are final.

In the capture every heat has `racestatus` 5, and the Lenex export writes every HEAT and
EVENT `OFFICIAL`. Event 22 is `OFFICIAL` in the export too, although its `officialat` is
empty: nobody marked the referee's approval for the last event. So:

- **Lenex `OFFICIAL` = every heat at `racestatus` 5.** This is what `/mm` and the drop box
  already show as official, and the database reader can give the same thing.
- **`officialat`** is a later, stricter step that Lenex does not carry: the referee's
  approval, which starts the protest window. Splouch could show it (for example "approved
  at 10:35", or final 30 minutes later), but nothing in `S-22` needs it.

The edited copies send three heats (two of event 20, one of event 21) back to
unofficial, then add three empty heats to event 22 and give each one of the statuses MM
offers for a heat that has not been swum:

| `racestatus` | MM's menu (en / fr / es) | Lenex HEAT | Lenex EVENT |
| --- | --- | --- | --- |
| `NULL` | (none) | no `status` | — |
| `NULL` | created / créée / creados: MM does not keep it | no `status` | — |
| 2 | (not in the menu: set by a Lenex import) | `SEEDED` | `SEEDED` |
| 3 | running / en cours / running | `RUNNING` | — |
| 4 | unofficial / inofficielle / provisional | `UNOFFICIAL` | `SEEDED`, as soon as one of its heats is 4 |
| 5 | official / officielle / árbitro | `OFFICIAL` | `OFFICIAL`, once every heat that has swimmers is 5 |

- MM 11 writes the spec's `UNOFFICIAL`, not the `INOFFICIAL` that the comment in
  `lenex_parser.py` attributes to Splash. Both are already in `SWUM_HEAT_STATUSES` and
  out of `KEPT_HEAT_STATUSES`, so the parser drops these heats' results, as intended.
- **`officialat` stays set** when a heat goes back to unofficial (events 20 and 21 keep
  theirs). It is never enough on its own: a result is official only while its heat is 5.
- Event 22 stays `OFFICIAL` with its empty heats, one of them `RUNNING`: the EVENT
  status only counts heats with swimmers in them.
- 2 appeared only in the imported meets of the schedule capture (three heats whose file
  said `SEEDED`), and the export writes it back as `SEEDED`. 0 and 1 never occurred, and
  the menu has no other choice: they are either unused or something MM sets on its own.
  The reader keeps 5 and nothing else, so it does not need them.
- The export of this copy was taken a minute before the database was copied, and holds
  three empty heats (in events 21 and 22) that were deleted in between: a reminder that an
  export and the database can disagree for as long as someone is editing.

### 4. Meet identity and change marker

- **`meet_uid`:** the Lenex MEET `name` is `MEETVALUES` `NAME`, and the SESSION `date` is
  `swimsession.startdate`. Both are read as is, so the database gives the same `meet_uid`
  as the start-list export.
- **Change marker: `bsmessage`.** MM's clients notify each other through this table: an
  auto-increment `bsmessageid`, `created`, and a text `data` like
  `<client id>TBSNotificationMessage;HEAT;0;3;<heatid>` (also `SWIMRESULT`, `RELAY`,
  `SWIMEVENT`, `ATHLETE`, `AGEGROUP`) or `TBSMsgCommand;…`. 11 client ids wrote to it during the meet. A
  poll can read `max(bsmessageid)` and reread the results only when it moved.
  `syncmodified`, present on most tables, is never filled. MM seems to prune old rows:
  the capture keeps ids 903 to 3882.

### 5. MM versions

The capture is MM 11.85476 (19 October 2026), the latest release. Two sources stand in
for a dump from another version:

- **MM's schema history.** `Meet.exe` of the demo (January 2023) carries every step that
  upgrades a meet database: numbered ones up to 00.83, then ten dated ones from 2019-09-19
  to 2022-12-01. Each adds a table or a column or fixes data (a region code, a default);
  none renames or drops a column. Every column the reader queries is already there.
- **The [release notes](https://wiki.swimrankings.net/index.php/Meet_Manager:Release_Notes)**,
  which never name the database server or the schema, but date the features behind what
  the capture has and the demo lacks:

  | MM | Released | Release note | In the database |
  | --- | --- | --- | --- |
  | 11.75980 | 6 February 2023 | the state of heats, events, sessions and the meet handled anew; a meet it updates no longer opens in older versions | how `heat.racestatus` and the event states are stored, probably |
  | 11.76727 | 15 May 2023 | a new type of event, the time trial | `round` 17 `TIMETRIAL` |
  | 11.80168 | 5 August 2024 | a separate heats event for each event; event fields *round name* and *one round*, a heat *code* (for Quantum) | `round` 18 `EXTRAHEATS`, `heat.seedeventid`; `swimevent.roundname` and `roundone` |
  | 11.85476 | 19 October 2026 | an *official at* time on each event | `swimevent.officialat` |

So the schema grows with MM's features and keeps what the reader reads. The one change it
could miss is in meaning rather than layout: 11.75980 changed how states are stored, in
columns that older versions also have. MM 11.75980 is the oldest the reader supports. A
check of `BSDB_DDL_VERSION_APPLICATION` against it waits for that version's schema date,
which is between 20221201 (the demo's last step) and 20260901 (the capture's).

### 6. Not checked yet

- The `.mdb` variant (gate item 5).
- MM before 11.75980: how it stores heat and event states.
- What sets `racestatus` 0 and 1, if anything does.

### Security

- `bsglobal` keeps MM's settings in plain text, the SwimRankings app's meet password and
  the organiser's contact details among them. A reader must select only the rows and
  columns it needs, and no dump goes into `tests/` without the swimmers and these rows
  anonymised.
- The site's MM logged in as `postgres`, from the whole venue subnet. The read-only role
  of the design below is not optional.

## Design

As built. Where the build parted from the plan, the bullet says so.

### 1. Connecting to the MM database

- **The Pi pulls.** The server Pi connects to PostgreSQL on the MM PC (port 5432) over
  the venue LAN. Nothing on the Pi listens, so `ufw` doesn't change. The PC needs its
  `pg_hba.conf` line and a Windows Firewall rule for 5432, scoped to the LAN.
- **A read-only role, never `postgres`.** `docs/admin.md` gives the operator two short
  SQL scripts for pgAdmin: once per server, a `splouch` login; once per meet database,
  `GRANT CONNECT` on it, `USAGE` on `public` and `SELECT` on the twelve tables the reader
  uses (nine until the whole schedule was read: a database granted then needs
  `swimevent`, `swimstyle` and `agegroup` too). The Pi then can't change or delete anything in the official results, even
  through a bug of ours. *Changed:* no `ALTER DEFAULT PRIVILEGES`. Default privileges are
  per database, so they would have to go into `template1`, and they would grant every
  table MM makes, not twelve; a meet database is set up by hand in pgAdmin anyway, so three
  more lines there keep the grant to what is read. A table can't be narrowed to the rows
  and columns read: the login can read MM's settings in `bsglobal`, and the birth dates,
  licences and contact details in `athlete` and `club`, which `docs/admin.md` says.
- **Settings:** off by default. Host, database name, user and password, set in
  Settings → Meet Setup, with a *Test connection* button that reports the MM version
  found and whether the schema is one we know. *Changed:* the drop box's password lives
  only in Samba, so this one is in `settings.json` (mode 0600, and in a Settings backup
  like the rest), out of the generic Settings form, and never sent back to a page.
- **psycopg 3**, `psycopg[binary]`, now a server dependency: its wheel carries libpq,
  and `uv.lock` has the `manylinux_2_28_aarch64` one for Python 3.13. Imported only once
  the reader connects. (The licence table in `docs/development.md` is for frontend
  assets, so it has no row for it.) Still to see: the wheel installing on a Pi.
- **PostgreSQL only** at first. MariaDB/MySQL would need a second driver and a second
  set of queries; add them only if a site asks.

### 2. Reading the meet

- A daemon thread, like the drop box watcher, polls every 5 s while a meet is loaded and
  no test session is running. Each poll reads `max(bsmessageid)`; the meet is read
  again only when it moved, the loaded meet changed, or a minute went by (MM prunes
  `bsmessage`, and a notification it never wrote must not hide a change for long).
- **Read-only transactions** (`SET TRANSACTION READ ONLY`), short, with a statement
  timeout, so a slow query never holds anything MM needs. One `REPEATABLE READ`
  transaction a read, so the heats, lanes and results agree with each other.
- **Same meet only.** The database's meet name and session dates go through the same
  `meet_uid` computation as the Lenex start list. A different meet is refused and logged,
  and never replaces the loaded one.
- **What is read:** the meet's values (`bsglobal` `MEETVALUES`), every session, event
  and its style (`swimsession`, `swimevent`, `swimstyle`), every age group and heat
  (`agegroup`, `heat`), every seeded swim (`swimresult` and `relay`, with `athlete`,
  `club` and `relayposition`). `read_meet` gives the rows as they are, one list per
  table.
  - Times of day to the nearest minute: MM keeps `08:47:59.999998` and exports `08:48`;
    midnight is none. Dates as `YYYY-MM-DD`.
  - A session's end and warm-up times are read when the layout has the columns, and
    left out otherwise: the captures did not name them (`OPTIONAL`).
- **Written as MM's export** (`meet_parsers/mm_export.py`, `document`), with the
  mappings of [What was mapped](#what-was-mapped), then read by the meet file's own
  parser (`lenex_parser.read_lenex`, given the root element: no XML text in between).
  MM's quirks are kept, so that the document reads as the export does: a heat goes
  under the event it is swum in (an extra heat's `seedeventid`), and the entries under
  their athletes and relays with the timed final's `eventid`; the rounds no one swims
  (10 to 16), the age group MM makes for an event that has none, and Splash's `F` for
  an age group's only final are left out; the EVENT status is `OFFICIAL` once every
  heat with swimmers is, `SEEDED` otherwise, and none without a heat. Names and clubs
  come out of the parser's own `_last_name` and `_club_short`, and a relay with no
  name is "club name + team number", as for a file.
  - A swimmer who will not swim (`WDR`, `SICK`, `RJC`, `DNS`) has that status on the
    ENTRY, so the parser leaves the lane empty. Every seeded swim has a RESULT, `NT`
    when there is no time.
  - An entry with no heat (withdrawn before seeding, a final's reserve) is in no lane
    and is left out; a heat of no event too.
- **The meet shown is the database's** (`state._shown`), under the loaded meet file's
  `meet_uid`, whatever sessions MM has added (`_Meet.uid`). The file is still read: it
  names the meet, and gives the meet's own details the database has none of (the
  organiser, the host club and the pool's address are absent from the imports'
  `MEETVALUES`). *Changed:* this replaces the first build, which parsed the file again
  with the database's heats laid over it (`load_lenex(path, database=…)`): that kept the
  file's events, names, rounds and sessions, so an event added in MM waited for a file.
- **Checked against MM's own export:** the first build was, on each of the three
  captures, by `load_lenex(file)` against `load_lenex(file, database=…)`: every round's
  results, heat times and live rounds, and every one of the 438 swims, agreed; and the
  schedule capture's start lists, heat times, results and live rounds, once the reader
  wrote `NT` for no entry time, left out a heat at midnight and read only
  `entrycourse`'s low byte. The document is checked so far on the made-up meet of the
  tests only, `read_lenex(document(tables))` against `load_lenex(export)`, field by
  field. On the captures it is still to run: see [Open points](#open-points).
- **Kept** in `~/SplouchData/mm_database/<meet_uid>.lef` (`state.set_mm_db`): the
  document itself, a Lenex file the Pi or anyone can open, rewritten whole only when it
  changed, so it survives a restart and a lost connection. Nothing is written during a
  test session, and a test session's meet never gets it. The running heat, timers and
  console times are untouched. A `.json` from the first build is not read; the reader
  writes the `.lef` on its first read.

### 3. Failing safely

- **The schema is checked before use.** On connect, the reader checks the tables and
  columns it needs against the known schema(s) from the gate. A mismatch stops the reader
  with a plain message on `/mm` ("Meet Manager X.Y: database layout not recognised, use
  the drop box or `/mm`"). It never guesses at a new layout.
- **A lost connection** (PC asleep, cable out, MM's server stopped) leaves the last
  results in place, retries with a backoff, and shows "Meet Manager database unreachable
  since …" on `/mm`. Nothing on the board changes.
- **Same meet, sessions added.** The database is the loaded meet when it has the file's
  name and every one of the file's session dates (`state.database_meet_uid`): MM can add
  a session, on a day of its own, after the export. A renamed meet or a session moved to
  another day is another meet.
- The drop box and `/mm` keep working alongside. *Changed:* the newer wins, and the
  database is as new as its last read. Every poll that reaches it confirms the meet read
  last (`state.confirm_mm_db`), so while it is read the database is the meet, and a file
  that arrives changes nothing on the screens: a re-export is no newer than the database
  it came from. While the database cannot be read, a file written after its last read is
  newer, and shows until the database answers again; within `MM_DB_LIVE_SECONDS` (30 s)
  of a read, the database stays the meet whatever the file's time. After a restart,
  the last read is the `.lef`'s time.

### 4. Showing it

- `/mm` shows "Connected to Meet Manager database `<name>`, last change at …" and the same
  "heats official" summary as an upload. Settings → Meet Setup has the card, with its
  state.
- `docs/admin.md`, in English and French: installing PostgreSQL from Splash's installer,
  the `pg_hba.conf` line (narrowed to the venue subnet, not `0.0.0.0/0`), the firewall
  rule, the read-only role script, and the Settings card.
- No change to `docs/api.md` or `docs/app.md`: the wire fields of `S-22` stay as they
  are, and the meet the apps get is the same shape whether it came from a file or the
  database.

## Tests

`tests/test_mm_database.py`. *Changed:* the fixture is made up, in MM 11's layout, not a
dump of the capture, which holds real swimmers and MM's settings. Most of it needs no
database: the reader is given a stand-in for the server.

- rows to Lenex: the made-up meet's tables and the export MM would make of them read
  the same, field by field; a lane's swimmer, club and seed, a name prefix, MM's "no
  entry time", a seed in another course, a relay's team name and legs (a reserve and a
  fifth swimmer left out), a swimmer who will not swim, every `resultstatus` and
  `racestatus`, every round code, the rounds no one swims, an event named from its
  style or a style of its own, the age group MM makes up, finals per age group and A
  and B finals, extra heats under their own events, the meet's and the sessions'
  details, an event in no session, an unseeded entry;
- the meet from the database: nothing changes while MM has what the file has; a
  reseed, a scratch, a heat added, a heat time moved; a final seeded in MM becomes the
  live round; an event and a swim-off added in MM, and a session on a new day, which
  keeps the meet's `meet_uid`; the meet's details only the file has; official results,
  an unofficial heat, a heat taken back from official;
- the file and the database: a re-exported file while the database is read changes
  nothing; a newer file while it is not shows until it is read again; another meet,
  and a test session's meet, never get it; it survives a restart, as a `.lef` that
  reads as a meet file; a test session writes nothing; a deleted meet forgets it;
- the reader: off, a test session, no meet, another meet's database, a layout it does
  not know, reading only when `bsmessage` moved or a minute went by, each poll
  confirming the last read, a dropped connection with a growing wait, a file uploaded
  while MM is away;
- Settings: the password is never sent back, a blank one keeps the saved one, and
  settings it could not use are refused; the role script grants every table the
  reader reads.

Against a real PostgreSQL (`TEST_DATABASE_URL`, as for the cloud; skipped without one):
the queries on the fixture, read as the export; a session end time read once the column
is there; a renamed column; a read-only session that cannot write; and the per-meet
script from `docs/admin.md`, which gives a role that can `SELECT` the twelve tables,
cannot `UPDATE`, and cannot read any other.

## The whole schedule from the database

Built, as planned below. The workflow it is for: upload the meet file the day before,
connect to MM's database before the session, and from then on never export again. The
first build covered the heats the file had events for; this covers everything else MM
can change during a meet:

- an event or round added after the export (a swim-off, an extra heat, a final MM adds
  rather than seeds);
- event names, rounds and genders; age groups and their heats; A and B finals;
- sessions: their dates, times and names, and a session added or moved;
- the meet's own details: name, city, pool, course and lanes.

### How

Rather than a second parser, **write the Lenex XML MM would export, from MM's tables,
and give it to the existing parser.** Every rule the parser has (merged rounds, the live
round of a shared number, swim-offs, fastest heats, age-group finals, A and B finals,
names as is, the warnings) then holds unchanged, and the check is mechanical: for a
capture and MM's own export taken at the same moment, `load_lenex(export)` and
`read_lenex(document(tables))` must be equal, field by field. The meet file from the day
before stays the fallback when the database is unreachable. *As built:* the parser is
given the tree, not XML text (`load_lenex` opens a file and hands its root to
`read_lenex`), and the overlay of the first build is gone. Splitting the parser into a
reader of XML and a set of rules over a plain model would let the database skip Lenex
altogether; it changes nothing anyone sees, and can come later.

### What was mapped

Each item: the MM table and columns, what is known, and what a capture must show.

**Schedule capture (2026-12-21).** One PostgreSQL data folder with four meets: three of
the Lenex files in `private/lenex` imported into MM 11.85476 (a five-day long-course
championship with `PRE`/`FIN`, swim-offs, time trials and extra heats; a short-course
meet with A, B and Splash `F` finals and fastest heats; a team festival with relays of up
to eight swimmers), and a small meet made by hand for what those lack (`SEM`,
`TIMETRIAL` with age groups, `EXTRAHEATS`, `FHT`, a style of its own, an athlete with
`nameprefix` and `middlename`), with its export. The imports carry the **structure only**:
sessions, events, styles and age groups, but no heat, club, athlete or entry. MM gives
the imported rows new ids, so events were matched by session number and order: 302
events, 25 sessions and 735 age groups.

**With heats and entries (2026-12-21, same day).** The same data folder again, after
the championship and the short-course meet were imported a second time with their
heats and entries, and the first capture's meet beside them; each with an entries export
and a results export taken just after the copy: 232 events, 716 heats, 5,584 individual
entries and 365 relays compared. In these exports `eventid` and `heatid` are MM's own
ids again. A third copy added the festival (297 heats, 130 relays, eight of them with
eight swimmers) and the hand-made meet with entries, heats and two events MM made
itself, each with its exports. A fourth copy, after event 1's final of the short-course
meet was seeded per age group and its first heat swum, with reserves. A fifth, after
event 29's final was seeded as A, B and C finals for one age group and a single final for
the other, and a swim-off was added to event 30.

| Lenex | MM | Known | To map |
| --- | --- | --- | --- |
| EVENT `number`, `eventid`, `order` | `swimevent.eventnumber`, `swimeventid`, `sortcode` | `eventid` = `swimeventid`; `order` = `sortcode`, which counts from 1 within each session (302 of 302) | — |
| EVENT `round` | `swimevent.round` (smallint) | 1 `TIM`, 2 `PRE`, 3 `SOP` (a swim-off: its own event with the prelim's number, `preveventid` the prelim, one age group, the one tied, and the two swimmers with the tied time as entry time and no `entrycourse`), 6 `SEM`, 8 `FHT`, 9 `FIN`, 17 `TIMETRIAL`, 18 `EXTRAHEATS`. 10 and 11 are events the export leaves out: in the hand-made meet, a 10 linked to the final of event 1 (with its number) and an 11 with no number and no link, as in the first capture. MM's own list of round names (in `Meet.exe` of the demo, January 2023) runs `TIM`, `PRE`, `SOP`, `QUA`, `SOQ`, `SEM`, `SOS`, `FHT`, `FIN`, `CEREMONY`, `BREAK`, `ROUND2` to `ROUND6`: its order matches the six codes captured, so 4 is `QUA`, 5 `SOQ`, 7 `SOS`, 10 a ceremony, 11 a break and 12 to 16 `ROUND2` to `ROUND6`, none of them swims. 17 and 18 are not in that list, which predates them | — |
| EVENT `preveventid` | `swimevent.preveventid` | the Lenex link as is, -1 for none (302 of 302). `roundname` and `roundone` are always empty, `finalorder` always 1 | — |
| EVENT `gender` | `swimevent.gender` | 1 `M`, 2 `F`, 3 `X` (0 in the first capture: no gender) | — |
| EVENT `daytime`, `status` | `swimevent.daytime`, derived | `daytime` rounded to the minute as for heats (23 of 23); empty in every import, and then the export writes none. The status as in section 3, and `RUNNING` for a final with one heat at 5 and the other at 2 (another, at 4 and 2, is `SEEDED`); an event with no heat has none, except one with a `daytime`, written `ENTRIES` (one case) | whether `ENTRIES` follows from the `daytime` or from something else |
| SWIMSTYLE `distance`, `relaycount`, `stroke`, `technique`, `name`, `code`, `swimstyleid` | `swimstyle` via `swimevent.swimstyleid` | `distance` and `relaycount` as is; `stroke` 0 `UNKNOWN`, 1 `FREE`, 2 `BACK`, 3 `BREAST`, 4 `FLY`, 5 `MEDLEY`; `technique` empty. A style of its own has `name`, `code` and `uniqueid` = Lenex `name`, `code` and `swimstyleid` (`Petit chien`, `pc`, 501, stroke 0); the standard styles have neither name nor code | `technique` values (Lenex `KICK`, `DRILL`, …), seen in no capture |
| AGEGROUP `agemin`, `agemax`, `name` | `agegroup` (`swimeventid`, `sortcode`, `agemin`, `agemax`, `gender`, `name`) | ages and names as is, -1 for an open end (735 of 735). An event the file gives no age group gets one from MM: -1 to -1, no name, the event's gender, and the export leaves it out. `agegroup.gender` is always set (1, 2, 3) and the export never writes it. A final per age group: `heat.agegroupid` is HEAT `agegroupid`, MM's own id as the AGEGROUP's (2 of 2), and `swimresult.agegroupid` holds each swimmer's group | — |
| HEAT `final` | `heat.finalcode` | as is for `A`, `B`, `C` (one age group's three finals); `F` for an age group's only final, and the export then writes no `final` (5 heats). The file it came from, MM 11.85099, did write `F` on 7 heats | — |
| HEAT `order` | `heat.sortcode`, `agegrouporder` | `sortcode` (1,084 of 1,084). `agegrouporder` is something else, often empty | — |
| Extra heats: a HEAT inside its EXTRAHEATS EVENT | `heat.seedeventid` | the heat stays the timed final's (`heat.swimeventid`, its entries too, in the final's session), and `seedeventid` names the extra-heats event it is swum in; the export writes the HEAT under that event, with its own `heatid`, number and time, and nothing under the final. Empty for every other heat: the 7 women's 1500 heats are the only ones set, of 1,096 in the five meets. An import can drop the link: the heats then stay under the final in the export too (the men's 1500 of the championship, kept so for comparison) | — |
| HEAT `daytime` | `heat.daytime` | rounded to the minute (1,073 of 1,073); 00:00 or empty is none | — |
| SESSION `number`, `name`, `date`, `daytime`, `endtime`, `warmupfrom`, `warmupuntil`, `course` | `swimsession` | `sessionnumber`, `name`, `startdate`, and the times of day as is (24 of 25; times on a dummy date). `endtime` 00:00 is none. `course` 0 = none (the meet's), 1 `LCM`, 2 `SCM`; MM's list of course names goes on with 3 `SCY`, 4 `SCM33`, 5 `SCM16`, 6 `SCM20`, 7 `OPEN` (open water) and 8 `SCM12`, none in a capture. Several sessions a day and five days checked | 3 to 8 in a capture; the one session whose start and warm-up times differ from the file |
| SESSION POOL lanes | `swimsession.lanemin`, `lanemax`, and `MEETVALUES` `LANEMIN`, `LANEMAX` | equal in all four meets. `lanemin` 0 is a file that gave only `lanemax` (Lenex's default, 1, is not stored) | a meet whose sessions differ |
| MEET `name`, `city`, `course`, `nation`, `state`, `organizer`, `hostclub`, `deadline`, `timing`; FACILITY | `bsglobal` `MEETVALUES` (`KEY=TYPE;value`) | `COURSE` 1 `LCM`, 2 `SCM`, and 3 to 8 as for the session's `course`; `TIMING` 1 `AUTOMATIC`, 3 `MANUAL1`, and from MM's list of timing names 2 `MANUAL3`, 4 `SEMIAUTOMATIC`, 5 `MANUAL2`; `D;` dates are `YYYYMMDDhhmmssfff` (`DEADLINE=D;20260525000000000`). `CITY`, `NATION`, `FACILITYNAME` as is | `TIMING` 2, 4 and 5 in a capture; `ORGANIZER` and `HOSTCLUB`, absent from the imports' `MEETVALUES` |
| ENTRY `status` for a swimmer who will not swim | `swimresult.resultstatus` | the entries export writes `WDR` (6), `DNS` (3), `SICK` (12), `RJC` (99) and `EXH` (1), and nothing for 2, 4, 5, 13 or 14, which only the RESULT carries. A swimmer withdrawn after seeding keeps the heat and lane in both the database and the export; one withdrawn before has `heatid` and `lane` 0 and the export writes neither. Lane 0 is a real lane in a pool from 0 to 9 (254 entries): only `heatid` 0 means unseeded. `swimresult.bonusentry` is Lenex `bonus="yes"`. A **reserve** for a final is an entry of the final with `heatid` and `lane` 0 and its age group in `swimresult.agegroupid` (two for one group, one for the other); `reservecode` stays empty, and the export writes it as an ENTRY, and a RESULT with no time, with no heat or lane: nothing tells it from an unseeded entry but the event's heats being seeded | the order of the reserves, if MM keeps one (entry time would give it) |
| `entrycourse` | `swimresult.entrycourse`, `relay.entrycourse` | the low byte: 0 none (the export leaves it out), 1 `LCM`, 2 `SCM`, for swimmers and relays alike, and 3 `SCY`. MM's own schema upgrade sets 4 to 8 back to 0 in both tables, so an entry course is never one of those. 103 of the festival's entries carry 256 on top (257, 258), which the export does not show: read `entrycourse & 255` | 3 in a capture; what 256 means |
| RELAYPOSITION beyond the fourth swimmer | `relayposition.relaynumber` | as is, 1 to 4 and 1 to 8 for a relay of eight (488 relays); a relay with no swimmers named has no row and the export no RELAYPOSITION | — (MM offers no reserves on a relay: the operator found no way to add one) |
| CLUB `code`, `shortname`, `name`; ATHLETE names | `club`, `athlete` | mapped and checked; `athlete.nameprefix` and `middlename` are Lenex `nameprefix` and `middlename`; `athlete.gender` 1 `M`, 2 `F` (5,584 of 5,584) | a sport class in a last name, seen in no capture |

Not needed for the Schedule and left out: records, time standards, points, judges,
officials, fees, biographies, pictures.

### Captures it needs

Each one is a copy of the meet's PostgreSQL data folder **and** MM's entries export and
results export taken at the same moment. Done: prelims and finals before the finals are
seeded, swim-offs, semifinals, fastest heats, extra heats (with their heats) and time
trials (rounds and links), several days and sessions in long course, a style of its own, withdrawn
swimmers, relays of eight, a final per age group seeded and part swum, with its
reserves, A, B and C finals, a swim-off with its heat. The round codes no capture made (4,
5, 7 and 10 to 16) come from MM's list of round names, in the table above.

## Open points

- **The document against the captures.** For each capture, load its PostgreSQL data
  folder, read it with `read_meet` and check `read_lenex(document(tables))` against
  `load_lenex` of the exports taken with it, field by field: the check the first build
  passed, for the whole meet now. Until then the document is checked on the tests'
  made-up meet only.
- **Column names the captures did not spell out:** the keys `swimsession.swimsessionid`,
  `swimstyle.swimstyleid` and `agegroup.agegroupid` follow MM's naming (`swimevent`
  names the first two, `heat.agegroupid` the third); a layout without them stops the
  reader, naming the column. A session's `endtime`, `warmupfrom` and `warmupuntil` are
  read only when the layout has them.
- What the "To map" column of [What was mapped](#what-was-mapped) still lists: a style's
  `technique`, the session courses and `TIMING` codes no capture had, `ORGANIZER` and
  `HOSTCLUB` (the file's are used meanwhile), the order of a final's reserves.
- The schema date of MM 11.75980, so the reader can refuse an older MM.
- On a Pi and at a pool: the `psycopg` wheel installing, the reader against MM's server
  over the venue network, and MM's own clients not slowed by it.
- Whether Splouch shows the referee's approval (`officialat`) and the end of the protest
  window, beyond what Lenex `OFFICIAL` gives.
- Whether the database server needs a particular MM licence or edition.
- The `.mdb` variant: if capture item 5 shows the same schema, the Pi could read the
  `.mdb` from a Windows share with mdbtools, with no PostgreSQL. Reading an Access file
  while MM writes it is less safe than reading a server, so it would come after the
  PostgreSQL path, if at all.
