# `/live` vs the Qt board — layout parity

The Qt display in [`scoreboard/`](../../scoreboard/) replaced a Chromium kiosk pointed at
`http://splouch.local`, which redirects to `/live`, so `/live` was the reference for every
layout decision while the display was catching up to it. A second, diverged template
(`scoreboard.html`) once sat beside it with different column widths and a different heat
transition; it has been deleted, and the rows that cited it now stand on their own reasons.

**The Qt board is the reference now.** It is the display that actually hangs over the pool,
it is where the layout questions get answered first — shrink-to-fit, the inline EVENT/HEAT
word, the header shares, the 1% cell padding were all settled there — and `/live` and
[`shared/static/css/timing_display.css`](../../shared/static/css/timing_display.css) follow it.
A difference found from here on is the browser's to close unless there is a reason recorded
against it, and the reason goes in this file.

This file is the ledger. Every row below is one of:

| | |
| --- | --- |
| **match** | the two behave the same, by different means |
| **intentional** | they differ on purpose, with the reason given |
| **gap** | known missing work, tracked at the bottom |

Where a difference was drift rather than a decision, the fix went into whichever side was
wrong. Early on that was usually Qt; since the display became the reference it is usually
the browser. Both directions are recorded here, and each row says which way a port went.

---

## How layout is expressed

Nothing is shared between the two implementations; they are two renderings of the same
`/config` and the same `update_scoreboard` frames. The mechanisms have no common vocabulary,
so most "match" rows below mean *the same result by unrelated means*.

| Aspect | `/live` | Qt board |
| --- | --- | --- |
| layout model | flex column; the table is `table-layout: fixed` | `QVBoxLayout` + `QHBoxLayout` with stretch weights |
| sizing unit | `vw` / `vh`, off the viewport | fractions of the **parent widget** — row height, bar height |
| where sizes are computed | the CSS engine, continuously | each widget's own `resizeEvent` |
| text overflow | `fitNameFontSize()` scales the cell down by the overflow ratio, to half size at most, then ellipsis | `FitLabel` binary-searches the font size, elides at the 10px floor |
| row backgrounds | a `linear-gradient` synthesized into `#timing-bg` from each row's computed colour | `autoFillBackground` per `LaneRow` |
| animation | CSS `transition` / `@keyframes` | `QVariantAnimation` / `QPropertyAnimation`, interpolating by hand |
| colour changes | `transition: background-color` gives them free | Qt stylesheets do not animate — every fade is interpolated and re-applied |

**Shrink-to-fit was ported Qt → browser.** `/live` used to clip a long swimmer name
outright (`overflow: hidden`), while the Qt board had `FitLabel` from the start — drift,
not a decision, and the browser was the side that was wrong. `fitNameFontSize()` now
scales the cell by the overflow ratio, keeping the ellipsis as a floor for a name too
long to shrink into the cell at all. It runs only when a frame carries a `lane_name`
key, so it stays off the per-tick path during a race.

The two arrive at it differently: Qt binary-searches for the largest size that fits,
the browser computes one ratio from `scrollWidth` / `clientWidth` and applies it. Close
enough at a glance, and a search would cost a synchronous layout per step.

Note this is the *swimmer* name in a lane row. The **event name** in the header is a
separate case and still differs on purpose — see the header table below.

**Easing is an approximation, deliberately.** CSS `ease` is
`cubic-bezier(0.25, 0.1, 0.25, 1)`, which is front-loaded; `QEasingCurve.InOutCubic` and
`InOutQuad` are symmetric. At 500ms the difference is imperceptible and not worth a
hand-built Bézier spline.

---

## Header bar

Geometry first. The bar height is the one number everything else derives from.

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| bar height | 65px, 85px above `min-height: 700px` | `_H_BAR` = 10.5% of the window | **intentional** — 85px at 1080p is the floor of what reads across a pool deck |
| bottom border | `1px solid header_border` | `1px solid header_border` | match |
| cell dividers | `border-left: 1px solid header_border`, not on the first | same, on the four cells after the first | match |
| cell widths | `flex: 0 0` 13 / 13 / 48 / 16 / 10 % | stretch weights 13 / 13 / 48 / 16 / 10 | match — *ported Qt → browser*, see below |
| cell padding | `.header_cell` `6px 1vw` | 7% of the bar height (6px of 85), 1% of the window width | match — *ported Qt → browser*, see below |

**Fixed cell widths came from Qt, twice.** `/live` sized event/heat/chrono/clock to their
content and gave the name cell `flex: 1`, so the whole row shifted whenever the event number
gained a digit or the chrono appeared. The Qt board had fixed weights from the start, and
`live.html` took them. Then Qt **rebalanced** them when its EVENT/HEAT word moved beside the
number instead of above it: 10/10/51/16/13 became 13/13/48/16/10, the two label cells taking
what the wall clock gave up — the one cell nobody reads a race off. Measured, not guessed: at
13% `EV 12` and `HT 7` both reach the full digit size. The browser went inline later and has
now followed to the same five numbers. They sum to 100, so the weights *are* the percentages
— the same convention as the column weights.

At 1920 that gives the EVENT cell 250px, 211px of it usable after the 1% padding, against
115px under the old split with its old `2vw`. `fitHeaderCells()` shrinks the phrase only when
even that is not enough.

On the browser side this is **opt-in**, through a `header_cells_fixed` class on the bar.
`timing_display.css` is shared with `live-mobile.html` and `results.html`,
and only the kiosk page wants fixed shares — a phone in particular does not.

It only holds because the race clock keeps its slot when it has nothing to show. Both sides
now blank the text rather than removing the cell; `live.html`'s `stop_chrono()` used to set
`display: none`, which would have reflowed the fixed widths at the end of every heat.

### Cells, left to right

| Cell | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| meet title | absent; it lives on the splash | absent; it lives on the splash | match — *ported Qt → browser*. `live.html` only ever called `set_header_mode(true)`, so its title cell appeared on a cold board and never again; an idle bar now shows just the two clocks on both |
| EVENT / HEAT | the word **beside** the number, one size, `#header_event_cell` row flex | `HeaderCell` — the same, placed by hand | match — *ported Qt → browser*, see below |
| — position | first, hard against the left edge | first, hard against the left edge | match — the meet-title cell that used to precede them is gone |
| — text alignment | `justify-content: flex-start` | `AlignLeft`, placed from `rect.x()` | match — slack goes to the right on both, so the two cells start at the same offset whatever the words are |
| — word colour | `header_label` | `header_label` | match — and it is now the accent blue on both |
| — number colour | `header_value` (`#current_event`) | `header_value` | match — the browser followed the display here |
| — word size | the number's size, via `--header-num-size` | the number's size, `_R_DIGITS` | match |
| — shrink to fit | `fitHeaderCells()` measures the ratio and applies the smaller of the two | `solve_px()` per cell, `_sync_header_cells` hands both the smaller | match — CSS cannot shrink text, so the browser measures it the way `fitNameFontSize` does |
| — number size | 4.5vh, digits font | `_R_DIGITS` = 57% of the bar, digits font | match |
| — letter-spacing | `0.08em` on `.header_label` | `PercentageSpacing, 108` | match |
| event name | 2-line `-webkit-line-clamp`, 3vh, centred | one line, `FitLabel`, centred, `_R_VALUE` = 62% of the bar | **intentional** — CSS cannot shrink text to fit; wrapping is its only answer to a long name, and shrink-to-fit is the reason this display exists |
| race clock | `#live_chrono`, 4.5vh, `time`, digits font | same, `_R_DIGITS` | match |
| — precision | hundredths, interpolated | **tenths** — `fmt_clock(tenths=True)` | **intentional** — see below |
| — when it paints | only inside `if (any_running)` | only when `not heat_is_done()` — the same condition | match |
| — between heats | text blanked, cell kept | text blanked, widget kept | match — a removed cell drops out of the layout and everything to its left slides across |
| wall clock | `#meet_datetime`, 4.5vh, `header_label`, digits font | same, ticking every 10s (HH:MM only) | match — both moved to the accent blue together |

**The EVENT/HEAT word is inline and full size — ported Qt → browser.** The browser's old
1.8vh caption was 16px on a 1080p board: readable at a desk, absent across a pool deck,
which is the only distance this display is ever read at. Inline and equal-sized, `EV 12`
reads as one phrase. What the size difference used to do — separate the word from its
number — the accent blue does instead, which is why `header_label` and `header_value` must
stay distinguishable in any theme. Both sides already used those two keys, so the port was
layout and size only.

The size is a *ceiling* on both sides, not an answer: `EVENT 12` does not fit 10% of the bar
at 4.5vh, and a locale file may hold a longer custom word. Qt binary-searches for
the largest size that fits and gives both cells the smaller answer; the browser measures one
`clientWidth / scrollWidth` ratio per cell and applies the smaller, the same shape as
`fitNameFontSize`. Two sizes in one phrase reads as a mistake, and a divider between two
cells advertises it — which is why they have to agree rather than each be as large as it
can be.

The cell's **position, packing and padding** followed: the browser's meet-title cell is
gone, so event and heat lead the bar on both; both pack the pair hard left; and
`.header_cell` came down to `1vw`, the same 1% of the window width Qt insets by. The
header group is now match throughout.

Two sizing rules follow, and both broke the obvious implementation. A cell solves **one**
size for its word and its number together (`HeaderCell._relayout`), because two `FitLabel`s
in a box each solve for their own share and land a size apart. And EVENT and HEAT then take
the **smaller** of their two answers (`BoardWindow._sync_header_cells`), because `EVENT 12`
is a wider phrase than `HEAT 7` and a divider between two different sizes advertises it.
With the short labels (`EV`, `HT`) both reach the ceiling and the second rule costs nothing.

**The running clock shows tenths.** The console reports its own clock to tenths while a race
is on — a CTS blanks the hundredths digit and `_time_str` reads the blank back as a zero — so
on the Qt board the last digit was the interpolation's alone, changing twenty times a second
under the one number the whole hall is watching. `/live` never had the problem: it writes the
console's own string into the lane cells. It is still two digits (`1:05.20`), because a figure
that narrows by a character when it stops shifts everything around it. Only the *running*
clock rounds; a split or a final time is the console's own figure and goes through untouched.

**The clock only paints while the heat is unfinished.** A console does not stop
talking when the last swimmer touches — it keeps streaming `running_time`, counting on
past the winning time, until the operator resets it. Every recording in
`server/console_recordings/` carries a few hundred such frames per heat, which
`tests/test_console_tail_frames.py` pins. `/live` has always guarded this with
`if (any_running)`; the Qt board did not, so it cleared the header as the last lane
stopped and the very next frame started it counting again with the pool empty —
`26.00`, `31.90`, `45.80`. `heat_is_done()` is the same condition the browser spells
out inline, including its second half: a lane with a time but no place yet is still
being placed, so the heat is not over and the clock still belongs to it.

**Every cell centres its capitals, not its line box.** `AlignVCenter` centres ascent
plus descent, and two fonts share almost every row here — `EV` beside `12`, a swimmer's
name beside a lane number. At 62px Overpass Mono reports a 24px descent and DSEG7
Classic reports zero, so Qt centred one of them around a gap under the text the other
did not have and the word floated six pixels above its number. `FitLabel` shifts each
label by `capHeight/2 + height/2 - ascent`, which lands every face's cap band on the
row's centre line. Computed from the *font*, never from the current string: ink extents
would put `Roy` and `Zoé` at different heights and make a lane's time bob as its digits
changed. The browser needs none of this — CSS line boxes already sit where a reader
expects, which is why the problem is Qt-only rather than a divergence.

**Header cell padding is 1% on both — ported Qt → browser.** `_HDR_PAD_X` is 1% of the
window width and `.header_cell` is now `1vw`, which is the same thing. It was `2vw` in the
browser and half that here. That padding is a fraction of the *window*, so it costs every
cell the same however narrow: five cells at 2vw a side spend a fifth of the bar on
whitespace, which is what left no room for the word beside its number. The dividers already
separate the cells, so the browser followed this value down rather than Qt coming up.
| idle state | event/heat/name hidden; both clocks in place | event/heat/name blanked; both clocks in place | match — same result, different mechanism (below) |

The mechanisms differ here and have to. In the browser event/heat/name are `display: none`
while idle and nothing claims their share, now that the title cell that used to pick it up
is gone. Qt **blanks** those three rather than hiding them: a
hidden widget leaves the layout entirely and Qt redistributes its stretch, which under fixed
percentages is precisely what they exist to prevent. It used to hide them, and the wall clock
sat about three-quarters of the way across an idle board instead of hard right.

---

## Lane table

### Columns

Widths come straight from the CSS: `.lane-column` 5vw, `.club-column` 8vw, and 6/17/15vw for
place/time/delta out of `expand_cols()`. Name takes the remainder, as it does in CSS. They
sum to 100, so `_W_*` in `board.py` are the percentages directly.

| Column | width | data alignment | header alignment | font | Status |
| --- | --- | --- | --- | --- | --- |
| lane | 5 | centre | centre | **digits** | match |
| name | 49 | left | left | family | match |
| club | 8 | left | left | family | match |
| time | 17 | centre | centre | timing | match |
| delta | 15 | right | centre | timing | match |
| place | 6 | centre | centre | **digits** | match |

The digits font on lane numbers and places comes from
`table.timing-table tbody td:first-child, [id^="lane_place"]` in the CSS. Qt gave both the
main family until this audit, which on the stock theme is the difference between a
seven-segment board and a monospace one — the most visible thing that was wrong.

Neither board has column titles. A lane, a name and a time explain themselves, and the
row the titles took is better spent on the lanes. `/live` keeps an empty title row in its
markup only because, under `table-layout: fixed`, that row sets the column widths the timing
columns animate; `.no-titles` collapses it out of the height. Qt has no such row.

A TV shows the server's `event_name_short` (`200 Free G 13-14`) in the header, since on
a small screen the long name comes out small; Displays → TVs → *Long name* switches a
large one to `event_name`, sent as `display_view` → `event_name`. Only Qt has it — `/live` has no
TV entry to hold the choice — so `/live` is **intentionally** long only.

LED walls are Qt only, and **intentionally** so. Displays → TVs → *Screen area* draws the
board in one rectangle of the TV's picture (`display_view` → `canvas`), the rectangle an
HDMI sending card shows on the wall, and every size is taken from that rectangle instead of
the window. A Pi on the card is simpler than a browser in kiosk mode, so `/live` always
draws the whole page.

The three-column board is Qt only too. A canvas too narrow for `0:00.00` to stay 12px in the
time column, or a TV set to *Time, diff, position in turn* (`display_view` → `alternate`),
drops the club, diff and place columns and gives their room to the time. Alternating, the
time cell shows the club before the start, the clock while the lane swims, then the time,
diff and place in turn on one shared timer; nothing slides open at the start, and the lap
count is not shown.

Rows under 32px tall take the pixel face too, Qt only: every shrink-to-fit cell draws the
TV's LED font (Silkscreen, Tiny5 or Pixelify Sans, `display_view` → `pixel_font`) at
multiples of its grid with no smoothing, the header shortens `EV`/`HT` to a blue `E`/`H`
and drops its lines and the wall clock, and the column switches measure the time and the
club at the pixel size the row gives them: a club that does not fit loses its column to the
name rather than being cut. A smooth font at 5px smears into grey on an LED wall; this lights whole
LEDs. Eight lanes need 90 pixels of height in Silkscreen (docs/led-walls.md has every font and lane count). Nothing
slides open at the start on a wall either: a 500ms slide moves in whole-LED jumps.

Short names are Qt only too. A TV set to shorten (`display_view` → `short_names`) draws
`J. Tremblay` or `Julie T.` in place of a name too long for its row at full size, from
`lane_first<i>`; `/live` always shrinks the whole name.

*Lane times → Splits only* is Qt only too (`display_view` → `lane_times`). Only the header's
clock runs; a lane shows its split while the console holds it, then its split and its lap
count in turn (the lap in the header's blue) where no diff column shows the lap, or nothing
until the next touch. `/live` always runs the clock in every lane.

On a wall every other text the board draws takes the pixel face too: the waiting line, the
status message, both badges, the operator menu (on the whole canvas), the carousel title
and the Schedule, whose lines are one pixel-face line each. Clubs are cut at their column's
edge without a `…` rather than shrunk; the header's clock cell is as wide as what it shows,
and the header bar at least one pixel-face line tall.

| Padding | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| name cell | `0 2vw` | 2% of row width, left and right | match |
| club cell | `padding-right: 1vw` | 1% of row width | match |
| delta cell | `padding-right: 0.5vw` | 0.5% of row width | match |

Everything is proportional on both sides; there are no absolute pixel sizes in the Qt layout.

### Rows

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| striping | the top row = odd = `row_odd`, whichever lane it holds | same | match |
| lane order | starts at Displays → Appearance's `board_lane_direction`; `?lanes=up` / `down` in the address, else the reader's flip, kept per meet in the browser (`lanes.js`, docs/app.md `L-26`), from a button that shows only on input | its own `lane_direction`, set per TV under Displays → TVs; no control on the screen | **intentional** — a browser has a mouse to hand and no TVs entry; a TV has neither |
| row text size | 5vh, fixed | `_FONT_MAIN` = 52% of the row height, as a **ceiling** | **intentional** — `FitLabel` shrinks from there so a long name stays complete |
| overflow | clipped mid-glyph | shrink, then elide with `…` below 10px | **intentional** — the reason the display stopped being a web page |
| empty lane (docs/app.md `L-25`) | `tr.still-water`: a masked SVG wave after the lane number, faded at both ends, 35% of `th_text`, drifting a wavelength every 10 s off the wall clock (`markStillWater`) | `StillWater` over the row (`scoreboard/still_water.py`), the same path, proportions, fade and drift, every row at the smallest row's scale; the same rule for which rows (`_mark_still_water`) | match |
| empty lane on an LED wall | the same wave | drawn on whole pixels: one LED thick, no fade, `th_text` mixed 35% into the row's own background and drawn solid, a wavelength 12 times its rise, stepping a pixel at a time | **intentional** — an antialiased curve a pixel high smears across LEDs, and a sub-pixel drift shimmers on a panel |

### Relay sub-names

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| placement | `.name-sub`, a block under the team name in the same cell | second `FitLabel` in the name cell's `QVBoxLayout` | match |
| relative size | `0.7em` of the line above it | `_FONT_ALT` = 0.7 × `_FONT_MAIN` | match |
| opacity | `0.7` | `QGraphicsOpacityEffect` at 0.7 | match |
| empty | `.name-sub:empty { display: none }` | hidden when blank | match |
| team name on a relay row | still 5vh — the same size as a solo name | capped to the half-cell it now shares, so slightly smaller than a solo name | **intentional** — see below |

The two labels split the cell in the browser's own proportion (5 : 3.5), and each is then
capped from the height it actually gets. They used to split it 50/50 while the name kept a
ceiling derived from the *full* row height — and since `FitLabel` only ever solves for width,
a relay row's team name came out about twice the height of its own cell and clipped top and
bottom.

Capping it is where the two part company. CSS leaves the team name at 5vh whether or not a
relay line sits under it, and simply lets the pair overflow the row — which at ten lanes it
does. Qt cannot: an overflowing label is clipped through the glyph rather than spilling. So a
relay row's team name here is a little smaller than a solo swimmer's, which is the same
trade-off `FitLabel` makes everywhere else.

### Podium

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| when | at race end only — `mode_to_results()` and `race_finished` | the same condition, evaluated at the end of `apply_update`, plus `race_finished` | match |
| — validating console | `results_pending` holds `mode_to_results()`'s reveal; `race_finished` clears it; a row whose place left the podium loses its tint | `results_pending` gates the `apply_update` reveal; `race_finished` clears it | match |
| order | gold, silver, bronze at 0 / 400 / 800ms | same | match |
| fade in | 0.5s `background-color` transition | 500ms interpolated `QVariantAnimation` | match |
| fade out | same transition, at the heat change | `fade_podium_out`, step 1 of the dissolve | match |
| cleared by | `clear_podium()` from `mode_to_intro()` and `mode_to_running()` | `BoardWindow.clear_podium()` at race start | match |
| gated by | `SHOW_PODIUM` | `cfg.show_podium` | match |

Qt used to tint from `update_from` on every frame, so the first finisher's row went gold while
everyone else was still swimming.

Qt needs a latch (`_podium_shown`) that the browser does not: the reveal is evaluated at the end
of *every* `apply_update`, so without one the 400ms stagger would restart on each frame, while
the browser reveals only on a state change and is idempotent by construction. The latch has to
be cleared everywhere a heat can end, and a heat-key change is not the only way — a false start
re-swum under the same number, a console board reset, a recording replayed from the top. With
only the heat key clearing it, the previous attempt's colours stayed on the rows and the reveal
refused to repaint them, so a new winner could sit in silver while the runner-up held gold.
`clear_podium()` covers the race-start case; `LaneRow.drop_stale_podium` covers the rest, taking
a tint off a row whose place has gone without ever *adding* one outside the reveal.

### Lane times

The time cell has two owners, and which one is in charge is the whole mechanism.

| `lane_running<i>` | shows | colour |
| --- | --- | --- |
| `true` | the race clock, ticking | grey `#a0a0a0` |
| `false`, just now | `lane_time<i>` — the split | 0.8s flash from white to `time` |
| `false`, settled | `lane_time<i>` | `time` |

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| running colour | `.time-running { color: #a0a0a0 }` | same value | match |
| lock flash | `@keyframes time-lock-flash`, 0.8s `ease-out`, `#ffffff` → `time` | `QVariantAnimation`, 0.8s `OutQuad` | match |
| trigger | the running → not-running edge (`was_running`) | the same edge, in `apply_update` | match |
| reset | `reset_times()` from `mode_to_intro()` | `LaneRow.clear()`, step 4 of the dissolve | match |

`#a0a0a0` and `#ffffff` are hardcoded on both sides — they are not theme keys in the CSS
either, so the Qt board hardcodes them too rather than inventing settings the operator would
find in only one of the two displays.

### Lane deltas and lap counts

The delta cell has two tenants, and the handover between them is the signal. While a
lane is swimming it carries the lengths that lane has completed; at the finish the
delta takes the cell back. The column header never moves — the colours say which
tenant is in. Gated on `show_laps` (Settings → Display → Features), off by default.

Why here and not the place column, which is where this started: `#3` and `3` a length
apart are the same glyph at pool-deck distance, and the header would have to swap
between `PL` and `LP` in English — an anagram — while French and Spanish both already
say `POS` and could not swap at all. The delta column is empty for the entire race and
fills only at the finish, so it was free.

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| lap colour | `.td_delta.lap-count { color: var(--color-header-label) }` | `_style_lap` → `cfg.color('header_label')` | match — the accent blue the EVENT/HEAT words take, from the theme, not a new key |
| cell alignment | `.td_delta { text-align: center }` | `delta_label` `AlignCenter`, no right padding | match — centred once the cell gained a second tenant; a right-aligned single digit sat against the place column |
| direction | `lapText()` — `LAP_DIRECTION`, `expected - done` clamped at 0 | `LaneRow.lap_for()`, same rule from `cfg.lap_direction` | match — both fall back to counting up when `expected_splits` is 0 |
| when it first appears | counting up on the first split; counting down from the start (`lane_running<i>`), in any lane with a name | same two conditions | match — the countdown has the whole race to report before anyone has swum, but not before the gun |
| when it shows | `lapVisible()`: setting on, count > 0 (or counting down in a running lane with a swimmer), no place, no delta | `LaneRow.lap_for()`, same rule | match |
| who writes the cell | `renderDelta()` only — `lane_delta<i>` is out of `VALID_FIELDS` | `update_from` writes the delta, then `set_lap` overwrites | match — one writer per side |
| reset | `reset_state()` and `mode_to_intro()` clear the remembered state | `LaneRow.clear()`; `_drop_stale_timing` forgets `lane_splits` | match |

Three implementations of one rule (`live.html`, `scoreboard_base.html`, `board.py`) —
the kiosk keeps its own frame handler because it predates the shared base. They are
guarded together in [`tests/test_lap_counts.py`](../../tests/test_lap_counts.py), which
drives the two browser copies under JavaScriptCore and the Qt one against real widgets.

### Column reveal

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| what moves | time, delta, place | same | match |
| duration | `.timing-anim`, `0.5s ease` | `_COL_ANIM_MS` = 500, `InOutCubic` | match |
| mechanism | `width` + `max-width` on the `th`, inherited via `table-layout: fixed` | `maximumWidth` per cell | match |
| time header while collapsed | `_tc.innerHTML = ''` | text blanked | match |
| operator toggle | `columns_state {hidden}` | same | match |
| idle board | expanded | expanded | match — an idle board should look finished, not half-drawn |

Qt drives this through `maximumWidth` rather than layout stretch: these cells use
`QSizePolicy.Ignored`, which carries the Expand flag, so a stretch of 0 would not reliably
close them.

### Column visibility

| Case | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| column hidden (`show_name`, `show_club`, `show_delta`, `show_position`) | `display: none` on the cells and the width row | `setVisible(False)` on the cells | match |

The `show_*_header` flags are gone from Settings. The server still sends each as `true` for
the phones, whose title row stays (docs/app.md `L-08`); neither TV board reads them.

---

## Transitions between heats

| Aspect | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| results → next heat | instant cut | five-step dissolve | **intentional** — a fade reads better at TV distance, where an instant cut looks like a glitch |
| state machine | intro / running / results, with a 350ms leave-results debounce and a 3s `brief_results` | none; heat-key change and `lane_running` drive it directly | **gap**, see below |

The dissolve is five 500ms steps: podium tints fade, columns close, the table fades out, the
new heat is painted while invisible, the table fades back in. The table *pauses* from step 1
to step 4 — frames still merge into the snapshot, they just are not painted, so the next
heat's names cannot appear over the outgoing results. A race starting cancels it outright,
and an empty board skips it, since two seconds of dissolving nothing just looks slow.

---

## Overlays

| Overlay | `/live` | Qt board | Status |
| --- | --- | --- | --- |
| splash / carousel | `#carousel-overlay`, `inset: 4%`, `object-fit: contain` | `SplashOverlay`, same 4% inset | match |
| — fade | 0.8s in/out, 1s cross-fade | `FADE_MS` 800, `CROSSFADE_MS` 1000 | match |
| — meet title | absent | across the top 12% | **intentional** — a splash with no idea whose meet it is helps nobody |
| — background | `#000` | `shared/static/img/scoreboard_bg.png`, cropped to cover | **intentional** — sponsor logos are usually transparent PNGs, and what sits behind them is most of what the audience sees |
| test badge | `.test-overlay` — bottom 2.5vh, `0.6vh 2.5vw`, 2.2vh bold, `0.15em`, radius 6, `row_text` at 75%, `bg` text | same proportions, same 75% | match |
| — session start | `reset_state(); mode_to_intro()` | `BoardWindow.reset()` from `app._on_frame` | match |
| — session stop | badge down, board untouched | same | match |
| — `reset` (session over, real meet back) | `reset_state(); clear_lane_results(); mode_to_intro()` — the result cells emptied, and an empty board is never taken for a finished heat (`any_result`) | `BoardWindow.reset()`, which clears every row | match |
| cold-boot waiting screen | — | full-screen, opaque, `set_status()` | **Qt only** — the browser has no equivalent; a kiosk with a blank TV needs to say why |
| link-lost badge | — | a pill, top centre, plus a frozen tinted clock | **Qt only** — `/live` shows stale data silently, which is worse |
| operator menu | — | `OperatorMenu`, centred panel on **F1** | **Qt only** — a browser tab has an address bar and a keyboard the user already owns; a kiosk has neither |

`/live` never signals a dropped connection at all: it keeps whatever the last frame
said on screen indefinitely, with no indication that it is no longer live. The Qt
board deliberately goes further, because it is the one on the pool deck.

The status overlay must never be used for `test_mode`: it is opaque and full-screen, so it
would hide the very board the operator is testing. The operator menu is the same rule again:
a panel over the middle, not a takeover, because a meet does not stop because somebody
opened a menu. It is modal to the *keyboard* and not to the board — while it is up it
swallows every key but Ctrl+Q, since letting the unhandled ones through looks harmless
until F11 resizes the window out from under the panel somebody is reading.

Starting a session must wipe the board, and it matters more here than in the browser: a
recording replays the same event and heat on every run, so on a re-run the heat key never
changes, the dissolve never fires, and nothing else clears what the last run left behind — the
new start list painted over the old times, places and podium, with the badge on top announcing
that all of it was a test.

---

## Known gaps

Carried from [`scoreboard/README.md`](../../scoreboard/README.md). These are missing work, not
decisions.

| Gap | Detail |
| --- | --- |
| automatic idle splash | Neither display has one: the Qt overlay is operator-driven, and `/live` never had a timeout — the `INTRO_TIMEOUT` / `RESULTS_TIMEOUT` this row used to cite belonged to the retired second template. Both boards hold the last start list until someone presses the button. |
| results hold | `/live` distinguishes a brief result from a full one (`brief_results`). Here results simply stay until the next heat arrives. |
| background image behind the table | Neither display does this today — `.background` in the CSS is a flat `--color-bg` fill. Worth having on both. |

---

## Rules that keep the two in step

- **The Qt package must not import from `server/`.** It is a remote client of the API in
  [`docs/api.md`](../api.md), exactly like the phone apps. Sharing a repo is a
  convenience, not a licence to cheat.
- **Frames are partial.** `update_scoreboard` carries only changed keys; both sides merge.
- **Deltas come from the structured fields** — `lane_delta_seconds<i>` and
  `lane_delta_better<i>`, not the HTML `lane_delta<i>` blob, whose CSS classes resolve to
  nothing outside the page (`docs/api.md` §5.1).
- **The two run the same git ref.** That is what guarantees they agree about the WebSocket
  contract; displays register their ref on connect and Settings → Network flags a mismatch.

`cloud/templates/live-mobile.html` is a third, deliberately simpler display and is **not** in
scope here — see [`cloud-parity.md`](cloud-parity.md).
