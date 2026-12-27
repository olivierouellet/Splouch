# Development

## Setup

```bash
uv sync
(cd server && uv run python app.py)      # or: cd server && uv run uvicorn app:app --port 5000
uv run --with pytest pytest tests/
```

The server runs from `server/` (its working directory), so its flat modules import each
other by bare name. `static/` and `locales/` live in the sibling `shared/` dir (shared
with the cloud relay); `themes/` and bundled `console_recordings/` stay under `server/`
(what is in them, and how `.serial` and `.raw` differ: [`server/console_recordings/README.md`](../server/console_recordings/README.md)).

Three of those modules have one direction of travel between them, and
`tests/test_module_boundaries.py` fails if that is ever reversed:

| Module | Holds | Imports |
| --- | --- | --- |
| [`paths.py`](../server/paths.py) | where files live; creates the data dir on import | nothing of ours |
| [`i18n.py`](../server/i18n.py) | languages, labels, themes, event names — anything answerable from a language code alone | `paths` |
| [`state.py`](../server/state.py) | this server's runtime: settings, the loaded meet, the decoder, the worker's flags | both |

`state` re-exports what it no longer defines, so `state.MEET_FOLDER` and
`state.load_locale()` keep working from anywhere. Two consequences worth knowing:
a test redirecting a directory must patch the module that *reads* it (`paths`,
not `state`), and `i18n` deliberately reads no settings — every function there
takes a language code, and `state` holds the wrappers that fill it in from the
meet. That is what would let `i18n` move to `shared/` and end the cloud relay's
duplicate copy (see [`docs/architecture/cloud-parity.md`](architecture/cloud-parity.md)).

## Testing with a live console

Upload a recorded `.serial` or `.raw` session via the **Test** tab in the admin UI to replay timing data without a live console. To make one, see [Recording a session](admin.md#recording-a-session).

## Testing with swimmer names

A sample Lenex file with fictional swimmers is included at `tests/fixtures/splash.lxf`. Copy it to `~/SplouchData/meet/` and click **Reload Names** in Meet Setup:

```bash
cp tests/fixtures/splash.lxf ~/SplouchData/meet/
```

---

## Data flow

```text
Timing console
  │  Serial connection
  ▼
Pi #1 /dev/ttyUSB0
  │  server/console_decoders/ — parses raw bytes into lane/place/time events
  │
  ├── bus.py (plain-WebSocket message bus)
  │     emit → /scoreboard channel → all connected browsers
  │     emit → /results channel    → results pages
  │
  ├── meet_data.py
  │     Lenex / Hy-Tek lookup → swimmer name + club per lane
  │
  └── relay.py (optional)
        outbound WebSocket to cloud server
        forwards update_scoreboard, results_snapshot, next_heats, schedule_snapshot
```

## Adding a console decoder

### Built-in decoder (committed to the repo)

1. Create `server/console_decoders/<name>.py` implementing the `ConsoleDecoder` interface from `server/console_decoders/base.py`.
2. Add a `<name>_serial.md` protocol reference alongside it.
3. Register the decoder in `server/console_decoders/__init__.py`: add the class to `DECODERS` (one key per wire protocol) and one `ConsoleEntry` to `CONSOLES` per console **output** that speaks it.

Settings → Timing is two menus: the console model, then which of its outputs is wired. Entries with the same `model` string share the first menu; `output` is the second (`""` for a console with one way out). Several entries can point at one decoder — an OmniSport's J5 RTD output and an ARES's Venus ERTD output are both Daktronics RTD — and differ by:

| field | meaning |
| --- | --- |
| `preset` | Fixed configuration this output implies, merged into the decoder's `cfg` (e.g. `{"rtd_line_base": 200}` for an OmniSport with Results set to OMNI6000). |
| `options` | The decoder's `DecoderOption`s this console's menu shows, `{key: default}` (`None` keeps the decoder's default). |

**Decoder options.** When the evidence does not settle part of a protocol — a field's position, a serial format, line order — the decoder declares a `DecoderOption` in its class attribute `OPTIONS` and reads the value from `cfg[key]` in `configure()`. Settings → Timing shows a console's exposed options only while it is selected, and saves each console's choices apart in `settings["console_options"][console_key]`, so switching consoles carries nothing across. `make_decoder` and `decoder_config` merge settings, preset and option values.

### Local-only decoder (not committed — e.g. for proprietary protocols)

Place a `.py` file in `~/SplouchData/console_decoders/`. It is loaded automatically at startup and whenever the Settings page is opened, without restarting the service.

The file must define `CONSOLE_OPTIONS` and `DECODERS` at module level:

```python
from console_decoders.base import ConsoleDecoder, SerialConfig


class MyDecoder(ConsoleDecoder):
    def __init__(self, cfg):
        # Declared on ConsoleDecoder, but giving them values is __init__'s job:
        # send_event_info, _build_results_snapshot and _add_lane_deltas read them
        # straight off state._decoder. (0, 0) is the "nothing announced yet"
        # sentinel.
        self.last_event_sent = (0, 0)
        self.lane_seed_times = {}
        self.configure(cfg)

    @property
    def serial_config(self):
        return SerialConfig(baud=9600, bytesize=8, parity="N", stopbits=1)

    def is_packet_start(self, byte, buffer):
        return byte == 0x02  # STX starts a new frame

    def feed(self, packet):
        # Parse packet bytes, return update dict
        # Keys: current_event, current_heat, lane_time{n}, lane_place{n}, etc.
        return {}

    def reset_lanes(self):
        return {}

    def race_finished(self):
        return False

    def set_seed_times(self, times):
        pass

    def configure(self, cfg):
        pass

    def get_lane_time(self, lane):
        return ""

    def get_lane_place(self, lane):
        return ""


# Both of these must be present for the decoder to be registered.
CONSOLE_OPTIONS = [
    # (settings_key, dropdown_label, decoder_key)
    ("my_console", "My Console (Manufacturer)", "my_console"),
]
DECODERS = {
    "my_console": MyDecoder,
}
```

Optional members change how the app treats the decoder:

| member | default | meaning |
| --- | --- | --- |
| `requires_serial` | `True` | A **plain class attribute**, not a property — Settings → Timing reads it off the class before any decoder has been built. Set it `False` and no port is opened: the worker runs `_run_manual` instead, which only drains the command queue, and the Timing pane drops its port picker, Connection badge and Serial Monitor. See `console_decoders/manual.py`. |
| `transport` | `"serial"` | `"tcp"` for a console served over the network: the worker connects to `tcp_endpoint` (host, port) instead of opening a serial port, and the Timing pane shows a host field (`console_host`). Same packet pipeline, `post_open_bytes` included. See `console_decoders/dolphin.py`. `"udp"` for a console that broadcasts: the worker listens on `udp_port` and decodes each datagram (OmniSport Ethernet RTD). A `ConsoleEntry` can preset it (`preset={"transport": "udp"}`) when one decoder serves both a serial and a network output. |
| `tick()` | `{}` | Called on the worker thread whenever no byte is waiting; returns an update dict like `feed`. For state that changes with time rather than packets. |
| `clock` | `time.monotonic` | Where a decoder that keeps time (a race clock, a hold) reads it: `self.clock()`. A replay in the Test tab sets the recording's own time here while it plays, so those timers keep the replay's speed. The OSM6, Gen7 and Dolphin decoders read it. |
| `carry_over(prev)` | the heat, its seeds and its lanes | Called on the new decoder when saving Settings → Timing rebuilds it (another console, port or option), with the one it replaces: take over whatever no console would send again. The OSM6 decoder takes its race over too, as it never repeats a start or a touch. |
| `is_live` | `None` | Whether the link is up, when packet arrival is the wrong measure. `None` means "ask the packet clock" (`docs/api.md` §2.1) and is right for any console on a wire. |

A plugin entry becomes a console model with a single output. The decoder appears in **Settings → Timing → Timing Equipment** immediately after saving or reopening the page. Keys already registered by the built-in decoders are silently skipped, so naming collisions are harmless.

---

## Bundled assets

All frontend assets are served locally — no internet is required at the pool. The realtime client (`shared/static/js/ws.js`) ships with the repo; xterm.js is downloaded during `install.sh`.

| Asset | Licence |
| --- | --- |
| Overpass Mono | SIL OFL 1.1 |
| DSEG7 Classic | SIL OFL 1.1 |
| DSEG14 Classic | SIL OFL 1.1 |
| Share Tech Mono | SIL OFL 1.1 |
| Orbitron | SIL OFL 1.1 |
| Roboto Mono | SIL OFL 1.1 |
| Silkscreen | SIL OFL 1.1 |
| Tiny5 | SIL OFL 1.1 |
| Pixelify Sans | SIL OFL 1.1 |
| xterm.js 5.3.0 | MIT |
| Tabler Icons | MIT |
| jQuery 1.12.4 | MIT |
| App Store and Google Play badges (`shared/static/img/badges/`) | Apple's and Google's trademarks, used as published under their badge guidelines ([Apple](https://developer.apple.com/app-store/marketing/guidelines/), [Google](https://play.google.com/intl/en_us/badges/)). Black SVG lockups: Apple US, FRCA and ESMX; Google en-US, fr-CA and es-419. Named `<ios\|android>-<lang>.<svg\|png>`; a language without one falls back to English, and a store without any keeps its text button on `/add`. The wall poster draws PNG copies in `shared/static/img/poster/`, made by `tools/render_poster_art.py`. |
