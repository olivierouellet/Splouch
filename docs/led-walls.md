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

## Before a meet

Try the wall with a test session (Settings → Test) before the meet: a screen render
cannot show how bright the panels are, how they scan, or whether the sending card
scales the picture instead of cutting it.
