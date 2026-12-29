# LED walls

A TV Pi can drive an LED wall: HUB75 panels behind an HDMI sending card (Novastar,
Colorlight and the like), which shows one rectangle of the Pi's HDMI picture on the
panels. Everything below is set per TV, in **Settings → Displays → TVs**.

## Setting one up

1. Connect the Pi's HDMI output to the sending card, and note in the card's own
   software which rectangle of the HDMI picture it sends to the panels.
2. In the TV's row, set **Screen area** to the wall's size in pixels (a preset, or
   *Custom*), with *at* the card's offset if it does not start at 0, 0. Hold
   **Apply**: the board redraws in that rectangle at once.
3. Pick the **LED font**. Silkscreen is the most legible from a distance; Tiny5 fits
   about a third more letters; Pixelify Sans has lower-case and needs taller rows.

Below 32 pixels a row, the board switches to the LED font by itself, drawn on whole
pixels with no smoothing. On a narrow wall it drops to three columns (lane, name,
time), keeping the club when four letters fit. There, only the header's clock runs:
each lane shows its split while the console holds it, its lap count in between when
laps are counted, and its time at the end. On a wide wall's six columns, the diff
column stays shut, its room the names', until the first lap or gap lands. The other
choices in the row help on a wall too:

- **Time, diff, position in turn** shows the club before the start, then the time, the
  diff and the place in turn in the time column.
- **Names** shortens a name too long for its row: *J. Tremblay*, *M-È Côté*, *A M Roy*
  or *Julie T.*.
- **Lane times → Splits only** stops the clock running in every lane: only the
  header's runs. Each lane shows its split while the console holds it; with lap
  counts on, the split and the lap then take turns until the next touch, and
  without them the lane is empty until then.
- **Lap places → At every wall** shows each lane's order at the wall it has just
  touched, in the place column, for as long as its time stands there. The Pi works it
  out from the length counts, so it is only as good as they are: on a CTS Gen6, which
  infers lengths from touchpad stops, a missed touch puts a lane at the wrong wall.
  **Console only** shows just the places the console itself sends at a wall.

An empty lane is still water, as on the phones: one wave across the row after the
lane number, drifting with every other empty lane. On a TV it is the phones' faint,
faded wave; on a wall it is drawn on whole pixels, one LED thick, just as faint, and moves one
pixel at a time, so it neither blurs nor shimmers. Its colour is the theme's column
titles colour (Settings → Theme), toned down against the row.

## How tall a wall needs to be

Each lane row, and the header bar, must be at least one line of the LED font at its
smallest size. The smallest wall that draws every lane, in pixels of height:

| LED font | text size | 4 lanes | 6 lanes | 8 lanes | 10 lanes | 12 lanes |
| --- | --- | --- | --- | --- | --- | --- |
| Silkscreen | 8 px | 50 | 70 | 90 | 111 | 133 |
| Tiny5 | 8 px | 45 | 63 | 81 | 100 | 120 |
| Pixelify Sans | 11 px | 65 | 91 | 117 | 145 | 174 |

Text twice that size (16 px, or 22 px for Pixelify Sans) needs about twice the
height: 178 pixels for 8 lanes in Silkscreen, 160 in Tiny5, 232 in Pixelify Sans.

Under the minimum the rows are shorter than the text, and its top and bottom are cut.
Panels most often come as 64 × 32 modules, so walls are usually 64, 96, 128 or 192
pixels tall: 96 is the least for 8 lanes in Silkscreen, 64 for 4 or 6 lanes in Tiny5.

Width matters less: the columns fit what they hold and the name takes the rest. A
wall 192 pixels wide shows eight lanes with clubs and whole names of about 14
letters at 8 px.

## Choosing panels

Four things decide a wall: how tall its capitals come out, whether it is wide
enough to keep the place column, what it draws from the outlet, and whether its
controller takes the Pi's picture. The numbers below come from the board's own
drawing, not from a wall on a pool deck: print a lane at real size (below) before
ordering.

**Capitals.** In an LED font a capital is a whole number of LEDs tall, so its
height is that number times the pitch. Rows of 32 pixels and up take the theme
font instead, at about half the row: capitals 14 LEDs tall in 38-pixel rows, 18 in
57-pixel ones. A row is the wall's height, less the header bar, shared by the lanes.

| LED font | text size | capitals | row at least | wall at least this wide for the place column |
| --- | --- | --- | --- | --- |
| Silkscreen | 8 / 16 / 24 px | 5 / 10 / 15 LEDs | 10 / 20 / 31 px | 224 / 436 / 648 px |
| Tiny5 | 8 / 16 / 24 px | 5 / 10 / 15 LEDs | 9 / 18 / 27 px | 153 / 295 / 436 px |
| Pixelify Sans | 11 / 22 px | 8 / 15 LEDs | 13 / 26 px | 230 / 448 px |

As a rule of thumb, capitals need about 25 mm for every 10 m between the stands and
the wall to be read at all, and half as much again to be read at a glance: 50 mm
at 20 m is the least, 75 mm is comfortable. So 10 LEDs at P5 and 5 LEDs at P10 both
give 50 mm.

**Width.** Narrower than the table's width, the board goes to three columns and the
place takes turns in the time cell. Past it, the name gets what is left: about 125
pixels on a 256-pixel wall, room for some 20 letters at 8 px.

**Pitch.** A wall looks solid from about as many metres as its pitch has
millimetres: P10 from 10 m, P4 from 4 m. Past that, a finer pitch at the same size
buys pixels, not legibility: smoother letters and longer names, for more panels.
Rental companies mostly stock P2.6 to P4.8 cabinets of 500 × 500 mm (128 pixels a
side at P3.9, 104 at P4.8). P5 and P10 come as cheaper modules for permanent signs.

**Power.** Size the outlet for the panels' maximum draw from their spec sheet, all
LEDs white at full brightness, plus about 50 W for the Pi and the sending card. A
board is mostly dark and draws far less, but a white test pattern draws it all. On
120 V, a continuous load may take 80% of the breaker: 1440 W on 15 A, 1920 W on
20 A. Cap the brightness in the sending card's software: indoors, outdoor panels
need well under half of theirs, and the cap lowers the maximum too.

**Controller.** Buy full-colour (RGB) panels, so the board keeps its colours, and a
sending card that takes a live HDMI picture. Many P10 kits come with a controller
that stores text and plays it back over USB or Wi-Fi: it cannot show the board.

### Print a lane before ordering

`tools/led_sim.py` draws the board on the wall you are thinking of, with a finished
heat, and says what it chose:

```bash
uv run python tools/led_sim.py --cabinets 4x2 --cabinet-px 128 --pitch 3.9 --lanes 6
uv run python tools/led_sim.py --size 256x80 --pitch 10 --lanes 6
```

It writes the picture the Pi would send, the same drawn as LEDs, and a PDF of one
lane row at real size, LED by LED, tiled on Letter or A4 pages (`--paper a4`,
`--ink-saver` for dots on white). Print it at 100%, check the 100 mm bar, trim and
tape the pages together, hang the strip where the wall would go and read it from
the back of the stands. Paper does not glow: lit LEDs read a little better, and
far too bright ones worse.

## Before a meet

Try the wall with a test session (Settings → Test) before the meet: a screen render
cannot show how bright the panels are, how they scan, or whether the sending card
scales the picture instead of cutting it.
