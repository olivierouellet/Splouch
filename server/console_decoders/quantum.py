from .base import ConsoleDecoder, DecoderOption, SerialConfig, serial_from
from .utils import first_lane_of, lane_digit_row

# OSM6 control bytes (all < 0x80, compatible with 7-bit framing)
_SOH = 0x01  # Start of Heading — every frame begins here
_STX = 0x02  # Start of Text — separates header from time in pt2
_EOT = 0x04  # End of Transmission — frame terminator
_HOME = 0x08  # Home — third byte of the standard frame prefix
_LF = 0x0A  # Line Feed — identifies pt2 (4th byte after prefix)
_DC2 = 0x12  # Device Control 2 — alive message marker
_DC4 = 0x14  # Device Control 4 — alive message marker

# The used-lane mask DD: one bit per lane digit, highest bit first — digits 0-4 in
# the first byte, 5-9 in the second. An ARES 21 capture settled the order: a heat
# swum in lanes 1-7 of a 10-lane pool sent `/<` (0x2F 0x3C), which is exactly those
# seven digits read this way, and no other reading of the two bytes gives them.
_DD_LANES = ("01234", "56789")

# OSM6 streams no clock, so the decoder sends its own, once a tenth: the cadence of
# a console that does stream one (a CTS sends its clock every 0.1 s), and the last
# digit any board shows.
_CLOCK_STEP = 10  # hundredths

_ALIVE = [_SOH, _DC2, ord("9"), _DC4, ord("T"), ord("P"), _EOT]
_PREFIX = [_SOH, _STX, _HOME]


def _parse_time(s: str) -> str:
    """Normalize OSM6 time 'HH:MM:SS.cc' (blanked leading parts) to M:SS.cc."""
    parts = [p.strip() for p in s.strip().split(":")]
    parts = [p for p in parts if p]  # drop blank segments (spaces = absent)
    if not parts:
        return ""
    try:
        if len(parts) == 3:
            total_min = int(parts[0]) * 60 + int(parts[1])
            sec = parts[2]
            return f"{total_min}:{sec}" if total_min else sec
        if len(parts) == 2:
            m_val = int(parts[0])
            sec = parts[1]
            return f"{m_val}:{sec}" if m_val else sec
        return parts[0]
    except ValueError:
        return ""


def _clock_text(hundredths: int) -> str:
    """Hundredths as the clock string every board reads: `ss.hh`, or `m:ss.hh`."""
    minutes, rest = divmod(hundredths, 6000)
    if minutes:
        return f"{minutes}:{rest // 100:02d}.{rest % 100:02d}"
    return f"{rest // 100}.{rest % 100:02d}"


def _heat_of(event: str, heat: str) -> tuple[int, int] | None:
    """(event, heat) from a pair's FFF and GG, or None unless both are above 0."""
    try:
        pair = (int(event), int(heat))
    except ValueError:
        return None
    return pair if pair[0] > 0 and pair[1] > 0 else None


class QuantumDecoder(ConsoleDecoder):
    """Decoder for the Swiss Timing OSM6 data output (Quantum, and the ARES 21 GP port).

    Serial protocol: 9600 baud, RS-422/485, 7-E-1: "OSM6 types: 9600 7 even 1" (ARES
    Swimming manual §9.1.2). Unconfirmed on a Quantum, hence the option. Messages
    arrive as paired frames (pt1 + pt2), each framed by
    SOH+STX+HOME … EOT. pt2 is identified by LF as the 4th byte. The field layout
    is the ARES "GP output" of Swiss Timing doc 0100.064 §2, exactly.

    OSM6 tells of events only — the heat readied, the start, each touch — and
    streams no clock. So the decoder runs the race clock itself from the start and
    sends it a tenth at a time (`tick`) until every swimmer in the heat is in. A
    split stops its lane on the split time and place for `osm6_split_hold` seconds,
    as the pool's own board does, then the lane runs on with the clock.

    See console_decoders/swiss_timing_quantum_serial.md for the full
    protocol reference.
    Source: hakostra/swimming-scoreboard (comms.py, GPL-3.0).
    """

    OPTIONS = (
        DecoderOption(
            key="serial_format",
            label="Serial format",
            choices=(("8N1", "8-N-1"), ("7E1", "7-E-1")),
            default="7E1",
            help="OSM6 is sent at 7-E-1. If nothing decodes, try the other.",
        ),
        DecoderOption(
            key="lane_zero",
            label="Lane digit 0",
            choices=(("10", "Lane 10"), ("ignore", "Ignore")),
            default="10",
            help="The lane is one character; 0 is lane 10 on an ARES 21. "
            "Unconfirmed on other consoles.",
        ),
        DecoderOption(
            key="osm6_split_hold",
            label="Split time on the board",
            choices=(
                ("3", "3 s"),
                ("5", "5 s"),
                ("8", "8 s"),
                ("10", "10 s"),
                ("15", "15 s"),
            ),
            default="8",
            help="How long a lane shows its split time and place before its "
            "chrono runs again. Match the pool's own scoreboard.",
        ),
    )

    def __init__(self, cfg: dict) -> None:
        self._serial_config = SerialConfig(
            baud=9600, bytesize=7, parity="E", stopbits=1
        )
        self._lane_zero = "10"
        self._hold = 8.0
        self._pending_pt1: list[int] | None = None
        self._dd_lanes: frozenset[int] = frozenset()

        self.lane_times: dict[int, str] = {}
        self.lane_places: dict[int, str] = {}
        self.lane_running: dict[int, bool] = {}
        self.lane_splits: dict[int, int] = {}
        self.last_event_sent: tuple[int, int] = (0, 0)
        self._race_active = False
        self.lane_seed_times: dict[int, str] = {}

        # The race clock: when the start came, on `clock()`, and the last tenth sent.
        self._started_at: float | None = None
        self._clock_sent = -1
        # Lanes the start put in the water that have not finished: the clock runs
        # while there is one, and a split hold hands only these back to it.
        self._racing: set[int] = set()
        # Lanes showing a split, and when it comes off the board.
        self._held: dict[int, float] = {}
        # Lanes whose place is the order at a wall, not a finish.
        self._at_split: set[int] = set()
        self.configure(cfg)

    @property
    def serial_config(self) -> SerialConfig:
        return self._serial_config

    def is_packet_start(self, byte: int, buffer: list[int]) -> bool:
        return byte == _SOH

    @property
    def max_packet_bytes(self) -> int:
        return 32

    def configure(self, cfg: dict) -> None:
        self.num_lanes = int(cfg.get("num_lanes", 10))
        self._serial_config = serial_from(
            9600, str(cfg.get("serial_format", "7E1")), "7E1"
        )
        self._lane_zero = str(cfg.get("lane_zero", "10"))
        self._hold = float(cfg.get("osm6_split_hold", "8") or 8)
        self.first_lane = first_lane_of(cfg)

    def lanes_to_start(self) -> list[int]:
        """The start lists' lanes; failing those, the lanes the console marks used."""
        if getattr(self, "_heat_lanes", frozenset()) or not self._dd_lanes:
            return super().lanes_to_start()
        return [n for n in range(1, self.num_lanes + 1) if n in self._dd_lanes]

    def _read_dd(self, dd: list[int]) -> None:
        """Keep the lanes DD marks used. A mask out of range or empty is no news."""
        if len(dd) != 2 or not all(0x20 <= b <= 0x3F for b in dd):
            return
        lanes = {
            lane_digit_row(c, self.first_lane, self._lane_zero == "10")
            for b, digits in zip(dd, _DD_LANES, strict=True)
            for bit, c in zip(range(4, -1, -1), digits, strict=True)
            if b >> bit & 1
        } - {0}
        if lanes:
            self._dd_lanes = frozenset(lanes)

    def set_seed_times(self, times: dict) -> None:
        self.lane_seed_times = dict(times)

    def carry_over(self, prev: ConsoleDecoder) -> None:
        """Take the race over too. A save mid-race (a new split hold, say) rebuilds
        the decoder, and an OSM6 console never repeats a start or a touch, nor sends
        a clock: a blank decoder would stop the clock, leave every split showing and
        let no finish stop its lane. Not from a decoder on another clock, a replay's
        (`ConsoleDecoder.clock`): that race is the recording's.
        """
        super().carry_over(prev)
        if not isinstance(prev, QuantumDecoder) or prev.clock is not self.clock:
            return
        self.lane_times = dict(prev.lane_times)
        self.lane_places = dict(prev.lane_places)
        self.lane_running = dict(prev.lane_running)
        self.lane_splits = dict(prev.lane_splits)
        self._race_active = prev._race_active
        self._started_at = prev._started_at
        self._clock_sent = prev._clock_sent
        self._racing = set(prev._racing)
        self._held = dict(prev._held)
        self._at_split = set(prev._at_split)
        self._dd_lanes = prev._dd_lanes
        self._pending_pt1 = prev._pending_pt1

    def get_lane_time(self, lane_idx: int) -> str:
        return self.lane_times.get(lane_idx, "")

    def get_lane_place(self, lane_idx: int) -> str:
        return self.lane_places.get(lane_idx, " ")

    def adjust_splits(self, lane: int, delta: int) -> int:
        """Hand correction to a lap this console reports itself.

        Worth having even though the count is native: a console started on the wrong
        length, or a heat joined late, leaves every lane off by the same amount, and
        the operator has no other way to say so. The next split message overwrites
        this with the console's own number, which is the right outcome — the console
        is the authority whenever it speaks.
        """
        val = max(0, self.lane_splits.get(lane, 0) + delta)
        self.lane_splits[lane] = val
        return val

    def reset_lanes(self) -> dict:
        updates: dict = {}
        for i in range(1, self.num_lanes + 1):
            self.lane_times[i] = ""
            self.lane_places[i] = " "
            self.lane_running[i] = False
            self.lane_splits[i] = 0
            updates[f"lane_time{i}"] = ""
            updates[f"lane_place{i}"] = " "
            updates[f"lane_running{i}"] = False
            updates[f"lane_delta{i}"] = ""
            updates[f"lane_splits{i}"] = 0
        for lane in self._at_split:
            updates[f"lane_at_split{lane}"] = False
        self._at_split.clear()
        self._held.clear()
        self._racing.clear()
        self.lane_seed_times.clear()
        self._race_active = False
        self._started_at = None
        return updates

    def lane_at_split(self, lane: int) -> bool:
        return lane in self._at_split

    def race_finished(self) -> bool:
        # A lane on its split is still swimming, whatever its place says.
        if self._held or self._at_split:
            return False
        any_placed = False
        for i in range(1, self.num_lanes + 1):
            if self.lane_running.get(i):
                return False
            if self.lane_times.get(i):
                if self.lane_places.get(i, " ") == " ":
                    return False
                any_placed = True
        return any_placed

    def tick(self) -> dict:
        """Take splits whose hold is over off the board, and send the race clock."""
        updates: dict = {}
        self._release_holds(updates)
        self._send_clock(updates)
        return updates

    def feed(self, packet: list[int]) -> dict:
        """Decode one OSM6 frame. pt1 is buffered until pt2 arrives."""
        if packet == _ALIVE:
            return {}

        # A frame ends at its EOT, not at the next SOH the worker splits on: cut
        # anything after it rather than dropping the frame over trailing bytes.
        if _EOT in packet:
            packet = packet[: packet.index(_EOT) + 1]
        if len(packet) < 5 or packet[:3] != _PREFIX or packet[-1] != _EOT:
            return {}

        payload = packet[3:-1]  # strip SOH STX HOME … EOT

        if payload and payload[0] == _LF:
            # pt2: combine with buffered pt1
            if self._pending_pt1 is None:
                return {}
            pt1, self._pending_pt1 = self._pending_pt1, None
            # A hold that ran out since the last idle turn ends first: the pair may
            # be that lane's next touch.
            updates: dict = {}
            self._release_holds(updates)
            updates.update(self._process_pair(pt1, payload))
            self._send_clock(updates)
            return updates

        # pt1: buffer it, wait for pt2
        self._pending_pt1 = payload
        return {}

    def _process_pair(self, pt1: list[int], pt2: list[int]) -> dict:
        updates: dict = {}
        try:
            A = chr(pt1[0])
            B = chr(pt1[1])
            FFF = bytes(pt1[7:10]).decode("ascii")
            GG = bytes(pt1[10:12]).decode("ascii")
            HH = bytes(pt1[14:16]).decode("ascii")

            J = chr(pt2[1])
            KK = bytes(pt2[2:4]).decode("ascii")
            time_str = bytes(pt2[5:16]).decode("ascii")
        except (IndexError, ValueError, UnicodeDecodeError):
            return {}

        self._read_dd(pt1[3:5])
        heat = _heat_of(FFF, GG)

        if A == "0":
            # Ready at start — new heat announced
            if heat is None:
                return updates
            if heat != self.last_event_sent:
                self._announce(heat, updates)
            elif self._race_active or any(self.lane_times.values()):
                # The same heat readied again: a re-swim. Clear the lanes so the
                # next start is seen, but keep the seeds — no event_changed
                # follows to load them a second time.
                seeds = dict(self.lane_seed_times)
                updates.update(self.reset_lanes())
                self.lane_seed_times = seeds

        elif A == "2":
            # Every message names its heat. The start is the heat in the water, so
            # it is believed over an announcement that never came: the server came
            # up, or the console was switched, after the heat was readied — or a
            # replay opens on the start. A touch is believed only when no heat is
            # known at all, as a time corrected later may name the heat before.
            if (
                heat is not None
                and heat != self.last_event_sent
                and (B == "S" or self.last_event_sent == (0, 0))
            ):
                self._announce(heat, updates)
            if B == "S":
                self._start(updates)
            elif B in ("I", "A", "B"):
                # Intermediate split (I), finish (A), or finish on the backup buttons
                # alone (B) — a finish all the same, or the lane would run forever.
                self._touch(B, J, KK, HH, time_str, updates)

        elif A == "1":
            # Official end of heat
            self._race_active = False

        return updates

    def _announce(self, heat: tuple[int, int], updates: dict) -> None:
        """A new heat: its lanes cleared, and `event_changed` for names and seeds.

        The app layer reads this heat's lanes from the start lists as soon as this
        returns. The last heat's go now, so that a start in the same pair — a heat
        recognised by its start — counts the lanes the console marks used instead.
        """
        self.last_event_sent = heat
        self.set_heat_lanes(())
        updates["current_event"] = str(heat[0])
        updates["current_heat"] = str(heat[1])
        updates.update(self.reset_lanes())
        updates["event_changed"] = heat

    def _start(self, updates: dict) -> None:
        """The start: the race clock runs from now, and the heat's lanes with it."""
        if self._race_active:
            return
        self._race_active = True
        self._started_at = self.clock()
        self._clock_sent = -1
        # Only lanes with a swimmer: an empty one never touches, and would
        # hold race_finished() False for good — see set_heat_lanes.
        for i in self.lanes_to_start():
            if not self.lane_times.get(i):
                self._racing.add(i)
                self.lane_running[i] = True
                updates[f"lane_running{i}"] = True
        updates["dismiss_overlay"] = True

    def _touch(
        self, kind: str, lane_c: str, lap_s: str, rank_s: str, time_s: str, updates
    ) -> None:
        try:
            lane = lane_digit_row(lane_c, self.first_lane, self._lane_zero == "10")
            lap = int(lap_s) if lap_s.strip() else 0
            rank = int(rank_s.strip()) if rank_s.strip() else 0
        except ValueError:
            return
        if lane < 1 or lane > self.num_lanes:
            return
        t = _parse_time(time_s)
        if kind != "I":
            self._finish(lane, t, lap, rank, updates)
        elif t:
            self._split(lane, t, lap, rank, updates)

    def _split(self, lane: int, t: str, lap: int, rank: int, updates: dict) -> None:
        """A touch mid-race: the lane stops on its time and place for the hold.

        The place is the order at that wall, and the boards are told so
        (`lane_at_split`): it must neither finish the heat nor earn a delta.
        """
        place = str(rank) if rank > 0 else " "
        self.lane_times[lane] = t
        self.lane_places[lane] = place
        updates[f"lane_time{lane}"] = t
        updates[f"lane_place{lane}"] = place
        self._mark_split(lane, rank > 0, updates)
        if lap:
            self.lane_splits[lane] = lap
            updates[f"lane_splits{lane}"] = lap
        self._held[lane] = self.clock() + self._hold
        if self.lane_running.get(lane):
            self.lane_running[lane] = False
            updates[f"lane_running{lane}"] = False

    def _finish(self, lane: int, t: str, lap: int, rank: int, updates: dict) -> None:
        """The lane's last touch: its time and place are the result."""
        on_split = self._held.pop(lane, None) is not None
        self._mark_split(lane, False, updates)
        self._racing.discard(lane)
        if t:
            place = str(rank) if rank > 0 else " "
            self.lane_times[lane] = t
            self.lane_places[lane] = place
            updates[f"lane_time{lane}"] = t
            updates[f"lane_place{lane}"] = place
            if lap:
                self.lane_splits[lane] = lap
                updates[f"lane_splits{lane}"] = lap
        elif on_split:
            # A finish with no time (DNF, DQ): the split on the board is no result.
            self.lane_times[lane] = ""
            self.lane_places[lane] = " "
            updates[f"lane_time{lane}"] = ""
            updates[f"lane_place{lane}"] = " "
        if self.lane_running.get(lane):
            # With or without a time, the lane has stopped.
            self.lane_running[lane] = False
            updates[f"lane_running{lane}"] = False

    def _mark_split(self, lane: int, at_split: bool, updates: dict) -> None:
        """Say `lane_at_split<i>` when it changes: the boards' "heat over" counts
        a placed lane as finished, and this place is not a finish."""
        if at_split == (lane in self._at_split):
            return
        if at_split:
            self._at_split.add(lane)
        else:
            self._at_split.discard(lane)
        updates[f"lane_at_split{lane}"] = at_split

    def _release_holds(self, updates: dict) -> None:
        """Take each split whose hold is over off its lane, and put a swimmer still
        racing back on the clock — the pool's own board does it on a timer, and
        the console says nothing when it does."""
        if not self._held:
            return
        now = self.clock()
        for lane, until in list(self._held.items()):
            if now < until:
                continue
            del self._held[lane]
            self._mark_split(lane, False, updates)
            self.lane_times[lane] = ""
            self.lane_places[lane] = " "
            updates[f"lane_time{lane}"] = ""
            updates[f"lane_place{lane}"] = " "
            if self._race_active and lane in self._racing:
                self.lane_running[lane] = True
                updates[f"lane_running{lane}"] = True

    def _send_clock(self, updates: dict) -> None:
        """The race clock, on each new tenth while a swimmer is still in.

        Also in any frame that starts or stops a lane, whatever the tenth: the
        cloud forwards the clock a frame carries with a lane's running flag, and
        throttles it otherwise (docs/api.md §5.1).
        """
        if self._started_at is None or not (self._race_active and self._racing):
            return
        elapsed = max(0, int((self.clock() - self._started_at) * 100))
        tenth = elapsed - elapsed % _CLOCK_STEP
        moved = any(k.startswith("lane_running") for k in updates)
        if tenth != self._clock_sent or moved:
            self._clock_sent = tenth
            updates["running_time"] = _clock_text(tenth)
