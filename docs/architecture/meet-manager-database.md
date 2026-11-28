# Meet Manager results from its database server

> **Not built.** It waits on one Meet Manager database to study; see
> [Decision gate](#decision-gate-is-the-schema-readable-and-stable). If it passes, this
> becomes the live path for official results, with the Samba drop box
> ([meet-manager-dropbox.md](meet-manager-dropbox.md)) as the fallback, and the FTP
> receiver ([meet-manager-ftp.md](meet-manager-ftp.md)) is no longer needed.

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

## Design (if the gate passes)

### 1. Connecting to the MM database

- **The Pi pulls.** The server Pi connects to PostgreSQL on the MM PC (port 5432) over
  the venue LAN. Nothing on the Pi listens, so `ufw` doesn't change. The PC needs its
  `pg_hba.conf` line and a Windows Firewall rule for 5432, scoped to the LAN.
- **A read-only role, never `postgres`.** `docs/admin.md` gives the operator a short SQL
  script to run once in pgAdmin: create a `splouch` login, `GRANT CONNECT` on the meet
  database, `GRANT SELECT` on the tables MM uses (and `ALTER DEFAULT PRIVILEGES`, so a
  database MM creates later is readable too). The Pi then can't change or delete
  anything in the official results, even through a bug of ours.
- **Settings:** off by default. Host, database name, user and password, set in
  Settings → Meet Setup, with a *Test connection* button that reports the MM version
  found and whether the schema is one we know. The password is stored the way the
  drop box's is.
- **psycopg 3.** It is already used by the cloud, but only in the `dev` group of
  `pyproject.toml`. It would move to the server's dependencies, with psycopg's binary
  wheel for `aarch64` checked on the Pi. Licence table in `docs/development.md`.
- **PostgreSQL only** at first. MariaDB/MySQL would need a second driver and a second
  set of queries; add them only if a site asks.

### 2. Reading results

- A daemon thread, like the drop box watcher, polls every 5 s while a meet is loaded and
  no test session is running. It uses the change marker if capture item 4 found one,
  otherwise a results query small enough to run on every poll.
- **Read-only transactions** (`SET TRANSACTION READ ONLY`), short, with a statement
  timeout, so a slow query never holds anything MM needs.
- **Same meet only.** The database's meet name and session dates go through the same
  `meet_uid` computation as the Lenex start list. A different meet is refused and logged,
  and never replaces the loaded one.
- **Results only.** The queries build the same `LenexData.results` shape the Lenex parser
  produces, `{ev: {heat: {lane: {"time", "status"}}}}`, with the same rule on heat status:
  official heats kept, unofficial ones dropped. They are merged into the loaded meet's
  results, and the schedule is emitted as `_reload_same_meet` does. Start lists still
  come from the Lenex file; reseeds and scratches keep going through `/mm` or the drop
  box.
- The merged results persist in a side file next to the meet, like
  `<meet_uid>.console.jsonl`, so they survive a restart and a lost connection. The running
  heat, timers and console times are untouched.

### 3. Failing safely

- **The schema is checked before use.** On connect, the reader checks the tables and
  columns it needs against the known schema(s) from the gate. A mismatch stops the reader
  with a plain message on `/mm` ("Meet Manager X.Y: database layout not recognised, use
  the drop box or `/mm`"). It never guesses at a new layout.
- **A lost connection** (PC asleep, cable out, MM's server stopped) leaves the last
  results in place, retries with a backoff, and shows "Meet Manager database unreachable
  since …" on `/mm`. Nothing on the board changes.
- The drop box and `/mm` keep working alongside. A Lenex file that arrives replaces the
  start lists as today; database results for heats it also carries must agree with it,
  and the newer of the two wins.

### 4. Showing it

- `/mm` shows "Connected to Meet Manager database `<name>`, last change at …" and the same
  "heats official" summary as an upload.
- `docs/admin.md`, in English and French: installing PostgreSQL from Splash's installer,
  the `pg_hba.conf` line (narrowed to the venue subnet, not `0.0.0.0/0`), the firewall
  rule, the read-only role script, and the Settings card.
- No change to `docs/api.md` or `docs/app.md`: the wire fields of `S-22` stay as they are.

## Tests

Against a local Postgres loaded from the captured dump (`TEST_DATABASE_URL`, as for the
cloud; skipped without one):

- the fixture's official heats reach `/schedule.json` with `result_time` and `official`;
  the unofficial heat does not; the DSQ and the relay come through;
- another meet's database is refused and the loaded meet is unchanged;
- a column renamed in the fixture stops the reader with the "not recognised" message;
- a dropped connection keeps the last results, and a reconnect picks up new ones;
- results survive a restart through the side file;
- the reader doesn't start while the setting is off, nor during a test session;
- the role script, run on the fixture, gives a login that can `SELECT` and cannot
  `UPDATE`.

## Open points

- The capture above, and a second MM version.
- Whether the database server needs a particular MM licence or edition.
- The `.mdb` variant: if capture item 5 shows the same schema, the Pi could read the
  `.mdb` from a Windows share with mdbtools, with no PostgreSQL. Reading an Access file
  while MM writes it is less safe than reading a server, so it would come after the
  PostgreSQL path, if at all.
- Load on the MM PC on a busy session, with MM's own clients and our 5 s poll.
