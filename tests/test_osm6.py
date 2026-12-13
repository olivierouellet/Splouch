"""OSM6 (Quantum, ARES 21 GP port): the race clock and the split hold.

OSM6 tells of events only — the heat readied, the start, each touch — and streams no
clock. Two recordings off an ARES 21's GP port showed what that cost the board: no
race clock anywhere, and a split left on its lane until that lane's next touch,
where the pool's own board takes it off after about eight seconds and runs the
lane's chrono again. The place at each wall read as a finish too, and earned the
lane a delta against its seed at every split.

So the decoder keeps the time itself, here on a clock the tests move by hand. The
frames are laid out byte for byte as in those recordings: a 100 m, event 9 heat 14,
in a ten-lane pool.
"""

import pytest

import bus
import relay
import state
import worker
from console_decoders import make_decoder, option_specs
from console_decoders.quantum import QuantumDecoder

_SOH, _STX, _EOT, _HOME = 0x01, 0x02, 0x04, 0x08


def _pair(a, b=" ", lane=" ", lap="", rank="", time="", heat=(9, 14), used="??"):
    """One OSM6 message, pt1 then pt2, laid out as the ARES 21 sent it.

    `0` readies a heat, `2S` is the start, `2I` a split and `2A` a finish, with the
    lane digit, the lengths swum, the place and the time. `used` is the console's
    mask of the lanes in use (DD); ` 2` after it, the 100 m.
    """
    event, heat_no = heat
    pt1 = f"{a}{b} {used} 2{event:03d}{heat_no:02d}  {rank:>2}".encode()
    pt2 = f"\n{lane}{lap:>2}\x02{time:>11} ".encode()
    return [[_SOH, _STX, _HOME, *pt1, _EOT], [_SOH, _STX, _HOME, *pt2, _EOT]]


def _feed(d, *pairs) -> dict:
    updates: dict = {}
    for pair in pairs:
        for frame in pair:
            updates.update(d.feed(frame))
    return updates


class _Clock:
    """The decoder's clock, moved by hand, on values a float holds exactly."""

    def __init__(self) -> None:
        self.t = 512.0

    def __call__(self) -> float:
        return self.t


# The time a start carries is the console's own running clock, not a race time.
_START = _pair("2", "S", time="01.33:04.43")


def _racing(lanes=(4, 5), **cfg) -> tuple[QuantumDecoder, _Clock]:
    """A decoder just past the start of a heat swum in *lanes*, and its clock."""
    clock = _Clock()
    d = QuantumDecoder({"num_lanes": 10, **cfg})
    d.clock = clock
    _feed(d, _pair("0"))
    d.set_heat_lanes(lanes)  # the app layer, on the heat's `event_changed`
    _feed(d, _START)
    return d, clock


# ── The race clock ─────────────────────────────────────────────────────────────


def test_the_start_starts_the_clock_and_each_tenth_is_sent():
    clock = _Clock()
    d = QuantumDecoder({"num_lanes": 10})
    d.clock = clock
    _feed(d, _pair("0"))
    assert d.tick() == {}, "readied is not started"
    started = _feed(d, _START)
    assert started["running_time"] == "0.00"
    clock.t += 0.0625
    assert d.tick() == {}, "the same tenth again"
    clock.t = 512.25
    assert d.tick() == {"running_time": "0.20"}
    clock.t = 512.0 + 65.5
    assert d.tick() == {"running_time": "1:05.50"}


def test_the_clock_runs_until_the_last_swimmer_is_in():
    """The pool's own board stops its clock on the winner's touch. Here it runs on
    for whoever is still swimming, and stops with the last of them."""
    d, clock = _racing((4, 5))
    clock.t += 78.75
    first = _feed(d, _pair("2", "A", "5", "4", "1", "1:18.69"))
    assert (first["lane_time5"], first["lane_place5"]) == ("1:18.69", "1")
    assert first["running_time"] == "1:18.70"
    clock.t += 0.5
    assert d.tick() == {"running_time": "1:19.20"}
    last = _feed(d, _pair("2", "A", "4", "4", "2", "1:19.42"))
    assert last["lane_running4"] is False
    assert "running_time" not in last
    clock.t += 5
    assert d.tick() == {}
    assert d.race_finished()


# ── Splits ─────────────────────────────────────────────────────────────────────


def test_a_split_stays_on_its_lane_for_the_hold_then_the_lane_runs_on():
    d, clock = _racing((4, 5))
    clock.t += 29.75
    split = _feed(d, _pair("2", "I", "4", "2", "1", "29.63"))
    assert (split["lane_time4"], split["lane_place4"]) == ("29.63", "1")
    assert split["lane_splits4"] == 2
    assert split["lane_running4"] is False
    assert split["lane_at_split4"] is True
    assert d.lane_at_split(4)

    clock.t += 7.9375
    assert set(d.tick()) <= {"running_time"}, "still inside the hold"
    clock.t += 0.0625  # eight seconds after the touch
    off = d.tick()
    assert (off["lane_time4"], off["lane_place4"]) == ("", " ")
    assert off["lane_at_split4"] is False
    assert off["lane_running4"] is True
    # The cloud forwards the clock in a frame that moves a lane, and throttles the
    # rest: this one carries it, so a phone's lane picks up the right time.
    assert "running_time" in off
    assert not d.lane_at_split(4)


@pytest.mark.parametrize("console", ["ares21_gp_osm6", "quantum_osm6"])
def test_the_hold_is_the_operators_choice(console):
    assert {o.key: v for o, v in option_specs(console)}["osm6_split_hold"] == "8"
    settings = {
        "num_lanes": 10,
        "console_options": {console: {"osm6_split_hold": "5"}},
    }
    d = make_decoder(console, settings)
    assert isinstance(d, QuantumDecoder)
    clock = _Clock()
    d.clock = clock
    _feed(d, _pair("0"), _START, _pair("2", "I", "4", "2", "1", "29.63"))
    clock.t += 4.9375
    assert "lane_time4" not in d.tick()
    clock.t += 0.0625
    assert d.tick()["lane_time4"] == ""


def test_a_finish_inside_the_hold_is_the_result_and_stays():
    """A long hold can still show a lane's split when it finishes. The finish
    replaces it as a result: off its split, and not cleared when the hold ends."""
    d, clock = _racing((4, 5), osm6_split_hold="15")
    clock.t += 14.25
    _feed(d, _pair("2", "I", "4", "1", "1", "14.20"))
    clock.t += 14.5
    done = _feed(d, _pair("2", "A", "4", "2", "1", "28.66"))
    assert (done["lane_time4"], done["lane_place4"]) == ("28.66", "1")
    assert done["lane_splits4"] == 2
    assert done["lane_at_split4"] is False
    clock.t += 15
    assert "lane_time4" not in d.tick()


def test_no_heat_is_over_while_its_lanes_rest_on_placed_splits():
    """Every lane stopped and placed is how a finished heat looks, and how one looks
    with every swimmer at the 50 m wall: it published the results halfway."""
    d, clock = _racing((4, 5))
    clock.t += 30
    _feed(
        d,
        _pair("2", "I", "4", "2", "1", "29.63"),
        _pair("2", "I", "5", "2", "2", "29.91"),
    )
    assert not d.race_finished()
    clock.t += 8
    d.tick()
    assert not d.race_finished()
    _feed(
        d,
        _pair("2", "A", "4", "4", "1", "1:18.69"),
        _pair("2", "A", "5", "4", "2", "1:19.42"),
    )
    assert d.race_finished()


def test_a_finish_without_a_time_takes_the_split_off_the_board():
    """A lane disqualified or abandoned: the console ends it with no time. The
    split still showing is not its result, and the lane is not put back to run."""
    d, clock = _racing((4, 5))
    clock.t += 30
    _feed(d, _pair("2", "I", "4", "2", "1", "29.63"))
    gone = _feed(d, _pair("2", "A", "4", "4", "", ""))
    assert (gone["lane_time4"], gone["lane_place4"]) == ("", " ")
    assert gone["lane_at_split4"] is False
    clock.t += 8
    assert "lane_running4" not in d.tick()


def test_a_reset_stops_the_clock_and_drops_the_holds():
    d, clock = _racing((4, 5))
    clock.t += 30
    _feed(d, _pair("2", "I", "4", "2", "1", "29.63"))
    cleared = d.reset_lanes()
    assert cleared["lane_at_split4"] is False
    clock.t += 8
    assert d.tick() == {}


# ── Which heat ─────────────────────────────────────────────────────────────────


def test_a_heat_is_recognised_by_its_start():
    """The heat readied before the server was listening, or a replay that opens on
    the start, as one of the recordings does: the start names the heat. The last
    heat's start list goes, so the lanes the console marks used are the ones started
    (`!0`: lane digits 4 and 5)."""
    d = QuantumDecoder({"num_lanes": 10})
    _feed(d, _pair("0", heat=(3, 2)))
    d.set_heat_lanes({1, 2})  # heat 3/2's start list
    started = _feed(d, _pair("2", "S", time="01.33:04.43", used="!0"))
    assert (started["current_event"], started["current_heat"]) == ("9", "14")
    assert started["event_changed"] == (9, 14)
    assert {n for n in range(1, 11) if started.get(f"lane_running{n}")} == {4, 5}


def test_a_touch_names_the_heat_only_when_none_is_known():
    """Joined mid-race, the first touch is the only word of the heat. Once one is
    known, a touch never moves the board: a time corrected after the next heat was
    readied can name the heat before."""
    d = QuantumDecoder({"num_lanes": 10})
    joined = _feed(d, _pair("2", "I", "4", "2", "1", "29.63"))
    assert joined["event_changed"] == (9, 14)
    assert joined["lane_time4"] == "29.63"

    d, _ = _racing((4, 5))
    late = _feed(d, _pair("2", "A", "4", "4", "3", "1:21.07", heat=(9, 13)))
    assert "event_changed" not in late
    assert d.last_event_sent == (9, 14)


# ── A save mid-race ────────────────────────────────────────────────────────────


def test_a_save_mid_race_keeps_the_race():
    """Settings → Timing saved mid-race (a new split hold, say) builds a new
    decoder, and an OSM6 console never repeats a start or a touch: the new one takes
    the race over. The clock runs on, a split still showing comes off when its own
    hold ends, and a finish stops its lane."""
    old, clock = _racing((4, 5))
    clock.t += 29.75
    _feed(old, _pair("2", "I", "4", "2", "1", "29.63"))
    new = QuantumDecoder({"num_lanes": 10, "osm6_split_hold": "5"})
    new.clock = clock  # the same clock: a save on a live wire
    new.carry_over(old)
    assert new.last_event_sent == (9, 14)
    clock.t += 0.25
    assert new.tick() == {"running_time": "30.00"}
    clock.t += 7.75  # eight seconds after the touch, the hold it was given
    off = new.tick()
    assert (off["lane_time4"], off["lane_running4"]) == ("", True)
    done = _feed(new, _pair("2", "A", "5", "4", "1", "1:18.69"))
    assert done["lane_running5"] is False
    assert not new.race_finished(), "lane 4 is still swimming"


def test_a_save_during_a_replay_leaves_the_recordings_race_behind():
    """A replay lends the decoder its own clock (`ConsoleDecoder.clock`). A save
    then builds a decoder on the wall's, which must not run the recording's race."""
    replayed, _ = _racing((4, 5))
    new = QuantumDecoder({"num_lanes": 10})
    new.carry_over(replayed)
    assert new.last_event_sent == (9, 14), "the heat stays, as for any console"
    assert new.tick() == {}
    assert not any(new.lane_running.values())


# ── Through the worker ─────────────────────────────────────────────────────────


class _WallClock:
    """`time` for the worker: it moves only when the worker sleeps."""

    def __init__(self) -> None:
        self.t = 0.0

    def time(self) -> float:
        return self.t

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += max(seconds, 0.0)


@pytest.fixture
def idle(monkeypatch):
    """The worker on a `_WallClock`, as worker generation 1, with no commands."""
    clock = _WallClock()
    monkeypatch.setattr(worker, "time", clock)
    monkeypatch.setattr(worker, "_drain_cmds", lambda: None)
    monkeypatch.setattr(state, "_worker_gen", 1, raising=False)
    return clock


def test_a_replay_gives_the_decoder_its_idle_turns(idle, monkeypatch):
    """Every 10 ms of a gap, as a quiet wire does live. A replay used to sleep each
    gap in one piece, and an OSM6 decoder's clock stood still until the next touch."""
    ticks = []
    monkeypatch.setattr(worker, "_tick", lambda: ticks.append(idle.t))
    worker._replay_wait(0.5, idle.monotonic, 1)
    assert idle.t == pytest.approx(0.5)
    assert 50 <= len(ticks) <= 52


def test_a_superseded_replay_stops_waiting(idle, monkeypatch):
    def tick():
        if idle.t >= 1.0:
            state._worker_gen = 2  # the operator stopped it, or started another

    monkeypatch.setattr(worker, "_tick", tick)
    worker._replay_wait(3600, idle.monotonic, 1)
    assert idle.t == pytest.approx(1.0, abs=0.02)


def test_a_clock_that_stands_still_cannot_hold_a_replay(idle, monkeypatch):
    ticks = []
    monkeypatch.setattr(worker, "_tick", lambda: ticks.append(idle.t))
    monkeypatch.setattr(idle, "sleep", lambda seconds: None)
    worker._replay_wait(0.5, idle.monotonic, 1)
    assert 0 < len(ticks) <= worker._STALLED_STEPS


def test_the_recordings_clock_keeps_the_replay_speed_and_never_jumps(idle, monkeypatch):
    """At 10x ten seconds of the recording pass in each second, and a new speed
    carries on from where the recording is: the old player's clock jumped."""
    monkeypatch.setattr(state, "in_speed", 10.0, raising=False)
    clock = worker._ReplayClock(1000.0)
    idle.t += 0.5
    assert clock() == pytest.approx(1005.0)
    state.in_speed = 1.0
    assert clock() == pytest.approx(1005.0)
    idle.t += 2.0
    assert clock() == pytest.approx(1007.0)


def test_a_gap_is_waited_out_at_the_speed_of_the_moment(idle, monkeypatch):
    """Thirty seconds of recording at 10x, slowed to 1x a second in: ten seconds
    went by at 10x, the other twenty take twenty, give or take the 10 ms step in
    which the new speed is noticed. The old player waited the gap's length in wall
    seconds whatever the speed: at 10x the first gap played at 1x, then everything
    after it at once."""

    def tick():
        if idle.t >= 1.0:
            state.in_speed = 1.0

    monkeypatch.setattr(worker, "_tick", tick)
    monkeypatch.setattr(state, "in_speed", 10.0, raising=False)
    worker._replay_wait(30.0, worker._ReplayClock(0.0), 1)
    assert idle.t == pytest.approx(21.0, abs=0.1)


def _serial(pairs) -> str:
    """A `.serial` recording: one frame a line, stamped, pt2 70 ms after its pt1."""
    lines = []
    for at, pair in pairs:
        for k, frame in enumerate(pair):
            hexed = " ".join(f"{b:02X}" for b in frame)
            lines.append(f"[{1797084635 + at + 0.07 * k:.6f}] {hexed}")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("speed", [1.0, 10.0])
def test_a_replayed_heat_shows_the_clock_the_split_hold_and_the_deltas(
    idle, monkeypatch, tmp_path, speed
):
    """The whole path a recording takes in the Test tab, on lanes 4 and 5, each
    seeded 1:20.00 in the meet file. At 10x it plays in a tenth of the time, and
    the chrono and the hold read as at 1x: both run on the recording's time."""
    frames = []
    finished_at = []
    monkeypatch.setattr(
        bus,
        "emit",
        lambda ch, ev, d=None: (
            frames.append((idle.t, d)) if ev == "update_scoreboard" else None
        ),
    )
    monkeypatch.setattr(bus, "run_bg", lambda fn, *a, **k: finished_at.append(idle.t))
    monkeypatch.setattr(relay, "relay_emit", lambda ev, d=None: None)
    monkeypatch.setattr(
        worker,
        "board_lane_parts",
        lambda ev, ht, row: ("Swimmer", "Club", "") if row in (4, 5) else ("", "", ""),
    )
    monkeypatch.setattr(
        worker,
        "get_lane_seed_time",
        lambda ev, ht, lane: "1:20.00" if lane in (4, 5) else "",
    )
    monkeypatch.setitem(state.settings, "num_lanes", 10)
    monkeypatch.setitem(state.settings, "first_lane", 1)
    for name, value in [
        ("meet", state._Meet()),
        ("board", {}),
        ("update", {}),
        ("in_speed", speed),
        ("_running_lanes", set()),
        ("_results_prev_race_finished", False),
        ("_last_results_snapshot", {}),
        ("_finish_timer_gen", 0),
        ("_awaiting_validation", False),
        ("_last_packet_at", 0.0),
    ]:
        monkeypatch.setattr(state, name, value, raising=False)
    decoder = make_decoder("ares21_gp_osm6", state.settings)
    assert isinstance(decoder, QuantumDecoder)
    monkeypatch.setattr(state, "_decoder", decoder, raising=False)

    session = tmp_path / "osm6.serial"
    session.write_text(
        _serial(
            [
                (0.0, _pair("0")),
                (5.0, _START),
                (34.7, _pair("2", "I", "4", "2", "1", "29.63")),
                (35.0, _pair("2", "I", "5", "2", "2", "29.91")),
                (83.7, _pair("2", "A", "5", "4", "1", "1:18.69")),
                (84.4, _pair("2", "A", "4", "4", "2", "1:19.42")),
            ]
        )
    )
    worker._play_recording(str(session), 1)
    assert "clock" not in vars(decoder), "the decoder kept the recording's clock"

    def first(predicate, after=-1.0):
        return next((t, f) for t, f in frames if t > after and predicate(f))

    started, _ = first(lambda f: f.get("running_time") == "0.00")
    # The clock between packets: the board's, at the start's tenths.
    ten, _ = first(lambda f: f.get("running_time") == "10.00")
    assert ten - started == pytest.approx(10.0 / speed, abs=0.02)

    split_at, split = first(lambda f: f.get("lane_time4") == "29.63")
    assert split["lane_at_split4"] is True
    assert "lane_delta4" not in split, "a split is no result to measure"
    # The chrono at the touch: the recording's 29.7 s since the start, at any speed.
    assert float(split["running_time"]) == pytest.approx(29.7, abs=0.1)
    back_at, back = first(lambda f: "lane_running4" in f, after=split_at)
    assert back_at - split_at == pytest.approx(8.0 / speed, abs=0.02)
    assert (back["lane_time4"], back["lane_running4"]) == ("", True)
    assert back["lane_at_split4"] is False

    _, win = first(lambda f: f.get("lane_time5") == "1:18.69")
    assert win["lane_delta_seconds5"] == -1.31
    assert win["lane_delta_better5"] is True
    last_at, last = first(lambda f: f.get("lane_time4") == "1:19.42")
    assert last_at == pytest.approx(84.47 / speed, abs=0.02)
    assert last["lane_delta_seconds4"] == -0.58
    assert not [t for t, f in frames if t > last_at and "running_time" in f]
    # The heat is over once, at its last touch: not with both lanes at the wall.
    assert finished_at == [last_at]
