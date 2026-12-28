"""The order at each wall, for a TV set to show it (Settings → Displays → TVs →
Lap places, docs/api.md §5.1 `lane_split_place<i>`).

Most consoles send no place at a split, and on a CTS one a place is the finish
itself: posted at a wall it ends that lane's race on every board. So the Pi works
the order out from what it already has — each lane's length count and the time it
stopped on — and sends it under its own key, which ends nothing.

A lane that has just reached wall N is placed among the lanes that reached N: one
more than those that stopped there on a lower time, and those already past N. A
lane that reaches N later on a lower time (a packet late off the wire) moves the
others back, so every lane still standing at N is placed again. Only while the
lane stands still: the place goes the moment its clock runs again, and is never
given for the last length, whose place is the console's finish.

The place is only as good as the count: a CTS Gen6 infers lengths from touchpad
stops, so a missed or stray touch puts that lane at the wrong wall.
"""

from collections.abc import Callable

ROWS = range(1, 13)


class SplitPlaces:
    def __init__(self):
        # {row: {wall: hundredths}}: the time each lane stopped on at each wall.
        self._walls: dict[int, dict[int, int]] = {}
        # {row: wall}: the lanes showing a place now, and at which wall.
        self._shown: dict[int, int] = {}

    def reset(self, updates: dict) -> None:
        """A new heat: forget every wall, and take any place off the boards."""
        for row in self._shown:
            updates[f"lane_split_place{row}"] = ""
        self._walls.clear()
        self._shown.clear()

    def _hide(self, row: int, updates: dict) -> None:
        if self._shown.pop(row, None) is not None:
            updates[f"lane_split_place{row}"] = ""

    def _place(self, row: int, wall: int) -> int:
        own = self._walls[row][wall]
        ahead = 0
        for other, walls in self._walls.items():
            if other == row:
                continue
            if wall in walls:
                ahead += walls[wall] < own
            elif walls and max(walls) > wall:
                ahead += 1
        return ahead + 1

    def on_updates(
        self,
        updates: dict,
        *,
        running: set[int],
        at_split: Callable[[int], bool],
        expected: int,
        hundredths: Callable[[int], int | None],
    ) -> None:
        """Add `lane_split_place<i>` to *updates*, one decoder packet's changes.

        *running* is the rows whose clock runs, after this packet; *at_split*
        says whether the console gave the row a place at this wall itself;
        *expected* is the heat's length count (0: unknown); *hundredths* the
        time a row stopped on.
        """
        walls_reached = []
        for row in ROWS:
            # Running again, or a place from the console: the wall is behind it.
            if row in running or (updates.get(f"lane_place{row}") or "").strip():
                self._hide(row, updates)
            count = updates.get(f"lane_splits{row}")
            if count is None:
                continue
            count = int(count or 0)
            if count <= 0:
                self._walls.pop(row, None)
                self._hide(row, updates)
                continue
            if row in running or at_split(row) or (expected and count >= expected):
                continue
            time = hundredths(row)
            if time is None:
                continue
            self._walls.setdefault(row, {})[count] = time
            walls_reached.append(count)
            self._shown[row] = count
        # Everyone standing at a wall someone just reached, the newcomer included.
        for row, wall in self._shown.items():
            if wall in walls_reached:
                updates[f"lane_split_place{row}"] = str(self._place(row, wall))
