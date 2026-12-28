<p><a href="#admin-guide">English</a> · <a href="#admin-guide-fr">Français</a></p>

# Admin Guide

The admin UI is at `http://splouch.local/settings`. The default login is in
[Credentials](installation.md#credentials) — change it before meet day from the user menu at
the bottom of the sidebar → **Change password**.

---

## Pages

| URL | Description |
| --- | --- |
| `/` | Redirects to `/live` |
| `/live` | The scoreboard (lane count from Meet Setup settings) — the reference display, and what the Qt board mirrors |
| `/operator` | Operator control view: lap counts, overlay, columns (login with the **Operator** page required) |
| `/manual` | Manual heat control — set the current event and heat by hand ([guide](consoles/manual.md)) (login with the **Manual** page required) |
| `/mobile` | Mobile shell — three-tab view (Scoreboard, Results, Schedule) |
| `/results` | Results after each heat |
| `/schedule` | Meet schedule with start times and heat entry lists |
| `/console` | Live serial console viewer (login with the **Console** page required) |
| `/mm` | Meet Manager re-upload (login with the **Meet Manager** page required) |
| `/settings` | Admin settings (login with the **Settings** page required) |
| `/login` | Sign in to the pages that need it |
| `/help` | Every page above, with who may open it — `/aide` in French, `/ayuda` in Spanish |

Append `?test` to `/live` to overlay mode buttons (Intro, Running, Results, Next Heat) on the board — useful for testing without a live console. Next Heat works only in a browser signed in with the **Manual** page.

---

## Meet-day workflow

1. In Splash Meet Manager: **Transfer → Export Entries**, check every checkbox, then click **Export** → save as a `.lxf` file.
2. In **Settings → Meet Setup**, click **Add Meet File** and upload the `.lxf` — swimmer and
   club names go live on the scoreboard immediately. *(Alternatively, upload a Hy-Tek
   `.hy3` export, or the `.zip` holding it — names, heats and relay swimmers — or a Hy-Tek `.csv` heat
   sheet.)*
3. Turn on Pi #2: the TV boots straight into the scoreboard. Any other screen can open
   `http://splouch.local/` in a browser.
4. Start the timing console — times appear automatically as heats run.
5. As heats are validated in Meet Manager, export the meet again as `.lxf` (results
   included) and upload it on **`/mm`** (Settings → Open → Meet Manager). Official times
   and disqualifications replace the console's times on every Schedule; the heat that is
   swimming is not disturbed. Only the same meet is accepted.
6. *Or*, skip the browser with the **Meet Manager drop box**:
   - In **Settings → Meet Setup → Meet Manager drop box**, choose a password and click
     **Turn on**.
   - On the PC running Meet Manager, open `\\splouch.local\dropbox` in File Explorer
     and sign in as `meetmanager` with that password. Tick *Remember my credentials*.
   - Export the `.lxf` into that folder. The Pi reads it within about ten seconds,
     with the same checks as an upload on `/mm`, and then deletes it. `/mm` shows each
     file as it arrives.
   - With no meet chosen in **Settings → Meet Setup**, the first file saved there is
     added and loaded as the meet, as **Add Meet File** would; the next ones update it.
   - Meet Manager's **Live Results** can write there too: choose *No automatic upload*
     and the shared folder as its local folder, and tick *Splash Lenex file*. The PDFs
     it writes alongside are deleted.
   - If the name does not resolve, use the Pi's address from **Settings → Network**:
     `\\<address>\dropbox`. Turn the share off in the same place after the meet.
7. *Or*, with Meet Manager on a **PostgreSQL server** (*File → Open Meet from Server*),
   let the Pi read the whole meet from its database as the desk works, with no
   export. See
   [Meet Manager's database](#meet-managers-database).

### Meet Manager's database

Meet Manager can keep a meet in a PostgreSQL database instead of its `.mdb` file, one
database per meet. The Pi then reads the whole meet from it as the desk works, within
about five seconds, with no export:

- the sessions, events, rounds and age groups: an event, a swim-off or a session added
  in Meet Manager reaches every screen on its own;
- each heat's lanes: who swims, their club and seed, a relay's swimmers. A reseed, a
  scratch or a final seeded after its prelims too;
- each heat's time and status, and the official results.

Load the meet file in **Settings → Meet Setup** first, the day before for instance: it
says which meet the database must hold, and stands in for the database whenever the Pi
cannot read it. After that, there is nothing more to export.

**On the PC that runs PostgreSQL, once:**

1. In PostgreSQL's `pg_hba.conf`, let the venue network in, and no more. For a network
   whose addresses start with `192.168.1.`:
   `host all all 192.168.1.0/24 scram-sha-256`. Restart the PostgreSQL service.
2. Open port 5432 to the venue network, from an administrator command prompt:
   `netsh advfirewall firewall add rule name="PostgreSQL for Splouch" dir=in action=allow protocol=TCP localport=5432 remoteip=localsubnet`
3. In pgAdmin, open the Query Tool on the `postgres` database and create the Pi's own
   login. Choose its password; the Pi never signs in as `postgres`.

   ```sql
   -- Once per server: the login the Pi reads with.
   CREATE ROLE splouch LOGIN PASSWORD 'choose-a-password';
   ```

**For each meet**, once Meet Manager has opened its database: in pgAdmin, open the Query
Tool on the meet's database and let `splouch` read the twelve tables Splouch uses, and
nothing else. Put the database's name in place of `<meet database>`.

```sql
-- For each meet database, connected to it as postgres.
GRANT CONNECT ON DATABASE <meet database> TO splouch;
GRANT USAGE ON SCHEMA public TO splouch;
GRANT SELECT ON bsglobal, bsmessage, swimsession, swimevent, swimstyle, agegroup,
    heat, swimresult, relay, relayposition, athlete, club TO splouch;
```

The login can read more than the Pi takes: `bsglobal` is where Meet Manager keeps its
settings, the SwimRankings app's meet password among them (the Pi reads the meet's name
and the layout's version), and `athlete` and `club` hold birth dates, licence numbers and
contact details (the Pi reads names and club codes). Keep its password as you would Meet
Manager's.

A meet database granted for an earlier Splouch, which read nine tables, needs the three
more: `GRANT SELECT ON swimevent, swimstyle, agegroup TO splouch;`. Until then *Test
connection* says the layout is not recognised, naming one of them.

**On the Pi:** **Settings → Meet Setup → Meet Manager database**. Enter the PC's name or
address, port `5432`, the meet's database, `splouch` and its password, and click **Test
connection**: it names the meet it found and says whether it is the loaded one. Tick
**Read the meet from this database** and click **Save**. `/mm` then says how the
reader is doing:

- *connected*: each change Meet Manager makes is read within about five seconds, and
  `/mm` lists what it changed as it does for an upload. The meet on every screen is the
  database's.
- *unreachable*: the PC is asleep, the cable out or PostgreSQL stopped. What was read
  last stays on every screen, and the Pi keeps trying, less often each time.
- *holds another meet*: the database is not the loaded meet's (another name or other
  session dates). Nothing of it is used.
- *layout not recognised*: a Meet Manager version that keeps its tables another way. The
  Pi stops reading it; upload the file on `/mm` or use the drop box instead.

Uploads on `/mm` and the drop box keep working alongside. While the database is read, it
is the meet, and a file that arrives changes nothing on the screens; while it cannot be
read, a file exported since is newer and shows, until the database answers again. The
meet read last is kept in `~/SplouchData/mm_database/`, as a Lenex file, so a restart
does not lose it. Untick the box after the meet.

> Prefer the command line? See [Manual and CLI reference](#manual-and-cli-reference) for
> placing meet files directly in `~/SplouchData/meet/`.

### No timing console?

Set **Settings → Timing → Timing Equipment** to **Manual — no timing console** and drive
the meet from `/manual` on a phone: hold Previous/Next to step through the heats, or
tap a heat to preview its swimmers and commit it with **▸**. The boards then show the
event, the heat, the event name, the heat time and every swimmer — everything but the
times, which need a console. Full guide: [manual.md](consoles/manual.md).

---

## Settings tabs

| Tab | Description |
| --- | --- |
| **Meet Setup** | Upload Lenex `.lxf` / Hy-Tek `.hy3` or `.csv` meet files; pool length, touchpads, lane count, first lane (1, or 0 for a pool numbered from lane 0); **Show event names as in the meet file**, for the loaded meet only: names are shown as written instead of read as swimming events and translated (artistic swimming, diving), the round still added; **Hide the times of a disqualified swim**, for a federation that publishes none: once Meet Manager marks a swim DSQ, the phones, the Schedule pages and the cloud show DSQ alone |
| **Timing** | Console model, then which of its outputs is wired, its decoder options (shown only for that console), serial port, connection status, serial monitor (raw hex packets), finish debounce. Choosing **Manual — no timing console** drops the port, badge and monitor and links to `/manual` |
| **Clock** | Sync with NTP; set date and time manually when offline; install/remove Adafruit PiRTC (DS3231) hardware clock |
| **Appearance** (Displays) | Show/hide column headers and columns (Name, Club, Delta, Position); podium highlighting; the lane order and results order a new TV starts with (results order also sets this Pi's web pages); which Lenex rounds (Final, Prelims, …) follow the event name on the scoreboard |
| **Appearance** (Phones) | What every phone shows, on the venue's wifi or through the cloud: which Lenex rounds follow the event name; the order the apps list the lanes in until a spectator turns them around (last lane on top for a stand that sees them that way) |
| **Theme** | Built-in colour schemes; override individual colours and fonts; save as a custom theme |
| **TVs** (Displays) | Every TV Pi that has connected, connected or not: name each one, choose what it shows — **Live**, **Results** (offered only with a timing console) **Next heat** or **Schedule** — the heats to come, as many whole ones as fit (both offered only with a meet file); a TV keeps its view when the console or the meet file goes away, says which is missing and turns its clock red — its lane order and results order (each copied from Appearance when the TV first connects; press and hold to change any of them), and **Lap places**: each lane's order at every wall while its time stands there, or only the console's own — **Identify** it (its clock cell turns bright green for 10 s — press and hold, tap Cancel to stop early), forget one that is gone |
| **Network** | WiFi management; Ethernet DHCP or static IP (address, router, DNS); **Discovery** check (is `_splouch._tcp` advertised, do `splouch.local` and the aliases point here) with the usual network causes to raise with the admin; view connected scoreboard clients |
| **Update & Backup** | Pull latest version from GitHub, sync dependencies, restart; download or restore a backup of `~/SplouchData` |
| **Test** | Play back pre-recorded sessions; adjust playback speed; record live serial sessions. Safe to run with a meet loaded — see [Test sessions](#test-sessions) |
| **Terminal** | In-browser terminal — Shell, raspi-config, dmesg, serial ports; a **Commands** list (Reinstall, service status, checkout state) to copy or run in it |
| **Logs** | The app's output: this run (from memory), since boot or the previous boot (from the journal — where a crash or power cut shows); follow live; save this run |
| **Hardware** | SoC temperature with its last hour (min/max), under-voltage and throttling now and since boot, CPU frequency, memory, disk. Sampled in memory only, never written to the SD card |
| **Cloud** | Cloud relay URL and key; per-meet picker appearance (title, image, home icon, location) |
| **Power** | Restart the app service, reboot, or shut down the Pi — press-and-hold to confirm |
| **Users** | Add people with their own login, each allowed only some pages: **Settings** (this panel, and every page), **Console** (`/console`), **Manual** (`/manual`), **Operator** (`/operator`), **Meet Manager** (`/mm`). The commands `/manual` and `/operator` send are checked against the same pages, so changing someone's password or pages, or deleting them, signs them out and stops their buttons at once. `/operator` needed no login before this release: whoever runs it needs an account with the **Operator** page |
| **Account** | Change your own password, and the owner's username (via the sidebar account menu) |

> In the sidebar, **Appearance / Theme / TVs** live under the **Displays** group, **Appearance /
> Cloud** under **Phones**, and **Test / Terminal** under **Debug**; **Account** opens from the user menu at the bottom.

The first login (`score` until changed) is the **owner**: it always has every page and
cannot be deleted. Someone signing in lands on the first page they may open. `/console`
and `/manual` gate the page only — the scoreboard channel behind them (`/ws/scoreboard`)
stays open on the LAN, as the displays need it.

---

## Data folders on Pi #1

| Path | Contents |
| --- | --- |
| `~/SplouchData/meet/` | Lenex `.lxf` and Hy-Tek `.hy3` / `.csv` meet files (uploaded via Meet Setup, or [placed here manually](#manual-and-cli-reference)) |
| `~/SplouchData/images/` | Sponsor or club logo images for the splash screen |
| `~/SplouchData/icons/` | Home-screen icon for the phone pages (Cloud tab) |
| `~/SplouchData/picker/` | Meet image shown on the cloud's meet picker (Cloud tab) |
| `~/SplouchData/logs/` | Logs saved from the Logs tab |
| `~/SplouchData/mm_database/` | The meet last read from [Meet Manager's database](#meet-managers-database), one Lenex file (`.lef`) per meet |
| `~/SplouchData/recorded/` | Custom recorded sessions for playback in the Test tab |
| `~/SplouchData/test_meet/` | Start lists for a running test session — cleared when it ends, never mixed with `meet/` |
| `~/SplouchData/themes/` | Custom theme `.toml` files |
| `~/SplouchData/console_decoders/` | Local-only decoder plugins (`.py` files) — loaded at startup, not tracked by git |
| `~/SplouchData/settings.json` | All admin UI settings |

---

## Updating the displays

Three ways, and which one you reach for depends on what is in front of you.

| From | How | Use when |
| --- | --- | --- |
| The server's admin page | Settings → Update & Backup → **Update displays** | The usual way. Moves every *registered* display to the ref this server is on. Update the server first. |
| The display itself | **F1** on the TV's keyboard → *Update to the server's version* | No browser to hand, or the display is too old for the button above to see it. |
| An SSH session | `bash install.sh kiosk` on the TV Pi | The display will not start, or is so old it does not have the menu. |

All three land on the **same commit the server is running** — never a branch, so
the two ends cannot drift apart and disagree about the WebSocket contract. The
server must be on a clean commit that has been pushed; being off a release tag is
fine, being dirty is not.

> **"Update displays" says no displays are registered, but I can see one.** A
> display announces itself with a `register` frame, and only the Qt scoreboard
> sends one — a browser tab does not, and a Chromium kiosk showing `/live` *is* a
> browser tab. An announced display shows a hostname, a `kiosk` badge and a version
> in the list; a row with only an IP is a browser, or a kiosk installed before
> v2026.09.0 when the Qt display replaced Chromium.
>
> That older kiosk cannot be rescued remotely: it is too old to announce itself and
> too old to act on the update it would be sent. Do the first hop at the display —
> F1 if it has the menu, otherwise `bash install.sh kiosk` — and the remote button
> works from then on. See also [Upgrading a kiosk from the Chromium
> display](installation.md#upgrading-a-kiosk-from-the-chromium-display).

> **A display that updated and now will not start.** Versions before this fix ran a
> bare `uv sync` when they updated themselves. `uv sync` makes the environment match
> the lockfile for the extras it was *given* and removes everything else, and the
> kiosk's Qt lives in the optional `scoreboard` extra — so the update uninstalled
> PySide6 and the app came back to a stack trace. On the Pi:
>
> ```bash
> cd ~/Splouch && uv sync --extra scoreboard
> install/scripts/start-scoreboard.sh
> ```
>
> Re-running `install.sh kiosk` does the same thing, and from this version the
> display syncs the extra itself and refuses to restart into a checkout whose Qt
> will not import.

---

## Test sessions

The Test tab replays a recorded console session, so the board behaves exactly as it
does during a real race. Two things used to make that awkward, and neither does now.

**Your meet stays loaded.** A recording's event and heat numbers refer to the start
lists in the companion `.lxf` shipped beside it, so that is what a replay runs
against. Your own meet is held in place while it does: the files in
`~/SplouchData/meet/` are never touched, the meet is still the active one, and it is
reloaded the moment the session ends — whether you press **Stop** or the recording
simply runs out. Deleting the meet first and re-uploading it afterwards is no longer
part of the job.

**Each recording plays as its own console.** The built-ins are CTS captures, plus one
from a Daktronics Omnisport 2000 — the list names the console beside each. One made on
another console than yours is decoded as that console for the duration (a note says
so), and yours comes back when the session ends. A recording you uploaded plays as
your own console.

**A test stays local.** The replay reaches the TV display and phones on the pool's own
network, and nothing else: the cloud link is closed for the duration, so spectators
watching remotely see the meet as offline rather than a recording dressed up as the race
in front of them. There is no switch for it, meet loaded or not. To try the apps against
a live cloud, its administrator runs the cloud's own
[test meets](cloud.md#test-meets).

When the session ends, every board is wiped of the replay, the meet comes back, the
cloud link is restored if it was up before, and playback speed returns to 1×.

Starting a session clears the console's idea of which event and heat is on, and
ending one puts back whatever it was *before* the session. Without that, swapping the
meet published the previous session's event and heat number against start lists that
do not contain it — a plausible number over eight blank lanes, until the recording
announced its own. It read as "only the first recording I play shows the names",
because the first one after a restart is the only one that finds nothing stale.

The way out restores rather than clears on purpose. A CTS re-announces its event and
heat several times a second, so forgetting costs it nothing; a Quantum announces once,
when the heat is readied, so a board told to forget would show no event and no names
until somebody readied the next one. Running a test session mid-meet therefore costs
you nothing on either console.

### Recording a session

A recording is a console's serial output saved to a file the Test tab can replay.
There are two formats, and which one to make depends on whether Splouch already
decodes your console.

| Format | What it holds | Replays | Make it when |
| --- | --- | --- | --- |
| `.serial` | one packet per line, each stamped with the time it arrived | at the console's own pace, once | Splouch already decodes your console |
| `.raw` | the bytes exactly as they arrived, sixteen to a line, no timing | at ~720 bytes/s, looped | Splouch does not decode your console yet |

A `.serial` is the better replay, but its packets are split by the configured
console's decoder. On a console that decoder does not know, the split is a guess, and
the file keeps the guess. A `.raw` keeps the wire untouched, which is what someone
writing a decoder for your console needs.

**With Splouch's recorder.** Connect the console and select it in Settings → Timing,
open the Test tab, type a name under **Record Live Session**, pick `.serial` or
`.raw`, and press **Start**. Run a heat or two, then press **Stop**. The file lands
in `~/SplouchData/recorded/` and appears in the Recorded Sessions list straight away.
If your console is not in the list yet, pick one whose serial settings (shown as
"RS-232 · 9600 baud · 8-E-1" and so on) match yours, and record a `.raw`.

**A console on the network** (OmniSport Ethernet, Dolphin) records the same way: select
it in Settings → Timing, check the Connection badge and the Serial Monitor, then
record. For a console that broadcasts over UDP, a `.raw` also marks the end of each
datagram with a blank line. For a first capture, also record the wire on the Pi
(`sudo tcpdump -i eth0 -w capture.pcap udp port 21000`) as a backup.

**With PuTTY, or any other capture tool.** Useful when the console is wired to a
laptop rather than the Pi. In PuTTY, open the serial port at the console's settings,
then under Session → Logging choose **All session output** and a file name. Two
details matter:

- Do **not** choose "Printable output". Console protocols are mostly bytes that are
  not printable, and that mode drops them.
- PuTTY writes a header line at the top of the file
  (`=~=~=~=~=~=~=~=~=~=~=~= PuTTY log …`). Delete it, or its characters are replayed
  as if the console had sent them.

What PuTTY saves is binary (a `.cap`), and the Test tab takes hex. Convert it first:

```bash
python3 server/console_recordings/cap-to-raw.py session.cap   # -> session.raw
```

Then upload the `.raw` with **Upload** in the Recorded Sessions list. The result is
the same file Splouch's own recorder writes in `.raw` mode.

To share a recording in a [console report](https://github.com/olivierouellet/Splouch/issues/new?template=console_report.yml)
or a pull request, copy it out of `~/SplouchData/recorded/` and attach it.

---

### Capturing at the pool

What to do at a venue to bring back a recording that confirms or fixes a decoder. Each
console guide in `docs/consoles/` has a checklist per output with the console-side
settings and what the data should look like; the steps below are the same for all.

1. **Before you go.** Load the meet file the venue will use (Settings → Meet Setup):
   with names, a replay is a full check of the board, not just of times. Pack the
   adapters and taps for the console — see the
   [capture kit](consoles/capture-kit.md).
2. **Wire and select.** Follow the console guide's checklist for the output you are
   using: console menu, cable or network, then **Settings → Timing → Timing Equipment**
   and **Console output**, plus any options it lists.
3. **Check the link.** The **Connection** badge in Settings → Timing should read
   *Connected: /dev/ttyUSB0* (serial), *Connected: host:port* (TCP) or
   *Listening: UDP port N on eth0* (UDP). Press **Enable** on the **Serial Monitor**: packets
   should scroll, shaped as the checklist describes. If nothing arrives, or only
   noise, try the checklist's options (baud rate, serial format, parity) before
   recording.
4. **Record.** Settings → Test → **Record Live Session**: a name like
   `omnisport-ethernet-2026-10-20`, the format the checklist gives, **Start**. Then run
   at least one full heat: the console moves to a new event/heat, the start, a split
   in as many lanes as possible, every lane finishing, and the reset or next heat.
   Two heats are better; a false start or a restart is a bonus. **Stop**.
5. **Note the settings.** Photograph the console's setup menus (ports, protocols,
   offsets) and write down Splouch's console, output and options. A recording is only
   as useful as what is known about how it was made.
6. **Send** the recording (`~/SplouchData/recorded/`), the meet file and the notes.

Which format: a **`.raw`** whenever the decoder is not yet confirmed — it keeps the
wire exactly, whatever the decoder makes of it; a **`.serial`** for a tested decoder,
or as a second recording once the Serial Monitor shows the decoder splitting packets
sensibly.

## Localisation

One file in `shared/locales/` is one language, and it is what a spectator reads:
the column labels, the event-name vocabulary, the phone pages' chrome and the TV
display's status lines. The Pi, the cloud, the phone apps and the TV all read it,
the apps through `GET /i18n/{lang}` ([api.md](api.md) §5.9).

| File | Language |
| --- | --- |
| `shared/locales/en.toml` | English — the fallback for every key |
| `shared/locales/fr.toml` | Français |
| `shared/locales/es.toml` | Español |
| `shared/locales/panel/<code>.toml` | the operator panel, meet preview and cloud admin — optional |

Each served file carries the same sections, and the test suite fails when a
language lacks a key English has:

```toml
[meta]
name = "English"

[labels]                       # column headers, short and long forms
event = { short = "EV",   long = "EVENT" }
heat  = { short = "HT",   long = "HEAT"  }

[event_name]                   # the words an event name is composed from
freestyle = "Freestyle"

[mobile]                       # phone pages, apps and picker chrome
scoreboard = "Scoreboard"

[display]                      # TV display status lines
waiting_server = "Waiting for the timing server"
```

**Adding a language** is a pull request with one new file in `shared/locales/`,
complete against `en.toml`. It appears in every Language control on the next
deploy; the phone apps pick it up from `GET /locales` without a release. A
matching `panel/<code>.toml` is welcome but not required — every panel string it
lacks renders in English, key by key.

**What is not translated here.** Words about an app or a device — the server
sheet, connection errors, OS requirements — live in each app repo, natively.
The rule is in [app.md](app.md) `T-05`: if the web page shows the word, the
server owns it; otherwise the app does.

There is no per-Pi locale file. A club that wants different wording changes the
shipped file, so every server and every client agree.

---

## Manual and CLI reference

Everything here can also be done from the admin UI — these are the manual equivalents and
lower-level tools for when you're SSH'd into Pi #1.

### Load meet files manually

Instead of uploading in **Meet Setup**, copy `.lxf` / `.hy3` / `.csv` files to `~/SplouchData/meet/`.
They appear in the Meet Setup file dropdown — select one to load it live.

### Service management

The app runs as a systemd service named **`splouch`**. The **Power** tab does restart /
reboot / shutdown and **Logs** shows, follows and saves the journal, but over SSH:

```sh
sudo systemctl restart splouch    # restart after manual changes (same as the Power tab)
sudo systemctl stop splouch       # stop the service
sudo systemctl start splouch      # start it again
systemctl status splouch          # current state
journalctl -u splouch -f          # follow live logs
```

### CLI troubleshooting

**The service won't start.** Run `journalctl -u splouch -f` to see the error. Common
causes: wrong serial port, missing Python dependencies (run `uv sync` in the repo
directory), or another process already bound to port 5000.

**Serial adapter not detected.** Run `ls /dev/ttyUSB*` on Pi #1 to list adapters. The
service user must be in the `dialout` group — check with `groups`; if missing, `sudo
usermod -aG dialout <user>` and reboot. (The installer normally handles this.)

**`splouch.local` unreachable, or it hangs unless you type `http://` in front.** See
[troubleshooting.md](troubleshooting.md).
The Pi never serves https — there is no public domain to get a certificate for — so
browsers that upgrade the address have to fall back, and the two known causes of them
failing to are covered there.

---

<a id="admin-guide-fr"></a>

## Guide d'administration — Français

<p><a href="#admin-guide">English</a> · <a href="#admin-guide-fr">Français</a></p>

L'interface d'administration se trouve à `http://splouch.local/settings`. L'identifiant par
défaut figure dans [Identifiants](installation.md#identifiants) — changez-le avant la
compétition depuis le menu utilisateur en bas de la barre latérale → **Changer le mot de
passe**.

---

### Les pages

| URL | Description |
| --- | --- |
| `/` | Redirige vers `/live` |
| `/live` | Le tableau (nombre de couloirs selon les réglages de Compétition) — l'affichage de référence, que le tableau Qt reproduit |
| `/operator` | Vue de contrôle de l'opérateur : longueurs, superposition, colonnes (connexion avec la page **Opérateur** requise) |
| `/manual` | Contrôle manuel des séries — choisir l'épreuve et la série en cours à la main ([guide](consoles/manual.md)) (connexion avec la page **Manuel** requise) |
| `/mobile` | Coquille mobile — trois onglets (Tableau, Résultats, Programme) |
| `/results` | Résultats après chaque série |
| `/schedule` | Programme de la compétition avec heures de départ et listes de départ par série |
| `/console` | Visualiseur de la console série en direct (connexion avec la page **Console** requise) |
| `/mm` | Renvoi du fichier Meet Manager (connexion avec la page **Meet Manager** requise) |
| `/settings` | Réglages d'administration (connexion avec la page **Paramètres** requise) |
| `/login` | Connexion aux pages qui la demandent |
| `/aide` | Toutes les pages ci-dessus, avec qui peut les ouvrir — `/help` en anglais, `/ayuda` en espagnol |

Ajoutez `?test` à `/live` pour superposer des boutons de mode (Intro, Running, Results, Next
Heat) sur le tableau — utile pour tester sans console branchée. Next Heat ne fonctionne que dans un
navigateur connecté avec la page **Manuel**.

---

### Déroulement d'une compétition

1. Dans Splash Meet Manager : **Transfert → Exporter les inscriptions**, cochez toutes les cases, puis cliquez sur **Exporter** → enregistrez un fichier `.lxf`.
2. Dans **Réglages → Compétition**, cliquez sur **Ajouter un fichier** et téléversez le
   `.lxf` — les noms des nageurs et des clubs apparaissent aussitôt sur le tableau.
   *(Sinon, téléversez un export Hy-Tek `.hy3`, ou le `.zip` qui le contient — noms, séries et nageurs des
   relais — ou une feuille de séries Hy-Tek `.csv`.)*
3. Allumez le Pi n° 2 : le téléviseur démarre directement sur le tableau. Tout autre écran peut
   ouvrir `http://splouch.local/` dans un navigateur.
4. Démarrez la console de chronométrage — les temps apparaissent automatiquement au fil des
   séries.
5. À mesure que les séries sont validées dans Meet Manager, exportez de nouveau la
   compétition en `.lxf` (résultats compris) et téléversez-la sur **`/mm`**. Les temps
   officiels et les disqualifications remplacent les temps de la console sur chaque
   Programme ; la série en cours n'est pas dérangée. Seule la même compétition est acceptée.
6. *Ou*, passez-vous du navigateur avec le **dépôt Meet Manager** :
   - Dans **Réglages → Compétition → Dépôt Meet Manager**, choisissez un mot de passe et
     cliquez sur **Activer**.
   - Sur le PC de Meet Manager, ouvrez `\\splouch.local\dropbox` dans l'Explorateur de
     fichiers et connectez-vous en tant que `meetmanager` avec ce mot de passe. Cochez
     *Mémoriser mes informations d'identification*.
   - Exportez le `.lxf` dans ce dossier. Le Pi le lit en une dizaine de secondes, avec
     les mêmes vérifications qu'un envoi sur `/mm`, puis le supprime. `/mm` affiche
     chaque fichier reçu.
   - Si aucune compétition n'est choisie dans **Réglages → Compétition**, le premier
     fichier enregistré est ajouté et chargé comme compétition, comme le ferait
     **Ajouter un fichier** ; les suivants la mettent à jour.
   - Les **résultats en direct** de Meet Manager peuvent aussi y écrire : choisissez
     *Pas de téléversement automatique* avec le dossier partagé comme dossier local, et
     cochez *Fichier Lenex Splash*. Les PDF écrits à côté sont supprimés.
   - Si le nom ne répond pas, utilisez l'adresse du Pi indiquée dans **Réglages → Réseau** :
     `\\<adresse>\dropbox`. Désactivez le partage au même endroit après la compétition.
7. *Ou*, si Meet Manager tourne sur un **serveur PostgreSQL** (*Fichier → Ouvrir une
   compétition depuis le serveur*), laissez le Pi lire toute la compétition dans sa
   base de données au fil du travail de la table, sans exportation. Voir
   [La base de données de Meet Manager](#la-base-de-données-de-meet-manager).

#### La base de données de Meet Manager

Meet Manager peut garder une compétition dans une base de données PostgreSQL plutôt que
dans son fichier `.mdb`, une base par compétition. Le Pi y lit alors toute la compétition
au fil du travail de la table, en cinq secondes environ, sans exportation :

- les sessions, les épreuves, les tours et les groupes d'âge : une épreuve, une
  nage-off ou une session ajoutée dans Meet Manager arrive seule sur tous les écrans ;
- les couloirs de chaque série : qui nage, son club et son temps d'inscription, les
  nageurs d'un relais. Un reclassement, un forfait ou une finale classée après ses
  préliminaires aussi ;
- l'heure et le statut de chaque série, et les résultats officiels.

Chargez d'abord le fichier de compétition dans **Réglages → Compétition**, la veille par
exemple : il dit quelle compétition la base doit contenir, et la remplace chaque fois
que le Pi ne peut pas la lire. Ensuite, il n'y a plus rien à exporter.

**Sur le PC où tourne PostgreSQL, une fois :**

1. Dans le `pg_hba.conf` de PostgreSQL, laissez entrer le réseau de la piscine, et rien
   de plus. Pour un réseau dont les adresses commencent par `192.168.1.` :
   `host all all 192.168.1.0/24 scram-sha-256`. Redémarrez le service PostgreSQL.
2. Ouvrez le port 5432 au réseau de la piscine, depuis une invite de commandes en
   administrateur :
   `netsh advfirewall firewall add rule name="PostgreSQL for Splouch" dir=in action=allow protocol=TCP localport=5432 remoteip=localsubnet`
3. Dans pgAdmin, ouvrez l'outil de requête sur la base `postgres` et créez l'identifiant
   du Pi. Choisissez son mot de passe ; le Pi ne se connecte jamais en tant que
   `postgres`.

   ```sql
   -- Une fois par serveur : l'identifiant avec lequel le Pi lit.
   CREATE ROLE splouch LOGIN PASSWORD 'choisissez-un-mot-de-passe';
   ```

**Pour chaque compétition**, une fois que Meet Manager a ouvert sa base : dans pgAdmin,
ouvrez l'outil de requête sur la base de la compétition et laissez `splouch` lire les douze
tables dont Splouch se sert, et rien d'autre. Mettez le nom de la base à la place de
`<meet database>`.

```sql
-- Pour chaque base de compétition, connecté à celle-ci en tant que postgres.
GRANT CONNECT ON DATABASE <meet database> TO splouch;
GRANT USAGE ON SCHEMA public TO splouch;
GRANT SELECT ON bsglobal, bsmessage, swimsession, swimevent, swimstyle, agegroup,
    heat, swimresult, relay, relayposition, athlete, club TO splouch;
```

L'identifiant peut lire plus que ce que le Pi prend : `bsglobal` est l'endroit où Meet
Manager garde ses réglages, dont le mot de passe de la compétition pour l'application
SwimRankings (le Pi y lit le nom de la compétition et la version de la structure), et
`athlete` et `club` contiennent des dates de naissance, des numéros de licence et des
coordonnées (le Pi y lit les noms et les codes de club). Gardez son mot de passe comme
celui de Meet Manager.

Une base de compétition ouverte pour une version précédente de Splouch, qui lisait neuf
tables, a besoin des trois autres : `GRANT SELECT ON swimevent, swimstyle, agegroup TO
splouch;`. D'ici là, **Tester la connexion** dit que la structure n'est pas reconnue, en
nommant l'une d'elles.

**Sur le Pi :** **Réglages → Compétition → Base de données Meet Manager**. Entrez le nom
ou l'adresse du PC, le port `5432`, la base de la compétition, `splouch` et son mot de
passe, puis cliquez sur **Tester la connexion** : le Pi nomme la compétition trouvée et
dit si c'est celle qui est chargée. Cochez **Lire la compétition dans cette base de
données** et cliquez sur **Enregistrer**. `/mm` dit alors où en est la lecture :

- *connectée* : chaque changement fait dans Meet Manager est lu en cinq secondes environ,
  et `/mm` liste ce qui a changé, comme pour un téléversement. La compétition sur tous
  les écrans est celle de la base.
- *injoignable* : le PC est en veille, le câble débranché ou PostgreSQL arrêté. Ce qui a
  été lu en dernier reste sur tous les écrans, et le Pi réessaie, de moins en moins
  souvent.
- *contient une autre compétition* : la base n'est pas celle de la compétition chargée
  (autre nom ou autres dates de session). Rien n'en est utilisé.
- *structure non reconnue* : une version de Meet Manager qui range ses tables autrement.
  Le Pi arrête de la lire ; téléversez le fichier sur `/mm` ou passez par le dépôt.

Les téléversements sur `/mm` et le dépôt continuent de fonctionner à côté. Tant que la
base est lue, c'est elle la compétition, et un fichier qui arrive ne change rien sur les
écrans ; tant qu'elle ne peut pas l'être, un fichier exporté depuis est plus récent et
s'affiche, jusqu'à ce que la base réponde de nouveau. La compétition lue en dernier est
gardée dans `~/SplouchData/mm_database/`, en fichier Lenex, si bien qu'un redémarrage ne
la perd pas. Décochez la case après la compétition.

> Vous préférez la ligne de commande ? Voir [Référence manuelle et CLI](#référence-manuelle-et-cli)
> pour déposer les fichiers de compétition directement dans `~/SplouchData/meet/`.

#### Pas de console de chronométrage ?

Réglez **Réglages → Chronométrage → Équipement de chronométrage** sur **Manuel — sans console de chronométrage** et
pilotez la compétition depuis `/manual` sur un téléphone : maintenez Précédente/Suivante
pour parcourir les séries, ou touchez une série pour prévisualiser ses nageurs et validez-la
avec **▸**. Les tableaux affichent alors l'épreuve, la série, le nom de l'épreuve, l'heure de
la série et chaque nageur — tout sauf les temps, qui exigent une console. Guide complet :
[manual.md](consoles/manual.md).

---

### Onglets des réglages

| Onglet | Description |
| --- | --- |
| **Compétition** | Téléverser les fichiers Lenex `.lxf` / Hy-Tek `.hy3` ou `.csv` ; longueur du bassin, plaques de touche, nombre de couloirs ; **Afficher les noms d’épreuve tels quels**, pour la compétition chargée seulement : les noms sont affichés tels qu’écrits au lieu d’être lus comme des épreuves de natation et traduits (natation artistique, plongeon), le tour toujours ajouté |
| **Chronométrage** | Type de console et port série, état de la connexion, moniteur série (paquets hexadécimaux bruts), anti-rebond d'arrivée. Choisir **Manuel — sans console de chronométrage** retire le port, le badge et le moniteur, et renvoie vers `/manual` |
| **Horloge** | Synchronisation NTP ; réglage manuel de la date et de l'heure hors ligne ; installer/retirer l'horloge matérielle Adafruit PiRTC (DS3231) |
| **Affichage** | Afficher/masquer les en-têtes et les colonnes (Nom, Club, Écart, Position) ; mise en valeur du podium ; quelles phases Lenex (Finale, Préliminaires, …) suivent le nom de l’épreuve, une fois pour le tableau et une fois pour les téléphones ; l’ordre dans lequel les applis listent les couloirs tant qu’un spectateur ne les inverse pas (dernier couloir en haut pour des gradins qui les voient ainsi) |
| **Thème** | Jeux de couleurs intégrés ; personnaliser couleurs et polices ; enregistrer comme thème personnalisé |
| **Réseau** | Gestion du WiFi ; Ethernet en DHCP ou IP statique (adresse, routeur, DNS) ; vérification de la **Découverte** (`_splouch._tcp` annoncé, `splouch.local` et les alias pointent ici) avec les causes réseau habituelles à soumettre à l'administrateur ; clients d'affichage connectés |
| **Mise à jour et sauvegarde** | Récupérer la dernière version depuis GitHub, synchroniser les dépendances, redémarrer ; télécharger ou restaurer une sauvegarde de `~/SplouchData` |
| **Test** | Rejouer des sessions enregistrées ; régler la vitesse de lecture ; enregistrer des sessions série en direct. Sans risque avec une compétition chargée — voir [Sessions de test](#sessions-de-test) |
| **Terminal** | Terminal dans le navigateur — Shell, raspi-config, dmesg, ports série ; une liste de **Commandes** (Réinstaller, état du service, état du code) à copier ou exécuter dedans |
| **Journaux** | La sortie de l'application : cette exécution (en mémoire), depuis le démarrage ou le démarrage précédent (dans le journal — là où se voit un plantage ou une coupure) ; suivi en direct ; enregistrer cette exécution |
| **Matériel** | Température du SoC et sa dernière heure (min/max), sous-tension et bridage maintenant et depuis le démarrage, fréquence CPU, mémoire, disque. Échantillonné en mémoire seulement, jamais écrit sur la carte SD |
| **Nuage** | URL et clé du relais cloud ; apparence de la compétition dans le sélecteur (titre, image, icône, lieu) |
| **Alimentation** | Redémarrer le service, redémarrer ou éteindre le Pi — maintenir appuyé pour confirmer |
| **Utilisateurs** | Ajouter des personnes avec leur propre connexion, chacune limitée à certaines pages : **Paramètres** (ce panneau, et toutes les pages), **Console** (`/console`), **Manuel** (`/manual`), **Opérateur** (`/operator`), **Meet Manager** (`/mm`). Les commandes qu'envoient `/manual` et `/operator` sont vérifiées selon ces mêmes pages : changer le mot de passe ou les pages de quelqu'un, ou le supprimer, le déconnecte et arrête aussitôt ses boutons. `/operator` ne demandait aucune connexion avant cette version : la personne qui l'utilise a besoin d'un compte avec la page **Opérateur** |
| **Compte** | Changer votre propre mot de passe, et l'identifiant du propriétaire (depuis le menu utilisateur de la barre latérale) |

> Dans la barre latérale, **Affichage / Thème** sont regroupés sous **Tableau**, et **Test /
> Terminal** sous **Débogage** ; **Compte** s'ouvre depuis le menu utilisateur en bas.

La première connexion (`score` tant qu'elle n'est pas changée) est le **propriétaire** : elle
a toujours toutes les pages et ne peut pas être supprimée. Une personne qui se connecte arrive
sur la première page qu'elle peut ouvrir. `/console` et `/manual` ne protègent que la page — le
canal du tableau derrière (`/ws/scoreboard`) reste ouvert sur le réseau local, les affichages
en ont besoin.

---

### Dossiers de données sur le Pi n° 1

| Chemin | Contenu |
| --- | --- |
| `~/SplouchData/meet/` | Fichiers de compétition Lenex `.lxf` et Hy-Tek `.hy3` / `.csv` (téléversés via Compétition, ou [déposés ici à la main](#référence-manuelle-et-cli)) |
| `~/SplouchData/images/` | Logos de commanditaires ou de clubs pour l'écran d'accueil |
| `~/SplouchData/icons/` | Icône d'écran d'accueil des pages mobiles (onglet Nuage) |
| `~/SplouchData/picker/` | Image de la compétition dans le sélecteur du cloud (onglet Nuage) |
| `~/SplouchData/logs/` | Journaux enregistrés depuis l'onglet Journaux |
| `~/SplouchData/mm_database/` | La compétition lue en dernier dans [la base de données de Meet Manager](#la-base-de-données-de-meet-manager), un fichier Lenex (`.lef`) par compétition |
| `~/SplouchData/recorded/` | Sessions enregistrées pour la lecture dans l'onglet Test |
| `~/SplouchData/test_meet/` | Listes de départ d'une session de test en cours — vidé à la fin, jamais mêlé à `meet/` |
| `~/SplouchData/themes/` | Thèmes personnalisés `.toml` |
| `~/SplouchData/console_decoders/` | Décodeurs locaux (fichiers `.py`) — chargés au démarrage, non suivis par git |
| `~/SplouchData/settings.json` | Tous les réglages de l'interface d'administration |

---

### Mettre à jour les afficheurs

Trois façons ; le choix dépend de ce que vous avez sous la main.

| Depuis | Comment | Quand |
| --- | --- | --- |
| La page d'administration du serveur | Réglages → Mise à jour et sauvegarde → **Mettre à jour les afficheurs** | La façon habituelle. Fait passer chaque afficheur *enregistré* à la référence du serveur. Mettez d'abord le serveur à jour. |
| L'afficheur lui-même | **F1** sur le clavier du téléviseur → *mettre à jour vers la version du serveur* | Pas de navigateur sous la main, ou afficheur trop ancien pour que le bouton ci-dessus le voie. |
| Une session SSH | `bash install.sh kiosk` sur le Pi du téléviseur | L'afficheur ne démarre plus, ou il est si ancien qu'il n'a pas le menu. |

Les trois aboutissent au **même commit que celui du serveur** — jamais une branche, de sorte
que les deux bouts ne peuvent pas diverger sur le contrat WebSocket. Le serveur doit être sur
un commit propre et poussé ; être hors d'une étiquette de version est permis, avoir des
modifications locales ne l'est pas.

> **« Mettre à jour les afficheurs » dit qu'aucun afficheur n'est enregistré, mais j'en vois
> un.** Un afficheur s'annonce par une trame `register`, et seul le tableau Qt en envoie une —
> un onglet de navigateur non, et un kiosque Chromium affichant `/live` *est* un onglet de
> navigateur. Un afficheur annoncé montre un nom d'hôte, un badge `kiosk` et une version dans
> la liste ; une ligne avec seulement une IP est un navigateur, ou un kiosque installé avant
> la v2026.09.0, lorsque l'afficheur Qt a remplacé Chromium.
>
> Ce kiosque plus ancien ne peut pas être récupéré à distance : il est trop ancien pour
> s'annoncer et pour appliquer la mise à jour qu'on lui enverrait. Faites le premier saut sur
> l'afficheur — F1 s'il a le menu, sinon `bash install.sh kiosk` — et le bouton à distance
> fonctionne ensuite. Voir aussi [Passer de l'afficheur Chromium au kiosque
> Qt](installation.md#passer-de-lafficheur-chromium-au-kiosque-qt).

> **Un afficheur mis à jour ne démarre plus.** Les versions antérieures à ce correctif
> lançaient un simple `uv sync` en se mettant à jour. `uv sync` aligne l'environnement sur le
> fichier de verrouillage pour les extras *demandés* et retire tout le reste ; or le Qt du
> kiosque vit dans l'extra optionnel `scoreboard` — la mise à jour désinstallait donc PySide6
> et l'application revenait avec une trace d'erreur. Sur le Pi :
>
> ```bash
> cd ~/Splouch && uv sync --extra scoreboard
> install/scripts/start-scoreboard.sh
> ```
>
> Relancer `install.sh kiosk` fait la même chose, et à partir de cette version l'afficheur
> synchronise l'extra lui-même et refuse de redémarrer sur un dépôt dont le Qt ne s'importe
> pas.

---

### Sessions de test

L'onglet Test rejoue une session de console enregistrée, si bien que le tableau se comporte
exactement comme pendant une vraie course. Deux choses rendaient cela pénible ; ce n'est plus
le cas.

**Votre compétition reste chargée.** Les numéros d'épreuve et de série d'un enregistrement
renvoient aux listes de départ du `.lxf` livré à côté ; c'est donc sur lui que la lecture
s'appuie. Votre propre compétition est mise de côté pendant ce temps : les fichiers de
`~/SplouchData/meet/` ne sont jamais touchés, la compétition reste l'active, et elle est
rechargée dès la fin de la session — que vous appuyiez sur **Arrêter** ou que
l'enregistrement arrive simplement à son terme. Supprimer la compétition puis la téléverser à
nouveau ne fait plus partie du travail.

**Chaque enregistrement rejoue comme sa propre console.** Les enregistrements intégrés sont
des captures CTS, plus une d'une Daktronics Omnisport 2000 — la liste indique la console à
côté de chacun. Un enregistrement produit par une autre console que la vôtre est décodé comme
cette console le temps de la session (une note le signale), et la vôtre revient à la fin. Un
enregistrement que vous avez téléversé rejoue comme votre propre console.

**Un test reste local.** La lecture atteint le téléviseur et les téléphones du réseau de la
piscine, et rien d'autre : le lien cloud est fermé pour la durée de la session, de sorte que
les spectateurs à distance voient la compétition hors ligne plutôt qu'un enregistrement
déguisé en course réelle. Aucun réglage ne le change, compétition chargée ou non. Pour
essayer les applis sur un cloud en direct, son administrateur lance les
[compétitions test](cloud.md#compétitions-test) du cloud.

À la fin de la session, chaque tableau est vidé de la lecture, la compétition revient, le lien
cloud est rétabli s'il était actif avant, et la vitesse de lecture revient à 1×.

Démarrer une session efface l'épreuve et la série que la console croit en cours, et la
terminer remet celles d'*avant* la session. Sans cela, changer de compétition publiait
l'épreuve et la série de la session précédente face à des listes de départ qui ne les
contiennent pas — un numéro plausible au-dessus de huit couloirs vides, jusqu'à ce que
l'enregistrement annonce les siens. On aurait dit que « seul le premier enregistrement lu
affiche les noms », car le premier après un redémarrage est le seul à ne rien trouver de
périmé.

La sortie restaure plutôt qu'elle n'efface, volontairement. Une CTS réannonce son épreuve et
sa série plusieurs fois par seconde, donc oublier ne lui coûte rien ; une Quantum ne
l'annonce qu'une fois, quand la série est préparée, de sorte qu'un tableau à qui l'on dirait
d'oublier n'afficherait ni épreuve ni noms jusqu'à la préparation de la série suivante.
Lancer une session de test en pleine compétition ne coûte donc rien, sur l'une comme sur
l'autre console.

#### Enregistrer une session

Un enregistrement est la sortie série d'une console sauvegardée dans un fichier que l'onglet
Test peut rejouer. Il existe deux formats ; lequel produire dépend de si Splouch décode déjà
votre console.

| Format | Contenu | Lecture | À produire quand |
| --- | --- | --- | --- |
| `.serial` | un paquet par ligne, chacun horodaté à son arrivée | au rythme de la console, une fois | Splouch décode déjà votre console |
| `.raw` | les octets tels qu'ils sont arrivés, seize par ligne, sans horodatage | à ~720 octets/s, en boucle | Splouch ne décode pas encore votre console |

Un `.serial` donne la meilleure lecture, mais ses paquets sont découpés par le décodeur de la
console configurée. Sur une console que ce décodeur ne connaît pas, le découpage est une
supposition, et le fichier la conserve. Un `.raw` garde le flux intact, ce dont a besoin
quiconque écrit un décodeur pour votre console.

**Avec l'enregistreur de Splouch.** Branchez la console et sélectionnez-la dans Réglages →
Chronométrage, ouvrez l'onglet Test, saisissez un nom sous **Enregistrer une session en
direct**, choisissez `.serial` ou `.raw`, puis appuyez sur **Démarrer**. Lancez une série ou
deux, puis appuyez sur **Arrêter**. Le fichier arrive dans `~/SplouchData/recorded/` et
apparaît aussitôt dans la liste **Sessions enregistrées**. Si votre console n'est pas encore
dans la liste, choisissez-en une dont les paramètres série (affichés sous la forme
« RS-232 · 9600 baud · 8-E-1 », etc.) correspondent aux vôtres, et enregistrez un `.raw`.

**Avec PuTTY, ou tout autre outil de capture.** Utile quand la console est branchée à un
portable plutôt qu'au Pi. Dans PuTTY, ouvrez le port série avec les paramètres de la console,
puis sous Session → Logging choisissez **All session output** et un nom de fichier. Deux
détails comptent :

- Ne choisissez **pas** « Printable output ». Les protocoles de console sont surtout faits
  d'octets non imprimables, et ce mode les supprime.
- PuTTY écrit une ligne d'en-tête en haut du fichier
  (`=~=~=~=~=~=~=~=~=~=~=~= PuTTY log …`). Supprimez-la, sinon ses caractères sont rejoués
  comme si la console les avait envoyés.

PuTTY enregistre du binaire (un `.cap`), et l'onglet Test attend de l'hexadécimal.
Convertissez d'abord :

```bash
python3 server/console_recordings/cap-to-raw.py session.cap   # -> session.raw
```

Puis téléversez le `.raw` avec **Téléverser** dans la liste **Sessions enregistrées**. Le
résultat est le même fichier que l'enregistreur de Splouch écrit en mode `.raw`.

Pour joindre un enregistrement à un [rapport de console](https://github.com/olivierouellet/Splouch/issues/new?template=console_report.yml)
ou à une pull request, copiez-le depuis `~/SplouchData/recorded/` et joignez-le.

---

### Traduction

Un fichier dans `shared/locales/` correspond à une langue, et c'est ce que lit un spectateur :
les intitulés de colonnes, le vocabulaire des noms d'épreuves, l'habillage des pages mobiles
et les lignes d'état de l'afficheur TV. Le Pi, le cloud, les applications mobiles et le
téléviseur le lisent tous, les applications via `GET /i18n/{lang}` ([api.md](api.md) §5.9).

| Fichier | Langue |
| --- | --- |
| `shared/locales/en.toml` | English — la langue de repli pour chaque clé |
| `shared/locales/fr.toml` | Français |
| `shared/locales/es.toml` | Español |
| `shared/locales/panel/<code>.toml` | le panneau de l'opérateur, l'aperçu de compétition et l'administration cloud — facultatif |

Chaque fichier servi porte les mêmes sections (exemple dans la [partie anglaise](#localisation)),
et la suite de tests échoue quand une langue n'a pas une clé que l'anglais possède.

**Ajouter une langue**, c'est une pull request avec un nouveau fichier dans `shared/locales/`,
complet par rapport à `en.toml`. Elle apparaît dans chaque sélecteur de langue au déploiement
suivant ; les applications mobiles la récupèrent via `GET /locales` sans nouvelle version. Un
`panel/<code>.toml` assorti est bienvenu mais pas requis — chaque chaîne du panneau qui
manque s'affiche en anglais, clé par clé.

**Ce qui n'est pas traduit ici.** Les mots qui parlent d'une application ou d'un appareil — la
fiche du serveur, les erreurs de connexion, la version minimale de l'OS — vivent dans chaque
dépôt d'application, en natif. La règle est dans [app.md](app.md) `T-05` : si la page web
affiche le mot, le serveur en est responsable ; sinon, c'est l'application.

Il n'y a pas de fichier de langue propre à un Pi. Un club qui veut une autre formulation
modifie le fichier livré, pour que tous les serveurs et tous les clients s'accordent.

---

### Référence manuelle et CLI

Tout ce qui suit peut aussi se faire depuis l'interface d'administration — ce sont les
équivalents manuels et les outils de bas niveau pour quand vous êtes connecté en SSH au Pi
n° 1.

#### Charger des fichiers de compétition à la main

Au lieu de les téléverser dans **Compétition**, copiez les fichiers `.lxf` / `.hy3` / `.csv` dans
`~/SplouchData/meet/`. Ils apparaissent dans la liste déroulante de Compétition —
sélectionnez-en un pour le charger en direct.

#### Gestion du service

L'application tourne comme service systemd nommé **`splouch`**. L'onglet **Alimentation**
redémarre / relance / éteint, et **Journaux** affiche, suit et enregistre le journal, mais en SSH :

```sh
sudo systemctl restart splouch    # redémarrer après des modifications (comme l'onglet Alimentation)
sudo systemctl stop splouch       # arrêter le service
sudo systemctl start splouch      # le relancer
systemctl status splouch          # état actuel
journalctl -u splouch -f          # suivre les journaux en direct
```

#### Dépannage en ligne de commande

**Le service ne démarre pas.** Lancez `journalctl -u splouch -f` pour voir l'erreur. Causes
fréquentes : mauvais port série, dépendances Python manquantes (lancez `uv sync` dans le
dossier du dépôt), ou un autre processus déjà lié au port 5000.

**Adaptateur série non détecté.** Lancez `ls /dev/ttyUSB*` sur le Pi n° 1 pour lister les
adaptateurs. L'utilisateur du service doit faire partie du groupe `dialout` — vérifiez avec
`groups` ; s'il manque, `sudo usermod -aG dialout <utilisateur>` puis redémarrez.
(L'installateur s'en charge normalement.)

**`splouch.local` injoignable, ou bloqué tant qu'on ne tape pas `http://` devant.** Voir
[troubleshooting.md](troubleshooting.md).
Le Pi ne sert jamais en https — il n'y a pas de domaine public pour lequel obtenir un
certificat — les navigateurs qui forcent l'adresse en https doivent donc revenir en http, et
les deux causes connues de leur échec sont décrites là.
