# Splouch API contract

**Contract version: `v2`** · Server implementation: this repo (`server/app.py` local; `cloud/cloud_server.py` and `cloud/cloud_control.py` cloud).

This is the source-of-truth contract that every non-browser client follows — the
Qt/PySide TV display (`Splouch-tv`), the iOS app (`Splouch-ios`), and the
Android app (`Splouch-android`). There is intentionally **no shared client
library**: the platforms are too different. They agree only on this document.

The phone clients also follow [`app.md`](app.md), which
covers the *behaviour* side — what a spectator sees and can do — where this
document covers the wire format.

When you change an event's shape or add a field, bump the version and note it in
the changelog at the bottom. Additive fields are backward-compatible; renames and
removals are breaking.

---

## 1. Transport & envelope

All realtime traffic is **plain WebSocket** (no Socket.IO). Each former namespace
is its own path. Every message — both directions — is a single JSON text frame:

```json
{ "event": "<name>", "data": <any> }
```

- `data` is usually an object; a few events carry `{}` or a bare string.
- Frames on one connection are ordered. Unknown events must be ignored.
- Reconnect is the client's responsibility (WebSockets don't auto-reconnect).
  Reconnect with capped backoff; on every (re)connect, a cloud attendee must
  re-send `join_meet` (see §3). The reference browser client is
  [`static/js/ws.js`](../shared/static/js/ws.js).

There are **two servers** with distinct roles:

| Server | Who connects | Base URL | Rooms? |
| --- | --- | --- | --- |
| **Local** (Pi on pool LAN) | Qt TV display, admin browser | `ws://<pi>:5000` | No — one meet per server |
| **Cloud** (public relay) | phones/spectators; the Pi as a *relay producer* | `wss://<host>` | Yes — many meets, joined by `meet_id` |

---

## 2. Local server (Qt TV display → the Pi)

The Qt display connects directly to the Pi. There is exactly one meet, so there is
no join step — the server starts pushing on connect.

**Handshake rules.** A client sending an `Origin` header must send one whose host
matches the `Host` it connected to; anything else is closed with 1008. Browsers set
`Origin` and cannot override it, so this is what keeps another website from opening
a socket onto the pool LAN through a visitor's browser — the same-origin policy does
not apply to WebSockets. Native clients (the Qt display, iOS/Android) send no
`Origin` and are unaffected. `/ws/settings` and `/ws/terminal` additionally require
the session cookie of a user with the Settings page.

### `/ws/scoreboard`

On connect the server sends, in order: `test_mode`, `display_overlay`,
`columns_state`, `meet_live`, then **two** `update_scoreboard` frames — the current
heat's header and lane names, broadcast to everyone, followed by the board snapshot
sent to this socket alone.

The snapshot is every field published since the last board wipe, merged, minus
`running_time`. Frames are partial (§5.1), so without it a client connecting between
two touches would show a start list until the console next moved a lane. The clock is
left out deliberately: the replay carries no indication of how old it is, and a
frozen clock is worse than none — the client waits for the next re-base, at most a
tick away. The cloud's `join_meet` replay (§3) works the same way and drops it for the
same reason.

#### Server → client

| event | data | meaning |
| --- | --- | --- |
| `update_scoreboard` | *partial* scoreboard dict (§5.1) | live lane/time/place changes; **only changed fields** are sent |
| `race_finished` | `{}` | results are confirmed: after the finish-debounce window, or — on a console that validates (`results_pending`, §5.1) — when it marks them official, when the operator moves to the next heat, or after `VALIDATION_TIMEOUT` (60s) with no word from it |
| `test_mode` | `{ "active": bool }` | a recorded session is playing |
| `display_overlay` | `{ "active": bool }` | fullscreen overlay on/off |
| `columns_state` | `{ "hidden": bool }` | optional columns collapsed/expanded |
| `meet_live` | `{ "live": bool }` | is the timing console feeding this display (§2.1) |
| `reset` | `{}` | what is on the board is stale — clear it (§2.2) |
| `reload` | `{}` | settings/theme changed — client should re-fetch config and redraw |
| `update` | `{ "target": "<ref>" }` | move to *ref* and restart (native clients only) |
| `display_view` | `{ "view": "live"\|"results"\|"next"\|"schedule", "ready": bool, "lane_direction": "up"\|"down", "results_sort": "lane"\|"place", "event_name": "long"\|"short", "alternate": "off"\|"on", "pixel_font": "silkscreen"\|"tiny5"\|"pixelify", "short_names": "off"\|"first"\|"last", "lane_times": "running"\|"splits", "split_places": "off"\|"on", "canvas": { "x", "y", "width", "height" }\|null }` | to one TV only: what to show and how; sent after `register` and on every change (native clients only) |
| `identify` | `{ "active": bool, "seconds"?: int }` | to one TV only: turn the wall clock green for *seconds*, or stop early (native clients only) |

#### 2.1 `meet_live`

The local twin of the cloud's flag of the same name (§3): there it means *a relay is
connected*, here *the console is feeding us*. Same event, same shape, so a client
gates live-only UI on it identically against either server.

It is keyed off **packet arrival**, not the serial port's state — a cable left open
against a powered-off console reports the port as open indefinitely. After
`MEET_LIVE_STALE` seconds of silence the link reads as dead; the window matches the
Qt display's own `_STALE` (`scoreboard/client.py`) so the TV and the phones give up
at the same moment instead of contradicting each other. Test-session playback counts
as live.

A decoder may override that measure by answering `is_live` for itself; `None`, which
every wired console returns, means "ask the packet clock". The manual console
(§2.3) has no packets at all, so it reads dead until the operator commits a first
heat and live from then on — otherwise `/results` would go to its waiting state eight
seconds into every manually run meet and stay there, taking `next_heats` with it.

Only **transitions** are broadcast. A client learns the current value from the
connect burst above, so a late joiner is never left guessing.

Sent on `/ws/results` too, on connect and on every transition.

#### 2.2 `reset`

*Everything on this board belongs to something that is over — clear it.* Sent when a
test session ends, once the operator's own meet has been reloaded, so the boards
repaint from the real meet rather than from the recording's start lists.

Distinct from `test_mode {active: false}` on purpose. That one means only *the badge
comes down*; an operator who stops a replay to keep studying the last heat still has
it. `reset` is the explicit wipe, and a client handles it the way it handles a fresh
connection — `live.html` and the mobile board call `reset_state(); mode_to_intro()`,
the Qt display calls `BoardWindow.reset()`.

The cloud never sends it: a local-only test never reaches the cloud, and a test that
is allowed to reach it is a real session as far as the cloud is concerned.

#### Client → server

| event | data | effect |
| --- | --- | --- |
| `register` | `{ "role", "hostname", "device_id", "version", "commit", "dirty" }` | identify a native client; sent on every (re)connect |
| `update_log` | `{ "text", "error": bool, "done": bool\|null }` | progress while handling `update`; `done` null = still running |
| `set_overlay` | `{ "active": bool }` | toggle overlay (rebroadcast as `display_overlay`) |
| `set_columns` | `{ "hidden": bool }` | toggle columns (rebroadcast as `columns_state`) |
| `adjust_splits` | `{ "lane": 1‑12, "delta": int }` | nudge a lane's lap count; server replies `update_scoreboard {"lane_splits<n>": v}` on this channel **and** over the relay. Clamped at 0. A console that counts nothing answers with the unchanged value |
| `next_heat` | `{}` | advance to the next event/heat in the meet's running order (§2.3) |
| `prev_heat` | `{}` | step back one event/heat (§2.3) |
| `goto_heat` | `{ "event": int, "heat": int }` | make that event/heat current; ignored unless the loaded meet contains it (§2.3) |
| `clear_heat` | `{}` | take the meet off the boards — back to the blank header a cold boot shows (§2.3) |

**Who may send them.** The channel is open to every client on the LAN, since that is
how the boards and phones read it. The commands that drive it are not: each is checked,
when it arrives, against the session the handshake carried, so a sign-out or a password
change stops them at once.

| commands | need a signed-in user with |
| --- | --- |
| `next_heat`, `prev_heat`, `goto_heat`, `clear_heat` | the **Manual** page (`/manual`) |
| `adjust_splits`, `set_columns`, `set_overlay` | the **Operator** page (`/operator`) |
| `register`, `update_log`, `ping`, and `set_overlay {"active": false}` | nothing |

**Settings** implies both. `set_overlay {"active": false}` is open because the Qt
display takes the overlay down itself when a race starts, and has no session. A refused
command has no effect and is answered on this socket with `not_allowed {"command": "<event>"}`;
`/operator` and `/manual` then send their user to sign in. Native clients send none of
the gated commands.

**`register`** is optional but expected of native clients. Browser tabs never send
it, so `role` is what tells the two apart in Settings → Network. `version` is
`git describe --tags --always --dirty` from the client's own checkout, and `dirty`
is true when that checkout has uncommitted changes. The server compares `version`
against its own and flags a mismatch: the display and the server must run the same
ref, or they can disagree about this contract. Fields are truncated server-side —
treat the frame as untrusted LAN input.

`device_id` is a UUID the display makes up on first launch and keeps
(`scoreboard/identity.py`). The server keys a TV's settings by it — Settings →
Displays → TVs — because hostnames repeat across Pis flashed from one image. One
that is not a UUID is ignored, and the client is then listed under Network but not
under TVs. At most 20 TVs that nobody has named and that are not connected are kept
(`UNNAMED_MAX`); a new one drops the oldest of them. Two connections with one ID are a cloned SD card, and flagged as such.

**`display_view`** is the view Settings → Displays → TVs has this TV on, sent in
reply to `register` and by `POST /display_view`. **Live** is this channel's board;
the server follows it with the full board (`update_scoreboard`, as in the connect
burst), since a TV drops the board while on another view. **Results** is
`/ws/results`, which the TV opens beside this socket: until a snapshot arrives it
shows only the waiting line (`app.md` `R-01`), and a disconnect or `meet_live` false
takes it back there (`R-02`). **Next** is the first of `next_heats` (§5.3), also on
`/ws/results`: the start list of the heat after the one on the console, with the
race clock's cell saying so, or the waiting line once no heat is left. **Schedule**
is `GET /schedule.json` (§5.8) from that same next heat on, as many whole heats as
fit on screen; the TV fetches it again on every `next_heats`.

Results is offered only when the console times (`console.timed`, §6), Next and
Schedule only with a meet file loaded. A TV already on one keeps it when that goes away — moved to
Live, every TV would need setting again after the next upload or console switch.
`ready` is then false, and the TV says why (no timing console, no meet file) with
its clock cell red, until it comes back. The server re-sends `display_view` to every
TV not on Live when the console changes and once a meet load or unload has settled.
`ready` is always true on Live. A TV that is not connected gets its view on connect.

`lane_direction` (`down` = last lane on top, both views) and `results_sort` are the
TV's own. A new TV copies them from the pool's (Displays → Appearance:
`board_lane_direction`, `results_sort`) when it first registers; later changes to
the pool's move no TV. By place, first place is the top row whichever way the
lanes run. `event_name` is the TV's too, and has no pool setting: every TV starts
`short`, which shows `event_name_short` in the header, and `long` shows `event_name`,
for a large TV with room for it.

`alternate` is the TV's too, and starts `off`. `on` puts the board on three columns
(lane, name, time) and its time cell shows the club before the start, the race clock
while the lane swims, then the time, the diff and the place in turn, every lane
together; the lap count, which shares the diff's cell, is not shown. A TV whose
canvas is too narrow for a time to stay readable in the six-column board takes the
three columns by itself, alternating or not.

`pixel_font` is the TV's too, and starts `silkscreen`: the face it draws once its
rows are under 32 pixels tall, as on an LED wall's canvas — Silkscreen (wide
capitals), Tiny5 (narrow, lower-case) or Pixelify Sans (lower-case, for rows of 13
pixels and up).

`short_names` is the TV's too, and starts `off`: a swimmer's name too long for its
row is shrunk, as it always was. `first` cuts the first name to initials
(`J. Tremblay`; a double one without dots, `M-È Côté`, `A M Roy`) and `last` the
last name (`Julie T.`), from `lane_first<i>` (§5.1); a name with no first name on
its own — a relay, a Hytek CSV meet — is shrunk.

`lane_times` is the TV's too, and starts `running`: the race clock runs in every
swimming lane, as on the browser board. `splits` leaves the header's clock the only
one running: a lane shows its split (`lane_time<i>`) while the console holds it,
then — where laps are counted and there is no diff column to show them — its split
and its lap count in turn until the next touch, or nothing. On three columns (an LED
wall, or `alternate`) no lane runs a clock on `running` either: a lane shows its
split while the console holds it, its lap count in between, or nothing.

`split_places` is the TV's too, and starts `off`: a lane standing at a wall shows
only the place the console gives it there, if any (`lane_at_split<i>`). `on` also
shows the Pi's order at that wall, `lane_split_place<i>` (§5.1), in the place's
cell, for as long as the lane stands there.

`canvas` is the part of the TV's screen the board draws in, in pixels of its own
output: `null` for the whole screen, which every TV starts on. It is for an LED wall,
whose HDMI sending card shows one rectangle of the picture. Each side is 16 to 7680
pixels and the rectangle lies within 7680 × 7680; a TV draws its whole screen when
the rectangle is off its picture. Set in Settings → Displays → TVs → *Screen area*
(`POST /display_canvas`, a width or height of 0 for the whole screen).

**`identify`** is sent by `POST /display_identify` to the sockets of one
`device_id`. The display runs its own timer for `seconds`, so it goes back to normal
even if the link drops first; `{ "active": false }` ends it early. Allowed mid-race:
it changes only the colour of the clock.

**`update`** is sent by `POST /displays_update` and always carries the server's own
ref — a display follows the server, it does not choose. The server refuses to send
it while any lane is running, and a display refuses to act on it for the same
reason: finishing an update means restarting. A display must report failure rather
than restarting into a broken checkout, and must refuse outright if its own
checkout has local changes.

#### 2.3 Driving the meet with no console

`next_heat`, `prev_heat` and `goto_heat` set which event and heat is current without
a timing console — the Pi's `/manual` page, and the reason the **Manual — no timing
console** decoder exists. `next_heat` predates the other two and is unchanged.

All three walk the loaded meet's running order, Lenex or Hytek. The ends of the meet
are hard stops: stepping past either changes nothing rather than wrapping. `goto_heat`
is checked against the loaded meet and **silently ignored** if the heat is not in it —
this channel takes unauthenticated LAN input, and a heat number that belongs to no
meet would publish an event over blank lanes.

There is **no dedicated acknowledgement**. A commit is confirmed by the ordinary
`update_scoreboard` burst it causes — `current_event`, `current_heat`, `event_name`,
`heat_time`, `expected_splits`, every `lane_name<i>` / `lane_club<i>` /
`lane_name_alt<i>`, and blanked `lane_time<i>` / `lane_place<i>` / `lane_splits<i>` —
plus `next_heats` (§5.3) on `/ws/results` and the relay. A client should therefore
render the current heat from those frames rather than from its own optimistic guess,
so what it shows always matches the boards.

`clear_heat` puts the decoder back at its `(0, 0)` sentinel — the value a cold boot
has — so the header, the lane names, the times and the places all blank, and
`next_heats` rewinds to the top of the meet. Under a decoder that answers `is_live`
off that sentinel (the manual console), it also takes `meet_live` false, which is
correct: an empty board has nothing running on it.

No `results_snapshot` and no `race_finished` ever follow: a manual console carries no
times, so nothing is ever finished.

### `/ws/results`

On connect the server sends `meet_live` (§2.1), then the last `results_snapshot`
(if any) and `next_heats`.
**Server → client:** `results_snapshot` (§5.2), `next_heats` (§5.3), `meet_live`,
`reload`. Client sends nothing.

### `/ws/schedule`

**Server → client:** `schedule_update` `{}` — a meet file was loaded, so any start
list a client is holding belongs to the previous meet. Carries no payload: it means
*re-fetch*, not *here is the new data*. Client sends nothing.

Same name and shape as the cloud channel (§3), so the phone Schedule page behaves
identically against either server.

### `/ws/settings` (admin UI only)

**Server → client:** `serial_log {state, msg}`, `test_status {}`, `test_mode {active}`,
`debug_line {hex, text}`. Client sends nothing. Not needed by the TV display.

### `/ws/terminal` (admin UI only)

Bidirectional PTY. Server → client: `output <string>`, `exit {}`.
Client → server: `input <string>`, `resize {rows, cols}`.

---

## 3. Cloud server (phones → public relay)

Spectator apps connect to the cloud, then **join a meet**. `meet_id` comes from the
picker/meet list (§4). `vid` is a random per-device id the client generates once and
stores locally (used only for anonymous attendance counts; send it or omit it).
Omitting it is how a spectator who turned counting off (`app.md` `C-10`) joins: a
join without `vid` is served the same and never counted.

Join handshake, then listen — identical pattern on all three attendee paths:

```json
→ { "event": "join_meet", "data": { "meet_id": "<id>", "vid": "<device-uuid>" } }
```

### `/ws/scoreboard`

**Server → client:** `meet_live {live}` (sent first, then whenever the console
connects/disconnects), `update_scoreboard` (§5.1; the cloud throttles
`running_time` and never caches it), `reload`.

### `/ws/results`

**Server → client:** `meet_live {live}`, `results_snapshot` (§5.2), `next_heats` (§5.3), `reload`.

### `/ws/schedule`

**Server → client:** `schedule_update` (no data) — signal to re-fetch
`GET /meet/{meet_id}/schedule` (§5.8).

> **Re-join on reconnect.** After any drop the client must re-send `join_meet`;
> the server replays `meet_live` + the latest cached snapshot so the UI catches up.

> **`moved {url, base}` on any of the three** (cloud): the meet is held by another
> worker — the admin moved it, or this socket reached the wrong one. `base` is the
> meet's new `base` (§5.6): reconnect all three sockets there and re-fetch config
> (`app.md` `C-12`). `url` is its page there, which the web pages follow. Additive.

> **An unknown `meet_id` is ignored, not refused.** `join_meet` for a meet this
> server does not hold — expired, swept, or never here — gets **no reply**: no
> `meet_live`, no error, and the socket stays open and silent. A meet that expires
> mid-session announces nothing on its sockets either. The signal that a meet is
> gone is `GET /meet/{meet_id}/config` answering **404**, which is why a client
> re-fetches it on every reconnect, foreground and refresh (`app.md` `A-09`).

### `/ws/relay` (the Pi relay — not a spectator)

Documented for completeness; implemented by [`relay.py`](../server/relay.py). The Pi is a
*producer*: it asks the cloud where to publish (`POST /api/assign`, §5.12), connects to
the `relay_url` it is given, registers once with the ticket, then forwards the same
events it broadcasts locally.

**Client (relay) → server:** `register` (metadata §5.4), then `update_scoreboard`,
`results_snapshot`, `next_heats`, `schedule_snapshot` (§5.5), `reload`.
**Server → relay:** `registered {meet_id}`, `rejected {reason, reassign?}`.
`reassign: true` means the ticket is not for this worker or this meet: ask
`/api/assign` again before reconnecting. Any other rejection is the key.

`test_loop {}` is sent only by the cloud's own test meets ([`cloud.md`](cloud.md#test-meets))
at the top of each pass: the worker drops that meet's console times and which heat
notifications it sent. From any other meet it is ignored.

---

## 4. REST endpoints native clients need

JSON/asset endpoints (everything else the servers expose is HTML for the browser UI).

### Local (Pi)

| method · path | returns |
| --- | --- |
| `GET /config` | **display config JSON** — `num_lanes`, `first_lane`, `theme_colors`, `theme_fonts`, `show_*` flags, `labels`, `meet_title`, `locale`, `display_strings`, `carousel_images`, `carousel_interval`, `server_version`, `console` (§6). Lets the Qt display theme *and translate* itself without a rendered page |
| `GET /server` | **who this server is** (§5.10) — `kind: "pi"`, its name, and the contract versions this build implements |
| `GET /schedule.json` | **start list JSON** — `{ "heats": [ … ] }`, the same shape as the cloud's `GET /meet/{id}/schedule` (§5.8) and what the Pi's `/schedule` page embeds. No id in the path: one meet. Empty `heats` when no meet file is loaded |
| `GET /i18n/{lang}` | **client strings for one language** (§5.9). The same body the cloud serves for that language |
| `GET /locales` | `[{ "code": "fr", "name": "Français" }]` — the languages this server can serve, custom files included |
| `GET /manifest.json` | PWA manifest (app title, icons) |
| `GET /home_icon`, `/home_icon_512` | meet home-screen icon PNG |
| `GET /picker_image` | active picker image PNG |
| `GET /images/{filename}` | splash/carousel images |

### Cloud

| method · path | returns |
| --- | --- |
| `GET /` | picker page (HTML) — meet cards |
| `GET /meets` | **meet list JSON** — `{ "meets": [ … ] }`, the same records the picker cards render (§5.6) |
| `GET /picker/config` | **picker chrome JSON** — branding, localised strings, analytics flag (§5.7) |
| `GET /meet/{meet_id}/config` | **meet config JSON** — `name`, `location`, `meet_date`, `live`, `base`, and the `settings` block (§5.4). Lets a phone render the board without scraping the HTML page. `base` is where the meet is reached now (§5.6): asked of a worker after a move, it names the new one. `push` lists the platforms the meet's node can notify — `"apns"`, `"fcm"` — `[]` when none (§5.13) |
| `GET /meet/{meet_id}/schedule` | **start list JSON** — `{ "heats": [ … ] }` (§5.8); 404 for an unknown meet, empty `heats` when the meet has no schedule yet |
| `PUT /meet/{meet_id}/follow` | **heat notifications** (§5.13) — the swimmers one device follows at the meet, at its `base`. `204`; `409 {base}` when the meet is held elsewhere |
| `GET /server` | **who this server is** (§5.10) — `kind: "cloud"` |
| `GET /servers` | **server directory** (§5.11) — where else a client may connect; this server always first |
| `GET /i18n/{lang}` | **client strings for one language** (§5.9). No meet in the path: the table is a property of this server's locale files, not of a meet |
| `GET /locales` | as local |
| `GET /manifest/{meet_id}` | per-meet PWA manifest |
| `GET /icon/{meet_id}` | meet icon PNG · `GET /picker_image/{meet_id}` picker image PNG |
| `GET /mobile/schedule?meet=<id>` | schedule page (HTML embedding the same `heats` list) |
| `GET /add?server=<origin>` | **QR hand-off page** (HTML) — where a scanned code lands on a phone **without** the app (`app.md` `P-16`). Shows the origin the code named and offers the store, and never redirects. Always 200: a spectator who has just scanned a poster must not meet a 404, so a missing or unusable `server` renders the page without one. One store button, narrowed to the reader's platform by `User-Agent` (`Vary: User-Agent`; an agent that cannot be placed gets every listing — sniffing may narrow, never guess). A link to `/` — the picker, never a meet — is added exactly when that is not a whole answer: no listing applies, or the agent was unrecognised |
| `GET /privacy` | **privacy policy** (HTML) — the URL a store listing links to. Public, in the visitor's language (`?lang=`, cookie, browser). Text from `[privacy]` in the locale files, which is **not** in `GET /i18n/{lang}`; the retention it states is the analytics prune's. Contact shown only when `PRIVACY_CONTACT` is set ([`cloud.md`](cloud.md)) |
| `GET /.well-known/assetlinks.json` | **Android App Links** — `application/json`, no redirect, no auth. Names `app.splouch.android` and the SHA-256 signing certificate fingerprints allowed to open `/add`. **404 while none is configured**, deliberately: an empty list looks deployed and fails later, on a phone. The fingerprints are deployment config ([`cloud.md`](cloud.md)), never source |
| `POST /api/assign` | **where a Pi publishes** (§5.12) — the relay socket and a ticket. For a Pi, not a spectator |
| `GET /.well-known/apple-app-site-association` | **iOS Universal Links** — the twin of the above, `application/json`, **no file extension**, no redirect. `components` claims `/add?server=…` and nothing else of the site |

---

## 5. Payload shapes

### 5.1 `update_scoreboard` (partial)

A flat dict; **only changed keys are sent** each frame — merge into local state.
Lane keys are 1-indexed (`<i>` = 1…12).

| key | type | notes |
| --- | --- | --- |
| `current_event`, `current_heat` | string | e.g. `"3"`, `"1"` — see the type note below |
| `current_round` | string | the round of the current heat, as `round` in §5.8: `""` unless the meet gives its event number several rounds. Sent with every heat change; absent from an older server, read as `""` |
| `event_name` | string | display name, composed in the **meet's** locale |
| `event_name_short` | string | the same name in the Schedule cards' short words (`200 Free G 13-14`), for a TV set to short names (`display_view` → `event_name`). Sent wherever `event_name` is, by the Pi; a phone has no use for it |
| `event_name_parts` | object\|null | the same name, language-neutral, for a client rendering in a language the meet is not run in — see below |
| `heat_time` | string | scheduled time, may be `""` |
| `running_time` | string | the race clock for the heat — one value, not per lane. **Format `m:ss.hh` or `ss.hh`**, see below. The Pi sends it on every timing tick; **the cloud forwards at most one every 2s**, plus any frame that also carries a `lane_running<i>` key, and never keeps it in the join snapshot. Clients re-base on each one and tick locally in between |
| `expected_splits` | int | lengths the event runs to (distance ÷ pool length); the distance is the meet file's, else read from the event's name (a Hy-Tek CSV has none); `0` when unknown |
| `split_step` | int | lengths one counted split is worth — `2` where the pool has touchpads at one end only, `1` where both ends are padded (Settings → Meet → Touchpads). A property of the **venue**, not of the console: a swimmer who does not touch a pad is seen by none of them. Sent with `expected_splits` on every heat change |
| `lane_name<i>` | string | swimmer/relay display name |
| `lane_club<i>` | string | club |
| `lane_name_alt<i>` | string | relay member names, else `""` |
| `lane_first<i>` | string | the swimmer's first name on its own, the start of `lane_name<i>`, for a board that shortens names (`display_view` → `short_names`); `""` for a relay and on a Hy-Tek CSV meet. Sent wherever `lane_name<i>` is, by the Pi |
| `lane_time<i>` | string | finish/split time, e.g. `"0:25.61"` |
| `lane_place<i>` | string | rank, space when none |
| `lane_running<i>` | bool | lane clock active |
| `lane_split_place<i>` | string | The lane's order at the wall it stands at mid-race, as the Pi works it out from the length counts (`lane_splits<i>`) and the times the lanes stopped on: one more than the lanes that stopped there faster and those already past it. Set when the lane reaches a wall and while it stands there, `""` the moment its clock runs again, when the console gives it a place, and at a new heat; never for the last length, whose place is the console's finish. Not a finish: it ends no race and earns no podium. Only as good as the count (a CTS Gen6 infers lengths from touchpad stops). Not given where the console sends its own place at the wall (`lane_at_split<i>`). A TV shows it on `split_places` `on` (§3); the apps ignore it |
| `lane_at_split<i>` | bool | `lane_place<i>` is the order at a wall mid-race, not a finish. A board that reads "heat over" from places (the kiosk and the Qt board) counts this lane as still swimming. Sent by an RTD console set to show places at splits (Settings → Timing, *Places at a split*), and by an OSM6 console (Quantum, ARES 21 GP output) while a split shows on its lane; absent means `false`. The apps ignore it |
| `lane_delta<i>` | string | **HTML** `<span class="delta-better\|delta-worse">±s.hh</span>` vs seed (for the browser) |
| `lane_delta_seconds<i>` | float\|null | **structured** signed delta vs seed in seconds (negative = faster); `null` when no seed/time, or the seed was swum in another course (§5.8 `seed_course`) |
| `lane_delta_better<i>` | bool\|null | `true` when faster than seed; `null` when no delta |
| `results_pending` | bool | every lane is in but the console has not yet marked the results official, so times and places may still change (backup times, a judge's call). A board that tints a podium holds it until this goes back to `false` (or `race_finished`) — the kiosk and the Qt board do; the apps tint none (`app.md` `L-19`) and ignore it. Sent only by a console that validates — an Omnisport 2000; never by any other, so absent means `false`. Over the relay too |
| `lane_splits<i>` | int | lengths this lane has completed; `0` at the top of every heat. Native from a Quantum, an Omnisport 2000 or an ARES 21 (whose RTD line layout is inferred), inferred from touchpad stops on a CTS Gen6, counted from each lap and goal on a Seiko PT-8000, from the touch count on an ALGE TM-SWIM, and never raised at all by a Gen7. Also the reply to `adjust_splits` |

> Native clients should use `lane_delta_seconds<i>` / `lane_delta_better<i>` and
> ignore the HTML `lane_delta<i>`. On a heat change all three reset (`""` / `null`).

**Clock strings** — `running_time`, `lane_time<i>`, `results_snapshot.lanes[].time`
— are `m:ss.hh` or `ss.hh`: optional minutes, one or two second digits, always
two hundredths (`"5.23"`, `"25.61"`, `"1:05.23"`). Every decoder normalises to this
before it leaves the Pi. Exactly one pattern matches it, and every client uses
that pattern and nothing looser:

```text
^(?:(\d+):)?(\d{1,2})\.(\d{2})$
```

A `running_time` that does not match is **ignored** — no re-base, the clock keeps
ticking from its last base. Render a `lane_time<i>` that does not match verbatim;
it is a final and not a clock.

**Event and heat numbers change type across payloads**, and that is not going to
be harmonised: `current_event` / `current_heat` here and `event` / `heat` in
`results_snapshot` (§5.2) are **strings**; `event` / `heat` in `next_heats` (§5.3)
and in every heat of `GET /meet/{id}/schedule` and `GET /schedule.json` (§5.8) are
**integers**. A client that compares them — the Schedule tab highlighting the
current heat (`app.md` `S-05`) — normalises **to a string on decode**, as the web
page does, and compares nothing numerically.

**`event_name_parts`** is an event name decomposed into keys rather than words, so
one broadcast frame serves viewers reading in different languages (`app.md` `T-04`):

```json
"event_name": "200 m dos  —  Filles ≤12",
"event_name_parts": { "raw": "200 Backstroke Girls 12 & Under",
                      "dist": "200", "stroke": "backstroke", "relay": false,
                      "gender": "girls", "age": "≤12", "age_key": "",
                      "round": "" }
```

`stroke`, `gender`, `age_key` and `round` name entries in `GET /i18n/{lang}`'s
`event_name` section (§5.9); `age` is a numeric band that needs no translation, and
only one of `age`/`age_key` is ever set. `round` comes from the Lenex EVENT `round`,
never from the name: `FIN` → `final`, `SEM` → `semifinal`, `QUA` → `quarterfinal`,
`PRE` → `prelims`, `FHT` → `fastest_heat`, `TIM` → `timed_final`, and `SOP` / `SOQ`
/ `SOS` → `swimoff`, `TIMETRIAL` → `time_trial`; no `round`, or an unknown code, is `""`.
A heat of a final split by its HEAT `final` (Lenex 3.0: `A` to `D`) is `final_a` …
`final_d` in place of `final`, so an age group's A and B finals do not read the same
(`app.md` `S-25`); any other letter, Splash's `F` for an age group's only final
included, is the plain `final`. It is the round word's, so it is shown only where
`final` is. The operator picks
which rounds show, separately for boards and phones (Settings → Displays →
Appearance and Settings → Phones → Appearance): the **board** choice decides whether `event_name` ends with the round, the **phone**
choice whether `round` is set here — so one frame serves both, and a phone that
composes from the parts follows the phone choice. Compose as `dist + unit`, stroke,
`relay` — then `separator`, then gender and age; fall back to `raw` when nothing parsed; then, when `round` is set,
`separator` and its word (`200 m dos  —  Filles ≤12  —  Finale`). The same
field rides on `results_snapshot` (§5.2) and each heat of `GET /meet/{id}/schedule`
(§5.8), as `name_parts` in the relay's `schedule_snapshot` (§5.5).

**Names as is.** The operator can turn the parse off for one meet (Settings → Meet
Setup), for names that are not swimming's: artistic swimming's `Duet Free Routine`
would otherwise parse to `stroke: "freestyle"` and lose the rest. Then every part is
empty but `raw` and `round`, `event_name` is `raw` (then `separator` and the round
word, as above), and a client composing from the parts falls back to `raw` the same
way — in the meet's language whatever the reader's, because nothing was parsed to
translate. No new field: a client that composes as above needs no change.

**A heat's own age group.** Splash seeds a final one heat per age group, and
the heat says which (§5.8 `age`). Here, on `results_snapshot` (§5.2) and on each of
`next_heats` (§5.3), the name is the **heat's**: its band replaces the event's in
`age` (and clears `age_key`), so `event_name` reads `100 m libre  —  Filles 13-14`
for heat 2 of an open final. Not for a name that parsed to nothing or is shown as
is, nor for an audience the operator keeps it from (below). No new field: a client
that composes as above needs no change. The Schedule's names stay the event's, with
`age` beside them (`app.md` `S-25`).

**Age group and gender per audience.** Like the rounds, the operator chooses
separately for boards and phones (Settings → Displays → Appearance and Settings →
Phones → Appearance) whether the age group goes in the name — the event's, or a
heat's own as above — and whether the gender does. The board choices decide
`event_name`, the phone choices the parts — `age`, `age_key` and `gender` are `""`
when hidden — wherever a name is sent, the Schedule's included (§5.5, §5.8). Hiding
the age group from phones also sends the Schedule's `age` as `""`. Not for a name
that parsed to nothing or is shown as is.

**A band that leaves nobody out is not sent.** An event whose age groups run from
no lower limit up to 84 is everyone, not `≤84`. `age` is `""` for a band with no
lower limit, or one of 6 or under, that reaches 25 or more, or has no upper limit:
`≤84`, `0-99`, `5+`. A junior band (`≤23`, `17-18`) and a Masters one (`80-84`,
`85+`) are sent as before. The same holds for a heat's own `age` (§5.8).

**Event 0** is the console's test race (every Gen7 sequence has one; any CTS can be
set to it). `current_event` is `"0"`, `current_heat` the console's, `event_name` is
the `event_name` vocabulary's `test_race` in the meet's language, and
`event_name_parts` is `{"kind": "test_race", "raw": <that name>, …}` with every other
field empty. A client that knows `kind` shows the vocabulary's word for it in the
reader's language (or `raw` when its vocabulary lacks the key); one that does not
finds nothing to compose and shows `raw` — what it showed before `kind` existed. No `results_snapshot`
follows it: Results keep the last real heat.

It is **additive and optional**: `event_name` is still sent and is already right for
every viewer who has not chosen a language, so a client may ignore the parts
entirely.

### 5.2 `results_snapshot`

```json
{ "event": "3", "heat": "1", "round": "", "event_name": "…", "sort": "lane"|"place",
  "lanes": [ { "channel": 4, "place": "1", "place_int": 1, "time": "2:20.92",
              "name": "…", "first": "…", "club": "…", "alt": "…",
              "delta": "<span …>", "delta_seconds": -0.46, "delta_better": true } ] }
```

Lanes without a final time are omitted. `channel` is the pool's lane number (0 is a
lane in a pool with `first_lane` 0); in lane order its row is `channel - first_lane + 1`.
`sort` tells the client whether to place each row by lane (blank gaps) or by finishing
place. `delta` is browser HTML;
`delta_seconds`/`delta_better` are the structured equivalents (`null` when no seed).
`first` is the swimmer's first name, as `lane_first<i>` (§5.1).

**Meet Manager's DQ.** Once Meet Manager disqualifies a swim of the heat (§5.8
`result_status` `DSQ`), its lane carries `"status": "DSQ"`, an empty `place`,
`place_int` 99 and no gap (`delta` `""`, `delta_seconds`/`delta_better` `null`); its
`time` is the console's, or `""` when the operator hides a DQ's times (§5.8). Each lane
the disqualified swimmer finished ahead of moves up one place, so `place` and the
podium are Meet Manager's order. Absent `status` is a finish. The Pi sends the snapshot
again when Meet Manager's results for the heat change, so a DQ entered after the
finish reaches the screens showing it. Draw `status` as written, in place of the time,
as the Schedule does (`app.md` `S-22`).

### 5.3 `next_heats`

Sent on `/ws/results` on connect, on every heat change, and whenever the loaded meet
changes (a new file, a re-export, a test's start lists in or out, or none).

```json
{ "heats": [ { "event": 3, "heat": 1, "round": "", "event_name": "…", "time": "10:42",
              "swimmers": [ { "lane": 1, "name": "…", "first": "…", "club": "…", "alt": "…" } ] } ] }
```

`first` is the swimmer's first name, as `lane_first<i>` (§5.1).

### 5.4 relay `register` metadata (Pi → cloud)

```json
{ "key": "<relay key>", "ticket": "<from /api/assign>", "meet_uid": "<stable per LENEX>",
  "organizer_location": { "country": "CA", "province": "QC" },
  "session_dates": ["2026-10-11", "2026-10-12"], "utc_offset_minutes": -240,
  "name": "…", "location": "…", "app_window_title": "…", "meet_date": "YYYY-MM-DD",
  "meet_end": "2026-10-12T22:00:00+00:00", "keep_listed_until": "2026-10-15T22:00:00+00:00",
  "settings": { "num_lanes": 8, "first_lane": 1, "show_name": true, "show_club": true, "show_delta": true,
                "show_position": true, "show_podium": true, "show_*_header": true,
                "show_laps": false, "lap_direction": "up", "lane_direction": "up",
                "theme_colors": { … }, "theme_fonts": { … }, "locale": "fr",
                "labels": { … }, "label_style": "short",
                "console": { "key": "manual", "timed": false },
                "home_icon_b64": "…?", "picker_image_b64": "…?" } }
```

This `settings` block is the meet's display config — the same values a native
attendee needs to render the board (lane count, visible columns, theme, labels).

`label_style` and `console` are additive: a client that ignores either behaves
exactly as before it existed. The six `show_*_header` flags are always `true`: the Pi
no longer has a setting for them (its own TV boards have no column titles), and they
stay in the block so a client that reads them keeps its title row. `ticket` is required: a register without a valid one is
refused with `reassign: true`. `organizer_location` is where the organizer says it is
based (the Pi's Cloud tab), or `null`; the cloud records it beside its administrator's
entry and never acts on it on its own. `session_dates` (every LENEX session day) and
`utc_offset_minutes` (the Pi's offset from UTC) tell the cloud when the meet is in
progress at the pool, which a rolling update waits for; a Pi plugged in days ahead is
connected but not in progress. Additive: without them the cloud uses `meet_date`.
`meet_end` (aware ISO time, or `null`) is when the meet ends: the last session's
`endtime`, else the end of its day. A live meet past `meet_date` stays on the picker
until 24 hours after it (§5.6, `app.md` `P-01`); without it the cloud takes the end of
`meet_date` at the pool. `keep_listed_until` (aware ISO time, or `null`) keeps a live
meet listed past that: the operator held *Keep listing* on the Pi, offered up to 72
hours after `meet_end`. The cloud holds `meet_end` to the end of `meet_date` at the pool
and `keep_listed_until` to 72 hours past it, and drops a keep when the Pi disconnects.

| field | meaning |
| --- | --- |
| `labels` | as now — resolved for the meet's `locale` and the operator's style. The default a client renders before any user preference, and the whole story for a client that wants no more than that |
| `label_style` | `"short"` or `"long"` — *which* of the two the operator picked, so a client offering the choice knows where to start. The Pi's phone style is `cloud_label_style`, separate from the kiosk's `label_style` |
| `lane_direction` | `"up"` or `"down"` — the order a phone lists the lanes in, top to bottom, until its reader turns them around (`app.md` `L-26`). `"down"` puts the last lane on top, for a pool whose stand sees them that way. Absent or unknown reads as `"up"`. The Pi's `GET /config` carries the same value (§6) |
| `console` | which console is driving this meet: `key` is the operator's choice (`"cts_sys6"`, `"manual"`, a plugin's own key), `timed` is whether it produces times at all |

**`console.timed` is the half a client acts on.** False means *no time and no place
will ever arrive for this meet* — the operator is driving it by hand from `/manual`
(§2.3) — so a Results screen there is a promise the meet cannot keep, and a client
takes it down rather than showing "waiting for results…" from the first heat to the
last (`app.md` `A-11`). Everything else still works: the board carries the heat and
the swimmers, and the schedule is the whole meet.

Read `timed`, never `key == "manual"`. The Pi reads it off the decoder, so a local
plugin console that is also driven by hand answers it correctly; a client matching on
the key would call that one timed. `key` is for a diagnostic line or a support
question — *which console did this meet run on* — and no behaviour hangs on it. The
console's human label does not travel: it exists in English only, and no spectator
reads it.

A relay too old to send `console` sends nothing in its place, and the absent field
means what it has always meant — there is a console, and it times. A client defaults
to `timed: true` for exactly that reason.

The full label table does **not** travel here. It is the same for every meet on a
server and would be duplicated per meet, persisted per meet, and re-sent to every
phone in languages it will never render; it comes from `GET /i18n/{lang}` instead,
one language at a time and cached (§5.9). There is no per-meet override of that
table: `labels` is the operator's pick, resolved from the same file.

### 5.5 relay `schedule_snapshot` (Pi → cloud)

```json
{ "events": [ [3, [1,2]] ], "names": { "3": "…" }, "times": { "3": { "1": "10:42" } },
  "dates": { "3": "2026-10-10" },
  "start_list": { "3": { "1": { "1": { "name":"…","club":"…","seed_time":"…",
                                       "seed_course":"","swimmers":[…] } } } },
  "results": { "3": { "1": { "1": { "time": "00:01:01.90", "status": "" } } } },
  "rounds": { "15": "final" }, "ages": { "15": { "2": "13-14" } },
  "sessions": { "3": [1, "Samedi am"], "15": [2, "Samedi pm"] },
  "dq_hide_times": false,
  "order": [ [15, "prelims"], [3, ""], [15, "final"] ],
  "other_rounds": { "15/prelims": { "heats": [1,2], "name": "…", "name_parts": { … },
                                    "times": { … }, "date": "…", "session": [1, "Samedi am"],
                                    "start_list": { … },
                                    "results": { … } } } }
```

`dates` puts a day on `times`, which are times of day: each event's Lenex session date,
for the cloud's heat notifications (§5.13). An event no dated session names is absent.
`results` are Meet Manager's official results (§5.8). No console times: the cloud keeps
its own from the `results_snapshot` frames it relays, and stores them with the meet.
`dq_hide_times` is the Pi's Settings → Meet Setup choice to keep a disqualified
swim's times off the Schedule (§5.8): the cloud applies it to its own. Absent from an
older Pi: read `false`.
`rounds` names the round an event number holds, only for a number the meet file
gives more than one (a prelim and its final): the rest describe that round. The cloud
keeps console times per round with it, so a final's heat 1 does not show its prelim
heat 1's times. `ages` is each live heat's `age` (§5.8), for the heats that have one; `order` is every
round in running order, and `other_rounds` holds the rounds that are not live (each
with its own `ages`), keyed `"<event>/<round>"`, each with the fields above for its
own heats — what the cloud serves for `?rounds=1` (§5.8). All three are absent from an
older Pi: the cloud then serves its live rounds only. `sessions` is each live round's
Lenex session as `[number, name]`, for the rounds in one (each of `other_rounds` has
its own `session`); `seed_course` is as in §5.8. An older Pi sends neither: the cloud
serves `session` 0 and `seed_course` `""`. `finals` is, like `ages`, per live event and
heat, the letter of a heat of an A, B, C or D final (`"A"`; §5.1 `round`), and each of
`other_rounds` has its own; the cloud puts it in the heat's `event_name_parts.round`
(§5.8). An older Pi sends none: the cloud serves the round's `final`.

### 5.6 `GET /meets`

```json
{ "meets": [ { "id": "aBc123", "name": "…", "location": "…",
               "organizer": "…", "meet_date": "YYYY-MM-DD",
               "offline": false, "has_picker_image": true,
               "country": "CA", "province": "QC",
               "base": "https://ca1.splouch.org/w2",
               "url": "https://ca1.splouch.org/w2/mobile?meet=aBc123",
               "test": false } ] }
```

- **`base`** is where a client reaches the meet (`app.md` `C-11`): its sockets
  (`<base>/ws/scoreboard`, …), `<base>/meet/{id}/config`, `<base>/meet/{id}/schedule`,
  `<base>/icon/{id}`. A live meet's worker; a finished meet's node, which keeps its
  content (`<node>/w1`). Absent from an older server → use the server URL. A finished
  meet whose node is not reporting is left out of the list until it is.
- **`url`** is the meet's page there; the web picker links to it.
- **`country`** (ISO 3166-1 alpha-2) and **`province`** are the organizer's, `""` when
  unrecorded (`P-01`, `P-17`). `province` is its ISO 3166-2 code without the country
  prefix (`QC`, `NY`, `CMX`), picked from
  [`subdivisions.json`](../shared/regions/subdivisions.json); a value recorded before
  the pick-list may still be free text, sent as recorded when it names no known one.
- **`test`** marks one of the server's own test meets ([`cloud.md`](cloud.md#test-meets)):
  fake, looping, for trying a client. Its name is a team's, in the meet's language
  (*Dolphins*, *Requins*), so the badge is what says it is a test: every picker draws
  `strings.test_meet` beside the name (`app.md` `P-22`).

All additive. The list is readable from any origin (`Access-Control-Allow-Origin: *`):
a meet page on a worker's host checks it before going back to the picker (`A-12`).

`offline` marks a retained meet with no relay currently connected — still listed
on purpose, so an attendee can read its last scoreboard frame. Not its results: the
join replays `meet_live: false`, and a phone wipes its Results board on that
(`app.md` `P-03`, `R-02`). `has_picker_image` says
whether `GET /picker_image/{id}` will return an image. Both live and retained
meets appear; expired ones are swept before the list is built, and a meet whose
`meet_date` — its last session day — is past at the pool (its UTC offset, else the
server's) is left out — retained, or live for more than 24 hours past its end and not
kept listed by its Pi (§5.4 `meet_end`, `keep_listed_until`). Meets come by `meet_date`, then `location`, then
`name`, compared case-insensitively; an undated meet last. Keep this order rather than
re-sorting (`app.md` `P-01`, `P-17`).

### 5.7 `GET /picker/config`

```json
{ "title": "Splouch", "window_title": "Splouch", "has_logo": false,
  "logo_above": false, "lang": "fr", "analytics_enabled": true,
  "stores": { "ios": "https://apps.apple.com/…", "android": "https://play.google.com/…" },
  "strings": { "page_title": "…", "no_meets": "…", "unnamed_meet": "…",
               "test_meet": "…", "meet_search": "…", "no_meets_match": "…", "date_unknown": "…",
               "results_disclaimer": "…", "privacy_note": "…",
               "results_disclaimer_short": "…", "privacy_note_short": "…",
               "notice_collapse": "…" } }
```

Language resolves from `?lang=` when it names an available locale, else
`Accept-Language`, else the server default; the resolved code comes back as
`lang`. The meet list has no locale of its own — per-meet language starts at
`GET /meet/{id}/config`.

`stores` carries `app.md` `P-10`'s install hand-off: the store URL for each
platform whose app is listed, and **only** for those — an absent key means hide
the affordance, never show a dead button, so `{}` is the normal state until the
first app ships. Served rather than compiled in for the same reason `strings` is:
a store listing that moves must not need a release. The cloud's `GET /add` (§4)
renders its buttons from this same dict, so the native picker and the page a
scanned code lands on cannot disagree about where the app lives. Inside a native
app the slot renders nothing — an app cannot install itself.

`strings` is served rather than shipped in the app because `results_disclaimer`
and `privacy_note` are compliance text and must be correctable without an app
release — and so is `results_disclaimer_short`, the picker's one line (`app.md`
`P-06`). Show `privacy_note`, in settings beside the counting toggle (`P-07`), only
when `analytics_enabled` is true. `notice_collapse` and `privacy_note_short` are
still sent for v3 clients that fold the notices; nothing new reads them. The same keys are in `GET /i18n/{lang}` → `mobile` (§5.9), which is where the rest of the
picker's chrome — the language and label-style controls — comes from.

### 5.8 `GET /meet/{meet_id}/schedule`

```json
{ "heats": [ { "event": 3, "heat": 1, "round": "", "event_name": "…", "time": "10:42",
               "age": "", "seeded": true, "official": false,
               "session": 1, "session_name": "Samedi am",
               "lanes": [ { "lane": 4, "name": "…", "club": "…",
                            "seed_time": "00:01:02.40", "seed_course": "",
                            "swimmers": [ … ],
                            "console_time": "00:01:01.95",
                            "result_time": "", "result_status": "",
                            "result_delta_seconds": null,
                            "result_delta_better": null } ] } ] }
```

A lane's three times (`app.md` `S-22`), every one `HH:MM:SS.hh` or `""`:

| Field | Meaning |
| --- | --- |
| `seed_time` | entry time from the meet file (Hytek: as written there) |
| `console_time` | the timing console's finish, provisional |
| `result_time` | official, validated in Meet Manager and uploaded on the Pi's `/mm` |
| `result_status` | `DSQ`, `DNS`, `DNF`, `WDR`, `SICK`, `OTL` (over the time limit), `RJC` (rejected), or `""` for a finish. Show a value you don't know as written |
| `result_delta_seconds` | official − seed, negative = faster; `null` with no seed, no official time, a status, or a `seed_course` |
| `result_delta_better` | `result_delta_seconds < 0`; `null` when that is |

**A disqualified swim's times can be withheld.** Some federations publish no time for
a DQ. With Settings → Meet Setup → *Hide the times of a disqualified swim*, a lane
whose `result_status` is `DSQ` carries `console_time` and `result_time` as `""`, on
the Pi and on the cloud alike. A client draws it as a status lane with no console time
(`app.md` `S-22`, `S-23`): the status alone. Other statuses are sent as before.

`age` is the heat's own age group when the meet file gives it one — a final seeded one
heat per age group — as a band of numbers like `event_name_parts.age` (§5.1): `"13-14"`,
`"≤7"` (7 and under), `"17+"`, `"8"`; `""` when the heat has none, which is nearly
always, or when the operator hides it from phones (§5.1). A heat with one also carries it
in its `event_name_parts.age`, in place of the event's, so the name composes with it
(`app.md` `S-25`). A heat of an A or B final likewise carries `final_a` or `final_b` in its
`event_name_parts.round` (§5.1). `seeded` is false while the heat's round has no swimmer in any heat yet — a
final before its prelims are swum and the file re-exported — and its `lanes` are empty
for that reason, not because the heat is. An older server sends neither: read `""` and
`true` (`app.md` `S-25`).

`seed_course` is the course the seed was swum in when it is not the meet's — `LCM`,
`SCM` or `SCY`, from the Lenex ENTRY's `entrycourse` (against its session's course, else the meet's) or the `.hy3`'s seed course —
and `""` otherwise, which is nearly always. A long-course seed at a short-course meet
is no gap at all, so no delta is drawn to it, here or on the board (§5.1 `lane_delta<i>`);
draw the seed in `schedule_seed_other` (§6.1, `app.md` `S-27`). Absent from an older server:
read `""`.

`session` and `session_name` are the Lenex session the heat's round is swum in: its
`number`, and its `name` (`"Samedi am"`) or `""` when the file gives none. `session` is
0 outside one — a Hy-Tek meet, a hand-made file — and then there is no heading. Draw
one above the first heat of each session (`app.md` `S-26`). Absent from an older
server: read 0 and `""`.

`official` on a heat is true once every lane with a `name` has a `result_time` or a
`result_status` (`S-23`). Official results come only from heats Meet Manager marks
`OFFICIAL` or `SEEDED` — the heat's own status, else its event's; a file that writes no status at
all has its results taken as they are. Console times arrive between fetches in `results_snapshot`
(§5.2): its `lanes[].channel` is the lane, its `time` is `SS.hh` or `M:SS.hh`.

Every heat in running order — the file's, which is its sessions', not the event
numbers' — the whole start list, not just the next few (compare `next_heats`, §5.3).

**Rounds.** A meet file can give one event number several rounds — Splash numbers a
final like its prelim. A heat is then its `event`, `heat` **and** `round`: `round` is the
round's key (`prelims`, `final`, … — the vocabulary of `event_name_parts.round`, §5.1),
or `""` for a number with one round, which is nearly every number. Without
`?rounds=1`, each number lists its **live** round only — the last the file has seeded,
the one the console is on; fastest heats (`fastest_heat`) wait until the rest of their
event is official, and a final until a swim-off before it is swum (its heat
`UNOFFICIAL` or `OFFICIAL`, or with results) — so a client that keys its cards by event and heat never
sees two alike. With `?rounds=1`, every round is listed, each in its own place in
running order, with its own console times and results (`app.md` `S-24`). Either way
the heat's `event_name_parts.round` is set for a shared number, whatever the
operator hides from phones, so two cards never read the same. `current_round` (§5.1),
`results_snapshot.round` (§5.2) and `next_heats` (§5.3) name the live heat's round the
same way; an older server sends no `round` anywhere, read as `""`. Heats with no entries still appear with an empty
`lanes`. An empty `heats` is not an error: the meet is loaded but carries no
schedule yet, and the client waits for `schedule_update` on `/ws/schedule`.
`event` and `heat` are integers here (§5.1, type note). Each heat also carries
`event_name_parts` (§5.1).

The Pi serves the same body at **`GET /schedule.json`** (§4) — no meet in the
path, one meet per server. A client keeps one Schedule tab and changes only the
URL it fetches.

---

### 5.9 `GET /i18n/{lang}`

One language, everything a client renders itself. `lang` falls back to `en` when
the server has no such locale.

```json
{ "lang": "fr",
  "mobile":  { "scoreboard": "Tableau", "results": "Résultats", … },
  "labels":  { "short": { "event": "ÉP", "heat": "SÉR", "lane": "CL", … },
               "long":  { "event": "ÉPREUVE", "heat": "SÉRIE", "lane": "CL", … } },
  "event_name": { "unit": "m", "separator": "  —  ",
                  "freestyle": "libre", "girls": "Filles", … },
  "event_name_short": { "unit": "", "separator": " ", "relay": "",
                        "freestyle": "libre", "girls": "F", "medley_relay": "4N", … } }
```

- **English-merged per key**, the rule `display_strings` already follows: a
  half-translated locale falls back word by word rather than rendering blank.
- **`ETag` + `Cache-Control`.** The body changes only when the server's locale files
  do, so a client fetches one language once and revalidates.
- **Not meet-scoped**, which is the point: one response serves every meet on the
  server, and the Pi and the cloud serve the same body for the same language.
  There is no per-Pi wording, so a client may cache either server's copy.
- **`mobile` is every word a spectator reads that the web pages also show**: the
  tabs, the empty states, the filter sheet, and the picker's chrome and
  compliance text (§5.7). It does not carry words about the app or the device —
  a server sheet, a connection error, an OS requirement — which are native in
  each app (`app.md` `T-05`). Nor, for the apps, words they show before any server
  answers: `appearance*`, `language` and `language_auto` are served for the web
  picker, and native in each app.
- **No `display`.** The Qt display's status words (`waiting_server`, the menu) are
  read from `GET /config` → `display_strings` (§6), in the meet's language. No phone
  renders them, so they are not in the bundle an app snapshots.
- **`event_name`** is the vocabulary `update_scoreboard.event_name_parts` composes
  against (§5.1) — strokes, genders, age words, the unit and the separator. It is
  what lets an event name follow the reader's language instead of the meet's.
- **`event_name_short`** is the same vocabulary, short, for a name that repeats in
  a narrow row — the Schedule's cards (`app.md` `S-01`). It has every key
  `event_name` has, composes by the same rule, and needs no short mode in the
  composer: its `unit` and `relay` are empty (the `4x` in `dist` already says
  relay), its `separator` is one space, and its extra key `medley_relay` stands in
  for `medley` on a relay, which is not an IM. `4x100 m quatre nages relais  —
  Mixte 13-14  —  Série la plus rapide` reads `4x100 4N MX 13-14 SR`. An empty
  `unit` means no unit, not the default `m`.
- **`long` differs from `short` for `event` and `heat` only.** Every other header is
  a narrow column and carries its short word in both tables, so a client renders
  whichever table the user picked without a rule of its own (`app.md` `T-09`).
- `labels` here is the *bundled* table. A client wanting exactly what the operator
  chose can ignore this section entirely and render `settings.labels`.

Cost of a new language, by design: one file in `shared/locales/`, complete against
`en.toml` (a test enforces it). The operator panel's `panel/{lang}.toml` is
optional and falls back to English per key. Nothing is added to any meet payload,
and no client repo ships a spectator-facing string.

### 5.10 `GET /server`

The handshake a native client makes before anything else. Both servers answer it.

```json
{ "kind": "pi", "name": "Piscine Olympique",
  "contract": { "api": "v2", "app": "v1" } }
```

- **`kind`** decides the shape of the session, not just the base URL. A `pi` has one
  meet and no picker, so a client that lands on one goes straight to the board;
  a `cloud` starts at the meet list. Inferring this from a 404 on `/meets` is a
  protocol by accident.
- **`name`** is what a server list shows. A menu where every row reads "Splouch"
  is not a menu.
- **`contract`** is the versions *this build* implements, not the newest that
  exist — `api` for this document, `app` for [`app.md`](app.md). A client that needs
  a behaviour an older server lacks can then say so rather than rendering an empty
  screen; a test pins both to the documents' headers so they cannot drift.

  **A mismatch is a notice, never a refusal.** The values are bare tags (`"v2"`),
  compared for equality with the versions the client was built against. When either
  differs the client **connects anyway** and shows a one-line notice naming the two
  versions (`app.md` `P-14`). Newer server: every change is additive or ignorable
  (§1, unknown events are dropped). Older server: a feature degrades rather than
  failing — a v1 relay strips `running_time`, so the clock never starts and the lane
  pulse stands in for it. Neither is worth a blank board at a pool; a hard stop
  would be.

It is also the request a client makes against a hand-typed address before saving
it — a typo should fail at entry, not at the first blank board.

### 5.11 `GET /servers` (cloud)

A directory, not a whitelist.

```json
{ "servers": [ { "name": "Splouch", "url": "https://splouch.app", "kind": "cloud" },
               { "name": "Club X",  "url": "https://x.example",   "kind": "cloud" } ] }
```

Fetched rather than compiled into an app, for the reason §5.9 gives about strings:
a club standing up its own instance must not need a store release to become
reachable. The first entry is always *this* server, derived from the request, so the
endpoint is useful with no configuration; further entries come from `servers.json`
in the data directory, deduplicated by URL, with malformed entries dropped rather
than rendered as dead rows — including `http` to anything off the local network
(`app.md` `P-12`'s floor, the one clients apply to every listed address too).

What it is not: an authority. A client keeps whatever the user typed
(`app.md` `P-13`), and a server absent from every directory still works.

**Discovery on a LAN is separate and matters more at a pool.** A Pi publishes
`_splouch._tcp` over mDNS (port 5000, `kind=pi`, `path=/server`), so an app browses
for it instead of asking anyone to type an address. The hostname aliases the Pi also
publishes — `splouch.local` and the translated ones — are A records: they only help
someone who already knows what to type.

### 5.12 `POST /api/assign` (cloud, Pi → control plane)

Where a Pi publishes a meet. Asked before connecting, and again when the meet, the key
or the server changes, after a `rejected {reassign: true}`, or after repeated failed
connects to the given socket.

```json
→ { "key": "<relay key>", "meet_uid": "<stable per LENEX>" }
← { "meet_id": "2ba264dde31",
    "relay_url": "wss://ca1.splouch.org/ws/relay?meet=2ba264dde31",
    "ticket": "<opaque>", "region": "ca", "expires_in": 86400 }
```

- **`relay_url`** is built by the cloud. A Pi connects to it as given and never
  composes one: how a worker is addressed is the cloud's to change.
- **`ticket`** is opaque to the Pi. It names the meet, the worker and the organizer,
  carries a hash of the key, and lasts `expires_in` seconds. A worker checks it on
  `register` with no call to the control plane, so a Pi keeps reconnecting on a kept
  ticket while the control plane is down, until it runs out.
- **`region`** is the organizer's region (`ca`, `us`, `mx`, `eu`), the cloud administrator's
  call; the Pi shows it read-only.
- **403** `{reason}`: the key is unknown or revoked. **503** `{reason}`: no server in the
  organizer's region can take the meet; retry later.

---

### 5.13 `PUT /meet/{meet_id}/follow` (cloud)

The swimmers one device follows at one meet, for heat notifications (`app.md` §10).
Asked of the meet's `base` (§5.6), like its sockets. One row per device and meet: each
`PUT` replaces the last, and an empty `swimmers` removes it.

```json
{ "token": "<APNs device token, hex | FCM registration token>",
  "platform": "apns" | "fcm", "sandbox": false, "lang": "fr",
  "swimmers": [ { "name": "Emma Roy", "club": "CNQ" } ],
  "lead": { "minutes": 5 } | { "heats": 2 },
  "selected": true }
```

| Field | Rule |
| --- | --- |
| `token` | the platform's push token; 1–4096 characters |
| `platform` | `apns` or `fcm`; must be in the meet's `push` (§4) unless `swimmers` is empty, else `503` |
| `sandbox` | APNs only: the token is from a development build |
| `lang` | the language the notification text is composed in (`[push]` of `GET /locales`' files); unknown → English |
| `swimmers` | up to 20; `name` as the start list writes it (a lane's `name`, a relay team, or a `swimmers[].name`), `club` the lane's (`""` = any). Matched after `app.md` `S-09`'s fold |
| `lead` | `minutes`: 5, 10 or 15; `heats`: 1, 2 or 3. Default 5 minutes |
| `selected` | also notify when the console reaches the heat (`N-06`); default true |

**Answers.** `204` stored. `400` a field breaks a rule (the reason in `detail`). `404`
unknown meet. `409 {"base": "…"}` the meet is held by another worker: re-fetch its
config and `PUT` there. `503` this node cannot notify that platform.

**What is sent** (`app.md` `N-05`, `N-06`) — at most once per device, heat and kind:

- **APNs** — an alert: `title` the followed names in the heat, `body` e.g.
  `In about 5 min · Event 12, heat 3, lane 4\n200 m dos  —  Filles ≤12`;
  `interruption-level: time-sensitive`, `thread-id` = meet id, `apns-collapse-id`
  `<meet>:<event>:<heat>`, expires after 15 min. Custom keys `meet_id`, `event`, `heat`
  (integers) and `kind` (`upcoming` / `selected`).
- **FCM** — data only, `priority: HIGH`, `ttl: 900s`, `collapse_key`
  `<meet>:<event>:<heat>`: `title`, `body`, `meet_id`, `event`, `heat`, `kind`, all
  strings. The app posts the notification itself, in its channel for `kind`.

A token the platform reports dead (APNs `410`, `BadDeviceToken`; FCM `UNREGISTERED`) is
deleted with every follow it had.

---

## 6. Config for native clients

The browser clients receive display config through server-rendered templates
(`web._globals()` locally; the meet's `settings` block on the cloud). Native clients
have no template, so config is exposed as JSON — all three additions below are
**additive** (the browser UI is unchanged):

1. **Local `GET /config`** — what `web._globals()` injects (`num_lanes`, `theme_colors`,
   `theme_fonts`, `show_*` flags, `labels`) plus `meet_title`, `locale` and
   `display_strings`. The Qt display fetches this once on startup and again on a
   `reload` event.

   `display_strings` is the `[display]` section of the active locale file —
   status messages the *client* renders rather than the server (`waiting_server`,
   `connection_lost`, `retrying`), selected by the `locale` setting (Settings →
   Display → Scoreboard language) and English-merged so an untranslated key never
   renders blank. A native client needs these because it must say something while
   `/config` itself is still unreachable; the Qt display caches the last config on
   disk for exactly that reason.

   `console` is the same `{key, timed}` block the relay sends (§5.4), so a client
   connecting straight to a Pi gates its Results screen on the same fact a cloud
   attendee does. Absent from a server too old to send it, which reads as *there is
   a console*.

   `server_version` is the ref this server is running — the same value
   `/displays_update` broadcasts as `target`, a commit rather than a branch. It lets
   a display say whether it is in step, and update itself to match from its own
   operator menu (F1) without a browser on the server. `''` from a server too old to
   send it, which a client must read as *cannot tell* rather than *no update*.
2. **Cloud `GET /meet/{meet_id}/config`** — the meet's `settings` block (§5.4) plus
   `name`/`location`/`meet_date`/`live`, so a phone can theme and render the
   board without scraping the HTML page.
3. **Structured delta** — `lane_delta_seconds<i>`/`lane_delta_better<i>` in
   `update_scoreboard` and `delta_seconds`/`delta_better` in `results_snapshot`,
   alongside the browser's HTML `lane_delta<i>` (§5.1, §5.2).
4. **Cloud `GET /meets`, `GET /picker/config`, `GET /meet/{id}/schedule`** (§5.6–5.8) —
   the picker and schedule screens as data. Previously both existed only as rendered
   HTML, so a native client had nothing to call; the browser pages now build on the
   same helpers and cannot drift from them.
5. **`GET /i18n/{lang}` and `GET /locales`** (§5.9). The Qt display was already
   served its strings (`display_strings`) while the phone clients were told to
   embed theirs, which was the same problem answered two different ways: a
   fourth language meant one file here and two store submissions there, and a Pi's
   custom wording could never reach an embedded table. These endpoints let every
   non-browser client fetch what the TV already fetches. Clients still ship a
   snapshot as a floor and refresh into it, so nothing depends on the network to
   draw its first frame.

A native client's flow: list meets → fetch that meet's config and schedule → open the
WebSockets → merge event frames. The cloud relay `register` metadata (§5.4) carries the
same `settings` shape, so the two config sources agree.

### 6.1 Default palettes and faces

The values every server falls back to per key, and the two palettes a phone draws in
place of a meet's `theme_colors` (`app.md` `P-15`, `T-01`, `T-07`). A client copies
them key for key; it never picks its own. Source of truth: `DEFAULT_THEME_COLORS` and
`DEFAULT_THEME_FONTS` in `shared/py/splouch_i18n.py` (dark) and
`server/themes/white.toml` (light) — a change there is a change here.

| Key | Dark | Light |
| --- | --- | --- |
| `bg` | `#0d0d0d` | `#f8f8f8` |
| `header_bg` | `#1a1a1a` | `#ffffff` |
| `header_border` | `#2e2e2e` | `#dddddd` |
| `header_label` | `#3b9eff` | `#333333` |
| `header_value` | `#e0e0e0` | `#111111` |
| `th_text` | `#666666` | `#888888` |
| `th_bg` | `#1a1a1a` | `#f0f0f0` |
| `row_odd` | `#141414` | `#f5f5f5` |
| `row_even` | `#202020` | `#ffffff` |
| `row_text` | `#e0e0e0` | `#111111` |
| `time` | `#FFD700` | `#0055aa` |
| `delta_better` | `#4CAF50` | `#2e7d32` |
| `delta_worse` | `#808080` | `#757575` |
| `podium_gold` | `#545454` | `#d0d0d0` |
| `podium_silver` | `#424242` | `#dcdcdc` |
| `podium_bronze` | `#343434` | `#e8e8e8` |
| `schedule_event` | `#3b9eff` | `#0055cc` |
| `schedule_time` | `#FFD700` | `#0055aa` |
| `schedule_name` | `#e0e0e0` | `#111111` |
| `schedule_club` | `#666666` | `#888888` |
| `schedule_seed` | `#e0e0e0` | `#111111` |
| `schedule_seed_other` | `#3b9eff` | `#7b1fa2` |
| `schedule_console` | `#FFD700` | `#0055aa` |
| `schedule_official` | `#4ade80` | `#2e7d32` |

**Known contrast shortfall:** dark `th_text` on `row_even` is 2.84:1, under WCAG's 3:1
large-text bar (`app.md` §8). The fix is a change to this table, which every phone
client then copies.

`connection_lost` and `connection_lost_text` exist only for the Qt display, which alone
can tell the console has stopped talking to it. Faces, both palettes: `family`
`Overpass Mono`, `digits` `DSEG7Classic`, `timing` `Overpass Mono`.

---

## Changelog

- **Added since v2, additive**: `lane_split_place<i>` in `update_scoreboard` (§5.1),
  the Pi's order at each wall for a lane standing there, and `split_places` in
  `display_view` (§3), `off` or `on`, whether a TV shows it. A client that ignores
  both is unchanged.

- **Added since v2, additive**: `status` per lane in `results_snapshot` (§5.2), `DSQ`
  once Meet Manager disqualifies the swim, which then has no place or gap; the other
  lanes' places follow Meet Manager's order, and the snapshot is sent again when its
  results change. A client that ignores `status` shows the lane's console time, or a
  dash when the operator hides it, with no place.

- **Changed since v2, the version stands**: a `DSQ` lane on the Schedule (§5.8) can
  carry `console_time` and `result_time` as `""`, when the operator hides a
  disqualified swim's times; `dq_hide_times` in `schedule_snapshot` (§5.5) carries the
  choice to the cloud. A client already draws a status lane with no console time as
  the status alone (`app.md` `S-23`), so nothing to change there.

- **Changed since v2, the version stands**: `event_name_parts.age` (§5.1) and the
  Schedule's `age` (§5.8) are `""` for a band that leaves nobody out (`≤84`, `0-99`),
  and the operator's age group box now hides the event's band too, not only a heat's
  own (`age` and `age_key` both `""`). Clients render `age` verbatim and already
  draw a name with none, so nothing to change there.

- **Added since v2, additive**: `event_name_parts.round` can be `final_a` … `final_d`
  for a heat of an A, B, C or D final (§5.1, §5.8), with those words in
  `GET /i18n/{lang}` → `event_name` and `event_name_short` (§5.9); `finals` in
  `schedule_snapshot` (§5.5). A client that composes against the server's vocabulary
  (`app.md` `T-11`) shows `Final B` with no change. One that matches on
  `round == "final"` must also take `final_*`.

- **Changed since v2, the version stands**: a Lenex event with no name (Splash writes
  only its SWIMSTYLE) now carries its AGEGROUPs' ages in `event_name_parts.age` (§5.1):
  the span of all of them, so a timed final scored `≤7`, `8`, `9`, `10` reads `≤10`,
  and `11-12` to `17+` reads `11+`. An event whose heats have their own age groups (a
  final seeded one heat per group) carries none in its name; on the Schedule (§5.8)
  each such heat's `event_name_parts.age` is its own, beside `age` (`app.md` `S-25`).
  Clients render `age` verbatim, so nothing to change there.

- **Added since v2, additive**: `schedule_seed_other` in both palettes (§6.1), the
  colour of a seed swum in another course (§5.8 `seed_course`, `app.md` `S-27`). A
  client that ignores it draws that seed in `schedule_seed`.

- **Added since v2, additive**: `GET /i18n/{lang}` → `event_name_short` (§5.9), the
  short vocabulary the Schedule's cards compose against (`app.md` `S-01`). A
  client that ignores it composes the long name, as before. French `timed_final`
  now reads *Finale directe*, Splash's word.

- **Changed since v2, the version stands**: an age band with no lower limit is
  written `≤12`, not `< 12` (`event_name_parts.age`, §5.1; schedule `age`, §5.8),
  so `12 & Under` no longer reads as 11 and younger. Clients render `age`
  verbatim, so nothing to change there; a client that matched on `"< "` must not.

- **Added since v2, additive**: `lane_at_split<i>` in `update_scoreboard` (§5.1), for a
  board that reads the end of a heat from places. The apps read none, so they ignore it.

- **Added since v2, additive**: `results_pending` in `update_scoreboard` (§5.1), for a
  board that tints a podium. The apps tint none (`app.md` `L-19`), so they ignore it.

- **Removed since v2, the version stands**: `sport` in `GET /meets` (§5.6) and
  `GET /meet/{id}/config` (§4), and in the relay's `register` (§5.4). Splouch is a
  swimming product, so it was always `Swimming` or blank; no card showed it and only
  the picker search (`app.md` `P-17`) read it. A client that decoded it as optional
  now decodes nothing there; a Pi that still sends it is ignored.

- **Added since v2, additive**: `PUT /meet/{id}/follow` (§5.13) and `push` in
  `GET /meet/{id}/config` (§4) — heat notifications, `app.md` §10. Relay only: `dates`
  in `schedule_snapshot` (§5.5). A client that ignores `push` offers no notifications.

- **Added since v2, additive**: `official` per heat; `console_time`, `result_time`,
  `result_status`, `result_delta_seconds`, `result_delta_better` per lane in
  `GET /meet/{id}/schedule` and `GET /schedule.json` (§5.8); `schedule_seed`,
  `schedule_console`, `schedule_official` in both palettes (§6.1) — `app.md` `S-22`,
  `S-23`. Relay only: `results` in `schedule_snapshot` (§5.5).

- **Added since v2, additive**: `moved {url, base}` on the three attendee sockets (§3);
  `base`, `url`, `country`, `province` in `GET /meets` (§5.6); `base` in
  `GET /meet/{id}/config` — from the cloud running several workers (`app.md` v3,
  `C-11`, `C-12`, `P-01`, `P-17`). A client that ignores them works while a meet stays
  on the server's own address.

- **Relay only, not a client change**: `POST /api/assign` (§5.12), and a `ticket` that
  `register` now requires (§3, §5.4). A Pi from before this cannot publish to a cloud
  from after it. Spectator clients are unaffected, so the version stands.

- **v2** — `running_time` over the relay. It was stripped from every forwarded
  frame; the cloud now **throttles** it instead — at most one every 2s, plus any
  frame that also carries a `lane_running<i>` key — and deliberately keeps it out
  of the snapshot replayed on `join_meet` (§3, §5.1). Not an additive change: a
  v1 client could reasonably assume the field never arrives over the relay, and
  one that renders each frame verbatim now shows a clock that steps every two
  seconds. What to do with it is `app.md` `L-12` — re-base and
  interpolate, do not render.

- **Added since v2, documentation only**: §6.1 states the default palettes and faces
  the code already served, so a phone copies them rather than reading them out of
  Python; §5.6 says an offline meet keeps its scoreboard, not its results.

- **Added since v2, all additive so the version stands**: `GET /i18n/{lang}` and
  `GET /locales` (§5.9), `settings.label_style` (§5.4), `GET /server` /
  `GET /servers` (§5.10–5.11) with the Pi's `_splouch._tcp` mDNS record, and
  `settings.console` on the relay and on the Pi's `GET /config` (§5.4, §6). A v2
  client ignores all of it and is unaffected; `app.md` is what consumes them.
  `GET /i18n/{lang}` → `mobile` later gained the picker chrome and filter-sheet
  keys (§5.9), also additive. `GET /picker/config` → `strings` later gained
  `meet_search` and `no_meets_match` for `app.md` `P-17`, and `GET /meets` states
  its order, live meets first (§5.6); a client that ignores both is unaffected.

- **Added since v2, additive**: `event_name_parts.round` (§5.1) — the round of a
  Lenex event, with the words in `GET /i18n/{lang}` →
  `event_name`. `event_name` already ends with the round in the meet's language, so
  a client that composes from parts and ignores `round` only loses it there.

- **Removed since v2, the version stands**: `settings.label_overrides` (§5.4),
  with the per-Pi locale file it carried. It was documented as normally absent,
  so a client that read it already treated a missing key as `{}`; one that
  layered it now layers nothing. The `label_style` field beside it is unchanged.

- **Removed since v2, the version stands**: `GET /i18n/{lang}` → `display` (§5.9).
  No app read it, and the Qt display reads the same words from `GET /config` →
  `display_strings`, which is unchanged. A client that decoded it as optional now
  decodes nothing there.

- **Also removed since v2, the version stands**: `GET /search_suggestions`, on
  both servers, and with it its §4 rows. It read only the start list (`lane.name`,
  `lane.club`, `lane.swimmers[].name`), all of which `GET /meet/{id}/schedule` and
  the Pi's `GET /schedule.json` already carry, so a client could always have
  answered it itself — and should have: the request cost a round-trip per
  keystroke, and opened a window where the server's start list ran ahead of the
  client's and offered a swimmer the client could not then match. `app.md` `S-09`
  is the replacement and specifies the index, the fold included, so suggestions do
  not depend on which client the spectator is holding. This is the one removal a v2
  client can notice, and the only one that was not already how the servers behaved.
  It was also the single route the two servers wrote out separately instead of
  sharing a helper, and they had drifted: the cloud offered relay *team* names and
  the Pi did not, so the same query answered differently depending on which server
  an app was pointed at.

- **Added since v2, additive**: `event_name_short` beside `event_name` (§5.1), in
  `update_scoreboard`, `next_heats` (§5.3) and the results body, and `event_name` in
  `display_view` (§3), set per TV under Displays → TVs, `short` unless set otherwise.
  A client that ignores both shows the long name, as before.

- **Added since v2, additive**: `lane_times` in `display_view` (§3), `running` or
  `splits`: whether a TV runs the race clock in each swimming lane or shows its last
  split. A client that ignores it runs the clock, as before.

- **Added since v2, additive**: `lane_first<i>` beside `lane_name<i>` (§5.1), and
  `first` in each lane of the results body (§5.2) and of `next_heats` (§5.3): the
  swimmer's first name on its own. `short_names` in `display_view` (§3), whether a
  TV cuts the first or the last name of a swimmer too long for its row. A client
  that ignores them shows the whole name, as before.

- **Added since v2, additive**: `pixel_font` in `display_view` (§3), the face a TV
  draws on an LED wall. A client that ignores it keeps its own fonts.

- **Added since v2, additive**: `alternate` in `display_view` (§3), `off` or
  `on`: the time cell shows the club, time, diff and place in turn. A client that
  ignores it keeps its columns, as before.

- **Added since v2, additive**: `canvas` in `display_view` (§3), the rectangle of
  its screen a TV draws the board in, or `null`. A client that ignores it draws the
  whole screen, as before.

- **Pinned since v2, the version stands**: the six `settings.show_*_header` flags
  (§5.4), on the relay and on the Pi's `GET /config`, are always `true`. The Pi's
  Settings no longer offers them, because its TV boards dropped their column titles.
  The keys stay, so a client that reads them keeps its title row, which is what a
  meet on the defaults always showed. (The kiosk's `label_style` setting went at the
  same time: the TV board is short only. It was never on the wire, so nothing here
  changes for it.)

- **Stated since v2, nothing on the wire changed**: the Pi's `GET /schedule.json`
  and `GET /search_suggestions?q=` — the Pi's start list was HTML-only, against
  `app.md` §0.2. (`/schedule.json` is §4; stating the Pi's suggestions endpoint is
  what showed it had never been needed, and it was removed above.) Also: the clock
  string format and the event/heat type rule (§5.1); that
  `join_meet` for an unknown meet is silently ignored and a 404 on
  `GET /meet/{id}/config` is the signal a meet is gone (§3); and that a contract
  mismatch is a notice, not a refusal (§5.10). All of it was already how the
  servers behaved.

- **v1** — Initial contract after the Flask/Socket.IO → FastAPI/plain-WebSocket
  migration. Envelope `{event, data}`; local paths `/ws/scoreboard|results|settings|terminal`;
  cloud paths `/ws/relay|scoreboard|results|schedule` with `join_meet` rooms.
  Later additions, all additive and pre-production so the version stands: cloud
  `GET /meets`, `GET /picker/config`, `GET /meet/{id}/schedule` (§5.6–5.8).
