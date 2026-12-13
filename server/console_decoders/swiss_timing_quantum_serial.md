# Swiss Timing Omega Quantum — Serial Protocol Reference (OSM6)

> **Status: Documented** from the official Swiss Timing OSM6 specification,
> Swiss Timing doc 0100.064 §2 (the ARES 21 "GP output", same fields exactly)
> and community implementation `hakostra/swimming-scoreboard` (`scoreboard/comms.py`, GPL-3.0).
> Decoder key `swiss_osm6`; console entries `quantum_osm6` and `ares21_gp_osm6`.
> Protocol name: **OSM6** (the same wire format used by the Quantum's
> meet-management data output).
>
> **Checked on an ARES 21** (December 2026): two recordings off the GP port of a
> live console in a ten-lane, 25 m pool with touchpads at one end, a 100 m and two
> heats of a 200 m. What they settled is marked *ARES 21 capture* below. A Quantum
> has still not been heard.

---

## Hardware Interface

Official Swiss Timing specification:

| Parameter | Value |
| --------- | ----- |
| Interface | **RS-485** |
| Baud rate | **9 600 – 115 200** (configurable on the console; default 9 600) |
| Data bits | **8** |
| Parity | **None** |
| Stop bits | 1 |
| Encoding | US-ASCII, no handshake, no XON/XOFF |

> **Note — the spec is not what consoles send:** the ARES Swimming manual (§9.1.2)
> and `hakostra/swimming-scoreboard` both use **7-E-1**. The decoder defaults to 7-E-1; 8-N-1 is the
> option.

### Wiring (Quantum RS-422/RS-485 connector → USB adapter)

```text
Quantum pin 3  →  USB-RS485 adapter RX-  (A-)
Quantum pin 4  →  USB-RS485 adapter RX+  (B+)
```

If you already have a cable that works with your meet-management software,
it will work here too — the Quantum uses the same port for both.

---

## Control Bytes

| Name | Value | Role |
| --- | --- | --- |
| SOH | 0x01 | Start of every frame |
| STX | 0x02 | Separator inside pt2 (before time string) |
| EOT | 0x04 | End of every frame |
| HOME | 0x08 | Third byte of the standard frame prefix |
| LF | 0x0A | Identifies pt2 (4th byte after prefix) |
| DC2 | 0x12 | Part of the alive-message pattern |
| DC4 | 0x14 | Part of the alive-message pattern |

---

## Frame Structure

Every frame starts with SOH and ends with EOT. Two frame types exist:

### Alive / keepalive (discard)

```text
SOH DC2 '9' DC4 'T' 'P' EOT     (7 bytes)
```

### Data frames (SOH STX HOME prefix)

```text
SOH STX HOME <payload> EOT
```

The 4th byte of the payload identifies the part:

- **4th byte ≠ LF** → Part 1 (pt1) — metadata
- **4th byte = LF** → Part 2 (pt2) — lane/time

---

## Two-Part Message Pairing

Each logical message from the Quantum is TWO consecutive physical frames.
pt1 carries metadata; pt2 carries the lane ID and time string.
They must be received and combined before a scoreboard update can be emitted.

### Part 1 payload — 16 bytes (`ABCDDEEFFFGG··HH`)

| Chars | Field | Description |
| --- | --- | --- |
| A | msg_type | Message type (see below) |
| B | time_kind | Kind of time (see below) |
| C | time_type | Time type / quality flag |
| DD | used_lanes | Lane bitmask — see Note 1 |
| EE | laps | Race length — see Note 2 |
| FFF | event | Event number (3 digits, zero-padded) |
| GG | heat | Heat number (2 digits, zero-padded) |
| ·· | — | Two space characters (padding) |
| HH | rank | Rank at this touch, split or finish (2 digits, space-padded) |

### Part 2 payload — 17 bytes (`LF J KK STX Hh:Mm:Ss.dc ·`)

| Chars | Field | Description |
| --- | --- | --- |
| LF | — | pt2 identifier (0x0A) |
| J | lane | Lane number (1 ASCII digit — see Note 3) |
| KK | lap | Lengths swum at this touch (2 chars, space-padded) — see Note 2 |
| STX | — | Separator (0x02) |
| Hh:Mm:Ss.dc | time | Time string (11 chars — see Time Format) |
| · | — | Trailing space |

---

## Message Type Codes

### Field A — Message type

| Value | Meaning |
| ----- | ------- |
| `'0'` | Ready at start (new heat announced) |
| `'1'` | Official end (heat finished) |
| `'2'` | On-line time (split or finish for a lane) |
| `'3'` | Current race results |
| `'5'` | Previous race results |

### Field B — Kind of time

| Value | Meaning |
| ----- | ------- |
| `'S'` | Start signal |
| `'I'` | Intermediate / split time |
| `'A'` | Finish (final) time |
| `'D'` | Take-over time (relay) |
| `'R'` | Reaction time at start |
| `'B'` | Button-only finish |

---

## Time String Format

The 11-character time field is `Hh:Mm:Ss.dc` where unused leading
components are filled with spaces:

```text
"      21.89"   →  21.89        (seconds only — e.g. a split)
"    1:22.07"   →  1:22.07      (minutes + seconds — e.g. a finish)
"14:17:55.26"   →  clock time   (only in B='S' start messages — not race elapsed)
```

The decoder strips blank segments and converts to `M:SS.cc` or `SS.cc`.

> **Start message time:** when `B='S'`, the time field contains the **real-world
> clock time** at which the race started (e.g. `14:17:55.26`), not an elapsed
> race time. The decoder ignores this value — it is only useful for clock
> synchronisation, which is not implemented.
>
> *ARES 21 capture:* the field read `01.02:20.73`: hours, a full stop, then
> `MM:SS.cc`. It is a running clock but not the time of day where it was recorded;
> two starts 4:19.34 apart on the wire were 4:19.34 apart in the field.

---

## Packet Examples (from official Swiss Timing spec)

### Enter Race — Event 3, Heat 2, 4 laps (200 m)

```text
pt1: [SOH][STX][HOME] 0 · ?? ·4 003 02 ·· ·· [EOT]
pt2: [SOH][STX][HOME][LF] ? ·0 [STX]           · [EOT]
```

A=`'0'` (ready at start), EE=`' 4'` (4 laps), FFF=`'003'`, GG=`'02'`, time blank.

### Race Started

```text
pt1: [SOH][STX][HOME] 2S · ?? ·4 003 02 ·· ·0 [EOT]
pt2: [SOH][STX][HOME][LF] 1 ·0 [STX] 14:17:55.26 · [EOT]
```

A=`'2'`, B=`'S'`. pt2 time is clock time (14:17:55.26), not race elapsed time.

### Split — Rank 3, Lane 2, Lap 1

```text
pt1: [SOH][STX][HOME] 2I · ?? ·4 003 02 ·· ·3 [EOT]
pt2: [SOH][STX][HOME][LF] 2 ·1 [STX]       21.89 · [EOT]
```

A=`'2'`, B=`'I'`, lane=2, lap=1, time=21.89 s, rank=3.

### Finish — Rank 2, Lane 4

```text
pt1: [SOH][STX][HOME] 2A · ?? ·4 003 02 ·· ·2 [EOT]
pt2: [SOH][STX][HOME][LF] 4 ·4 [STX]    1:22.07 · [EOT]
```

A=`'2'`, B=`'A'`, lane=4, lap=4, time=1:22.07, rank=2.

Note: `··` = space character 0x20; `??` = lane bitmask bytes (Note 1).

### From an ARES 21 capture — a 100 m, event 9, heat 14

```text
start   pt1: [SOH][STX][HOME] 2S · ?? ·2 009 14 ·· ·· [EOT]
        pt2: [SOH][STX][HOME][LF] · ·· [STX] 01.33:04.43 · [EOT]
split   pt1: [SOH][STX][HOME] 2I · ?? ·2 009 14 ·· ·1 [EOT]
        pt2: [SOH][STX][HOME][LF] 7 ·2 [STX] ······29.63 · [EOT]
finish  pt1: [SOH][STX][HOME] 2A · ?? ·2 009 14 ·· ·1 [EOT]
        pt2: [SOH][STX][HOME][LF] 5 ·4 [STX] ····1:18.69 · [EOT]
```

The split is lane 7, first at the 50 m wall; the finish lane 5, first home. Each
pt2 came less than 0.1 s after its pt1.

---

## Dispatch Logic

| A | B | Action |
| --- | --- | --- |
| `'0'` | any | New heat: emit `event_changed`, reset lanes. The same heat readied again after its race (a re-swim) clears the lanes and keeps the seeds |
| `'2'` | `'S'` | Race started: the race clock starts (see Running Time); untimed lanes `running=True` — only lanes with a swimmer in the start lists (`set_heat_lanes`; with no meet loaded, the lanes DD marks used, or every lane) — dismiss overlay |
| `'2'` | `'I'` | Split: emit `lane_time`, `lane_place` (if ranked), `lane_splits`, `lane_running=False` and `lane_at_split=True`, for the split hold (see Split Times) |
| `'2'` | `'A'`, `'B'` | Finish (B = backup buttons only): emit `lane_time`, `lane_place`, `lane_splits`, `lane_running=False`; a blank time still stops the lane, and takes a split still showing off it |
| `'1'` | any | Heat officially ended (not seen from the ARES 21) |

Every message names its heat in FFF and GG. A start that names a heat other than
the one readied announces it first (`event_changed`, lanes cleared): the server
came up, or the console was switched to this output, after the heat was readied.
A split or finish announces its heat only when no heat is known at all, as a time
corrected later could name the heat before.

---

## Running Time

The OSM6 protocol does **not** broadcast a running clock over the serial wire.
The start signal (`A='2'`, `B='S'`) marks when the race began, but subsequent
time packets only arrive on touchpad hits.

So the decoder runs the race clock itself, from the moment the start message
arrives. It sends `running_time` at each new tenth, from `tick()` (the worker's
idle turn every 10 ms), and in every frame that starts or stops a lane, which the
cloud forwards whatever its throttle (docs/api.md §5.1). It stops when the last
swimmer the start put in the water has finished, or at a reset. Against both
ARES 21 recordings it stayed within 0.05 s of the console's own touch times, the
jitter of the messages themselves.

A replay in the Test tab gives the decoder the same idle turns, and its own clock
(`ConsoleDecoder.clock`): the recording's time, at the replay's speed. So the race
clock and the split holds keep pace with the touches at 10x as at 1x.

The pool board an ARES 21 drives stops its clock at the winner's touch and holds
it for a few seconds. The decoder does not: the clock runs on for the swimmers
still in the water.

---

## Split Times

Split times are natively transmitted. Each intermediate touchpad hit produces
an `A='2'`, `B='I'` message with the **cumulative** race time for that lane, the
lengths swum (KK) and the rank at that wall (HH).

The decoder stops the lane on its split time and place, as the pool's own board
does, and sends `lane_splits{n}` = KK. The console says nothing when its board
takes the split off. The decoder does so after `osm6_split_hold` seconds (8 by
default: the ARES 21's board was seen to clear a split after about 8 s), then
clears the lane's time and place and puts it back on the race clock. While it
shows, the lane is `lane_at_split{n}`: its place is the order at the wall, so no
board takes it for a finish and the server measures no delta against the seed.
A finish clears it at once.

---

## Notes

### Note 1 — DD field: used-lane bitmask

DD is two ASCII bytes. Bits 7/6/5 are fixed as `0/0/1` (so the byte is always in
the range 0x20–0x3F), and bits 4–0 are one lane digit each, **highest bit first**:
the first byte bit 4 … bit 0 = digits `0` … `4`, the second bit 4 … bit 0 = digits
`5` … `9`. A digit reads like `J`: `0` is the tenth lane (lane 10, or lane 0 in a
pool numbered from 0). A set bit is a lane in use. Doc 0100.064 gives only the
byte range.

*ARES 21 capture:* a heat swum in lanes 1–7 of the ten-lane pool started with DD
`/<` (0x2F 0x3C): `01111` and `11100`, digits 1–4 and 5–7. No other reading of
the two bytes gives those seven lanes. The heat's ready message (`A='0'`) sent `??`,
every lane: only the start's DD names the lanes in the water.

The decoder keeps the last valid, non-empty DD as the lanes a start puts in the
water when no start list says which (`lanes_to_start`). Lane identity in a time
message is still the `J` field in pt2.

### Note 2 — EE and KK: race length and lengths swum

The official spec labels EE "Lap number" and KK the lap. *ARES 21 capture* (25 m
pool, touchpads at one end; `·` is a space): EE was `·2` in every message of a
100 m and `·4` in every message of a 200 m, start and touches alike: the race in
50 m laps, or in touches at the pads' end, which read the same in that pool. KK
counted 25 m lengths: `·2` at the 50 m split, `·4` at the 100 m finish, `·8` at
the 200 m finish. The decoder sends KK as `lane_splits` and does not use EE.

### Note 3 — J field: lane 10

The `J` field is one ASCII character. For lanes 1–9 this is `'1'`–`'9'`.
*ARES 21 capture:* the tenth lane is `'0'`. A heat swum in all ten lanes touched on
`1`–`9` and `0`, with DD `??`, every digit. A Quantum is unconfirmed.

---

## Known Uncertainties (needs hardware validation)

### Serial parameters (7 vs 8 data bits)

**7-E-1.** The ARES Swimming manual (§9.1.2) and the HyTek note both say *"OSM6
types: 9600 7 even 1"* (8-N-1 only for the bi-directional Meet Manager mode), and
the community implementation defaults to 7 bits. The official spec says 8 data bits.
The decoder defaults to 7-E-1 on every entry; a Quantum is still unconfirmed. **If no data is received, switch to 8-N-1.**

### Lane 10 encoding in J field

`0` on an ARES 21 (Note 3), as every other Swiss Timing output (UNT4 lines, "++"
lists) sends it, so the `lane_zero` option reads `0` as lane 10 by default;
*Ignore* drops it. Any other non-digit is still dropped. A Quantum is unconfirmed.

### Rank at split time

Settled on an ARES 21: HH carries the rank at each wall, in the order the lanes
touched there. The decoder shows it with the split time, marked `lane_at_split`
(see Split Times).

### Split hold

The console says nothing when its board takes a split off, so the hold is the
decoder's own timer (`osm6_split_hold`). The 8 s default is what an ARES 21's
board was seen to do, by eye.

### Running-state inference

The start signal triggers `lane_running=True` — only lanes with a swimmer in the start lists (`set_heat_lanes`; with no meet loaded, the lanes DD marks used, or every lane) — for lanes that have not yet
received a finish time. There is no per-lane confirmation from the console: a split
stops its lane, and the decoder puts it back on the clock when the hold ends.
Pre-start clock runs or intra-heat restarts will not be handled correctly.

---

## Implementation Status

Implemented in `console_decoders/quantum.py` (`QuantumDecoder`).

| Feature | Status |
| ------- | ------ |
| Frame framing (SOH STX HOME / EOT) | Done |
| Two-part message pairing (pt1 + pt2) | Done |
| Alive message filtering | Done |
| New heat / event-changed signal | Done — from the ready message, or from the start when the ready was missed |
| Start signal → lane running state | Done |
| Running time (clock) | The decoder's own, from the start (OSM6 sends none) |
| Split times with lap count | Done — held `osm6_split_hold` seconds, then the lane runs on |
| Finish times with rank/place | Done |
| Lane 10 | `0` = lane 10 by default (`lane_zero` option); confirmed on an ARES 21 |
| 7 vs 8 data bits | `serial_format` option, 7-E-1 by default |
| Used lanes (DD) | Done — the lanes a start puts in the water when no start list is loaded; bit order confirmed on an ARES 21 |

## Options

| Option | Values | Default |
| --- | --- | --- |
| `serial_format` | `8N1`, `7E1` | `7E1` |
| `lane_zero` | `10`, `ignore` | `10` — not used when the pool's first lane is 0: `0` is then lane 0 |
| `osm6_split_hold` | `3`, `5`, `8`, `10`, `15` (seconds) | `8` |

Saving any of them mid-race builds a new decoder, which takes the race over
(`carry_over`): the clock runs on, and a split still showing comes off when its
own hold ends.

## ARES 21 GP output (doc 0100.064 §2)

Connector: IF-ARES GP, Sub-D 9 F — pin 3 TxD+, pin 7 TxD−, pin 8 GND (pins 2/6 RxD±,
not needed). Same two-message format. The document adds:

| Field | Values not handled by the decoder |
| --- | --- |
| A | `4` current results with backup times, `6` previous results with backup times |
| B | `D` take-over (relay), `R` reaction time. It lists no `B` (button finish) — that kind may be Quantum-only |
| C (time type) | `C` corrected, `E` deleted, `F` relay false start, `I` inserted, `M` manual, `N` missing, `T` 1–2 pushbuttons missing, `+`/`-` platform vs touchpad |

---

## Sources

- Official Swiss Timing OSM6 specification (Quantum Swimming, OSM6 Type)
- `hakostra/swimming-scoreboard` — `scoreboard/comms.py`: [github.com/hakostra/swimming-scoreboard](https://github.com/hakostra/swimming-scoreboard)
- Swiss Timing Quantum datasheet: [swisstiming.com](https://www.swisstiming.com/fileadmin/Resources/Data/Datasheets/DOCM_AQ_Quantum_1015_EN.pdf)
