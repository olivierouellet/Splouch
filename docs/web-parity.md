# Splouch web phone pages — parity ledger

One row per feature ID in [`app.md`](app.md) **v2**, for the phone pages both servers
render: the cloud picker (`cloud/templates/picker.html`) and the shell and tabs in
`shared/templates/` (`mobile.html`, `live-mobile.html`, `results.html`,
`schedule.html`, `scoreboard_base.html`). The kiosk board and the Qt display are not
phone clients and have no rows here.

`app.md` owns *what* each feature is; this file owns *whether the web does it, and why
not* (`app.md` §0.1). Status is `done` / `deferred` / `diverges` / `n/a — <reason>`, as
defined there. A `diverges` row is temporary: the page changes, or `app.md` does.

**State (2026-09-30).** Written when `app.md` became v2 and stopped treating these pages
as its reference. Rows marked `done` describe pages that `app.md` v1 was itself written
from; the `diverges` rows are where v2 moved past them.

## 1. Meet picker

| ID | Status | Notes |
| --- | --- | --- |
| `P-01` | `done` | `picker.html` over `_picker_days(_public_meet_list)`: a `.day` per date, heading named by `toLocaleDateString`; name clamped to two lines, city · province code · country code on one line; one card height from `min-height`. Name does not shrink (CSS has no fit-to-box); no filter, so the codes always show. `test_cloud_picker_search.py` |
| `P-02` | `done` | |
| `P-03` | `done` | |
| `P-04` | `done` | |
| `P-05` | `done` | |
| `P-06` | `done` | one `<details class="disclaimer">` above the list and the search field: short text + *Details*, full text inline on tap, no script needed; old fold keys removed on load |
| `P-07` | `done` | settings' Privacy section, only while `analytics_enabled`: `#count-toggle` (`role="switch"`), `privacy_note`, `/privacy` link |
| `P-08` | `done` | |
| `P-09` | `done` | |
| `P-10` | `done` | the install card offers the reader's own store when their platform has a listing — narrowed by `User-Agent` as `GET /add` narrows it, every listing for an agent that cannot be placed — and Add to Home Screen otherwise |
| `P-11` | `n/a` | native-only — a page's origin is its server |
| `P-12` | `n/a` | native-only |
| `P-13` | `n/a` | native-only |
| `P-14` | `n/a` | native-only — a page is always the server's own version |
| `P-15` | `done` | `splouch_theme` cookie; the Pi's pages keep the operator's palette (no picker) |
| `P-16` | `n/a` | native-only; the web half is `GET /add` ([`api.md`](api.md) §4) |
| `P-17` | `done` | field in the list from 3 meets, `foldName()` from `fold.js`; province code and spellings, country code in `data-search`, the country's name added by the page script; a day with no match hidden |
| `P-18` | `done` | `compact` from `COMPACT_AFTER` in `cloud_control.py`; `.meets.compact` per day, no `<img>` rendered |
| `P-19` | `done` | gear `#settings-btn` → modal `<dialog id="settings">` side sheet (full width under 600px): Display, Privacy, About; Escape, backdrop tap and × close it |
| `P-20` | `n/a` | native-only — the `P-06` line does the job on the web |
| `P-21` | `n/a` | native-only |
| `P-22` | `done` | `.test-badge` after `.card-name` in `picker.html`, on cards and compact rows alike, from `t.test_meet` |
| `P-23` | `done` | Display section of `picker.html`'s sheet, cookie `splouch_results`, by place when absent (`reader_order` from the cloud); `results.html` reads it and ranks by `place_int` itself. A Pi serves no picker, so its pages follow the pool's order. `test_results_order.py` |

## 2. App shell

| ID | Status | Notes |
| --- | --- | --- |
| `A-01` | `done` | |
| `A-02` | `done` | |
| `A-03` | `done` | tab bar plus 28px edge strips |
| `A-04` | `done` | `sessionStorage['tab']` |
| `A-05` | `done` | hand-rolled pull, 80px threshold |
| `A-06` | `done` | `env(safe-area-inset-*)` |
| `A-07` | `done` | `mobile.html`: a narrow window (≤480px) stacks each label under its icon, a short one (≤480px tall) drops the labels |
| `A-08` | `done` | |
| `A-09` | `done` | `GET /mobile` 303s to `/`; a meet live on another worker 307s there instead |
| `A-10` | `done` | from the edge strips the current tab follows the finger and its neighbour slides in; a quarter of the width or a flick settles on it, less springs back, nothing past the first or last tab. Reduced motion switches without the slide. `tests/test_shell_swipe.py` |
| `A-11` | `done` | `show_results` in `mobile.html` |
| `A-12` | `done` | `mobile.html` back link fetches `<picker>/meets` (4 s) first; `#picker-down` on failure |

## 3. Scoreboard tab

| ID | Status | Notes |
| --- | --- | --- |
| `L-01` | `done` | small word above the number on any window taller than 500px; inline only on a phone on its side, where height runs out |
| `L-02`–`L-12` | `done` | |
| `L-13` | `done` | the first event/heat after a connect or a `reset` is a baseline (`last_event`/`last_heat` start at `null`); `tests/test_board_first_frame.py` |
| `L-14` | `done` | parent re-dispatches `resize` |
| `L-15` | `done` | two-line row below 600px wide (`scoreboard_base.html`) |
| `L-16` | `done` | full table from 600px wide, an upright tablet included; column titles capped at `3vw` so they fit there |
| `L-17` | `done` | `scrollWidth`/`clientWidth` ratio, gated on `lane_name` frames |
| `L-18`–`L-22` | `n/a` | not on a phone (`app.md`) |
| `L-23` | `done` | `SHOW_LAPS`, `lane_splits_n` in `scoreboard_base.html` |
| `L-25` | `done` | `markStillWater` in `scoreboard_base.html`, from the cells after every change (called by `speakBoard`); the wave is a CSS mask on the lane cell's `::after`, not the row's — Chrome makes a `<tr>` pseudo-element one more table column. `prefers-reduced-motion` stills it. `tests/test_still_water.py` |
| `L-26` | `done` | `shared/static/js/lanes.js` (`SplouchLanes`): choice in `splouch_lanes:<meet>` (the cloud's `meet_id`, a Pi's `meet_uid`), `storage` keeps the Scoreboard and Results tabs together; the shell passes `shell=1` and the button sits in the header, a page on its own floats it and shows it on input only; `?lanes=` outranks the choice; `enable(laneMode)` from `renderResults` (`R-06`). `tests/test_lane_order.py` |
| `L-24` | `done` | steps 2–4 in `fitCompactBoard` (`scoreboard_base.html`): the relay line goes, then the rows shrink to 0.72× at most, then the board scrolls. Step 1 is n/a — no top bar to take the header |

## 4. Results tab

| ID | Status | Notes |
| --- | --- | --- |
| `R-01` | `done` | the line replaces the table until a snapshot (`body.has-results`), in both orientations; `R-02`'s wipe brings it back |
| `R-02`–`R-10` | `done` | `R-06`: `blankRow(i, '')` for an unfilled rank; `R-05`/`R-07`: the `—` stays in the cell under the water, its text transparent (`L-25`) |

## 5. Schedule tab

| ID | Status | Notes |
| --- | --- | --- |
| `S-01` | `done` | `EV 12  HT 3` in the short labels whatever the board's style, the name beside it, the time trailing; the heading is a `role="heading"` whose `aria-label` says the long words |
| `S-02`–`S-08` | `done` | |
| `S-09` | `done` | local index, `foldName()`, no debounce |
| `S-10`–`S-21` | `done` | |
| `S-22` | `done` | colours from `_palette.html`; console times patched in place from `results_snapshot` |
| `S-23` | `done` | `±` button in the heading is the affordance and the screen reader's action, in the console colour until the heat is official; it appears when the first console times arrive; CSS crossfade; a status lane's gap after 2 s |

## 6. Connection and session

| ID | Status | Notes |
| --- | --- | --- |
| `C-01`–`C-09` | `done` | `shared/static/js/ws.js` |
| `C-10` | `done` | `shared/static/js/count.js` (`SplouchCount`): choice in `splouch_count`, id and its date in `splouch_vid` / `splouch_vid_at`, 13-month replacement, GPC starts off. `splouchVid()` in `scoreboard_base.html` / `schedule.html` calls it; the picker appends `#vid=<id>` or `#vid=0` to a card on another host, and `mobile.html` applies it with `accept()` before its frames load |
| `C-11` | `done` | a worker renders its pages with its `/wN` base (`wbase`), so sockets and tabs reach it; the picker links to it |
| `C-12` | `done` | `ws.js` sends the whole page to `moved.url` |

## 7. Theme and language

| ID | Status | Notes |
| --- | --- | --- |
| `T-01`, `T-02` | `done` | the reader's palette on the cloud (`P-15`); the operator's on the Pi |
| `T-03`–`T-08` | `done` | |
| `T-09` | `done` | long on the board on both servers (`_client_style`, `client_prefs`); the schedule route pins its cards short (`S-01`) |
| `T-10` | `n/a` | the server renders the strings into the page; there is no build to snapshot into |
| `T-11` | `done` | `composeEventName`, `kind` included (`test_test_race.py`) |

## 8. Accessibility

| ID | Status | Notes |
| --- | --- | --- |
| `X-01` | `done` | the drawn table is `aria-hidden`; a visually hidden list holds one sentence per lane, rebuilt from the cells on every frame and once a second while the clock runs (`speakBoard`). The lap count says `[mobile] spoken_laps`, the one word no column gives |
| `X-02` | `done` | `#spoken_heat`: `EVENT 12, HEAT 3`, empty before a number arrives; the two drawn cells are `aria-hidden` |
| `X-03` | `done` | each start-list lane is one hidden sentence in the long words, its drawn fragments `aria-hidden`; the heat heading likewise |
| `X-04` | `done` | heat headings, the picker's `<h1>`, and every empty state (`role="heading"`) |
| `X-05` | `done` | measured in Chrome: the gear, settings rows and ×, the disclaimer line, install-card close and store buttons, filter-sheet ✓ are 44px; chips, pills, the filter button, the two toggles and Reset keep their size and grow an invisible 44px band (chips up and down only) |
| `X-06` | `done` | menu rows `aria-pressed`, the menu button `aria-expanded`, the tab bar `tablist`/`tab`/`aria-selected`, the schedule toggles `aria-pressed`, an added suggestion `aria-disabled` |
| `X-07` | `done` | icons and glyphs beside words are `aria-hidden` (gear, hourglass, install card, filter, ↺, ✓, ×, pull-to-refresh). A chip still reads only its name — no `[mobile]` word says a tap removes it |
| `X-09` | `done` | the picker's live dot stands still and the schedule jumps rather than glides to the current heat under `prefers-reduced-motion`; the swipe settles without sliding (`A-10`). The board's lane pulse and lock flash keep running — they are information |
| `X-10` | `done` | closing settings returns focus to the gear (`close` handler, on top of the `<dialog>` default) |
| `X-08` | `done` | the browser's zoom, not the OS text size (the pages do not opt in to `-apple-system-body`). Checked at 200% — a 390px phone emulated as 195px at 4× — and at 320px: the picker's cards no longer force a 260px floor, its title and logo clear the menu button, the schedule wraps headings and names instead of cutting them below 360px, and the shell's hidden tab labels stay the tabs' names. Android Chrome's own text scaling is not emulated here |

Checked against Chrome's accessibility tree (DevTools `Accessibility.getFullAXTree`), not yet heard under VoiceOver or TalkBack.

## 10. Heat notifications

| ID | Status | Notes |
| --- | --- | --- |
| `N-01`–`N-11` | `n/a — native` | a phone page has no push token; the server half (`cloud_follows`, `cloud_push`) is shared by both apps |
