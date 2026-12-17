# e6400-remote

> **Frozen.** This tool is now part of [jtx-remote](https://github.com/jonnosan/jtx-remote) (its `e6400` plugin), where E6400 work continues. This repo stays as it is.

A remote front panel and toolkit for the **E-mu E6400** sampler over MIDI, in Python with no dependencies.

- **Stock EOS 4.62**: read the screen (as pixel art or a PNG), press any front-panel key, watch the keys pressed on
  the unit, get and set parameters, read sample and preset names, and move samples to and from WAV files by MIDI
  Sample Dump.
- **EOS 4.63** (a patched 4.62 with a SysEx monitor, [described here][eos463]): also peek, poke and call memory,
  set its hooks, and upload **extensions** into its reserved RAM. The first one, `sread`, fetches samples about
  6.5 times faster than MIDI Sample Dump, exactly as they are stored.

The protocol facts are written up in [jtx-undocumented-midi-details/e6400][findings] (remote panel and editor
extras: [midi-undocumented.md][undoc]; the monitor: [eos-4.63.md][eos463]; the panel's menus: [menu-map.md][menus]).
This repo is the tool; those pages are the reference.

The remote panel this tool drives is E-mu's own protocol (E-mu product `7F`; E-mu's name for it, "PEPtalk", is
reported by [lentferj/eosed](https://github.com/lentferj/eosed)), and others drove it before this project:
[midimachines (2016)](https://midimachines.wordpress.com/2016/04/30/arduino-midi-and-sampler-ultra-series/) published
the session handshake, [Ray Bellis's e-remote](https://www.emu.tools/#/e-remote) is a browser front panel for it, and
[chrispurusha/EmuUtility](https://github.com/chrispurusha/EmuUtility) and [lentferj/eosed](https://github.com/lentferj/eosed)
are open-source clients. The findings page adds the full command set read from the 4.62 firmware.

Tested on one E6400 Classic with 1 MB of CPU RAM, on EOS 4.62 and 4.63. The other Classic EOS models (E4X, E4XT,
e64, E-Synth) may well answer the same way but haven't been tried.

## Install

Python 3.9 or later.

```
git clone https://github.com/jonnosan/e6400-remote
cd e6400-remote
python3 -m e64 --port sim info              # runs from the folder, nothing to install
pip install .                               # or install the `e64` command
pip install ".[rtmidi]"                     # with python-rtmidi, for midi: ports
```

## Connecting

Every command takes `--port` (or the environment variable `E64_PORT`) and `--device` (the unit's SysEx device ID,
Master > MIDI; default 0). `e64 ports` lists what it can see.

| ID | `--port` | Needs | For |
|---|---|---|---|
| P1 | `rtp:HOST:PORT` or `rtp:NAME` | nothing | a network MIDI (RTP-MIDI / AppleMIDI) session: a network MIDI interface, rtpmidid, macOS Network MIDI. A name is looked up by Bonjour (`dns-sd` on macOS, `avahi-browse` on Linux) |
| P2 | `raw:/dev/snd/midiC1D0` | nothing | Linux: any USB or DIN MIDI interface, through its raw MIDI device |
| P3 | `midi:NAME` | `pip install ".[rtmidi]"` | any MIDI port on macOS, Windows or Linux, by part of its name |
| P4 | `sim`, `sim:4.62` | nothing | the built-in simulated unit: try every command with no hardware |

The unit needs its MIDI IN and OUT both connected to the same port: almost every command waits for a reply.

## Commands

```
$ e64 --port rtp:192.168.1.40:5004 info
port     rtp:192.168.1.40:5004
unit     E-mu E6400 (01 04 06 05), device ID 0
OS       EOS 4.63 (patched; monitor v1)
monitor  gate table 0xFFC3E0; reserved RAM 0xF7B510, 32 KB
sread    installed (v1 at 0xF7BA00, gate ext)
```

| ID | Command | What it does |
|---|---|---|
| C1 | `e64 screen` | the screen as pixel art (`--ascii` for plain characters), `--png FILE`, `--raw FILE` |
| C2 | `e64 key master f1 --show` | press keys by name (`e64 keys` lists them) or code, then show the screen |
| C3 | `e64 panel` | the front panel in a terminal: the screen, keys from the keyboard (arrows, `-` `+`, `1`-`6` for F1-F6, Enter, Esc for EXIT, `m` Master, `s` Sample Manage ...; `q` quits) |
| C4 | `e64 watch` | print each key pressed on the unit's own panel |
| C5 | `e64 get zone.root --preset 0 --voice 0 --zone 0`, `e64 set voice.cutoff 120` | parameters by name (`e64 params`) or id; `set` reads the value back |
| C6 | `e64 names samples 0-9`, `e64 names presets 0-9` | names |
| C7 | `e64 sample get 12 -o snare.wav` | fetch a sample: by `sread` on 4.63, by MIDI Sample Dump otherwise (`--dump` forces it) |
| C8 | `e64 sample put 12 snare.wav --name Snare` | send a WAV (16, 24 or 8-bit; one channel) by MIDI Sample Dump, with its `smpl` loop |
| C9 | `e64 header 12` | 4.63: the sample's header in RAM (rate, loop, where its data is) |
| C10 | `e64 mon ping`, `mon peek ADDR [N]`, `mon poke ADDR HEX`, `mon call ADDR [ARGS]`, `mon gate [NAME [ADDR]]` | 4.63: the monitor |
| C11 | `e64 ext list`, `ext install sread`, `ext remove sread` | 4.63: extensions |

`key` and `panel` take `--log DIR`: each step is a line in `DIR/navlog.jsonl` (keys pressed, the screen before
and after by id) and each screen is kept once as `DIR/screens/ID.bits` (1,920 bytes, 8 pixels a byte) and `.png`.

### Speeds (measured)

| ID | Transfer | Speed |
|---|---|---|
| S1 | screen read | 0.74 s (one 2,212-byte reply) |
| S2 | sample out of the unit, MIDI Sample Dump | about 190 frames a second, plus 3.5 s before the first packet |
| S3 | sample out of the unit, `sread` (4.63) | 2,635 bytes (1,318 frames) a second |
| S4 | sample into the unit, MIDI Sample Dump | about 860 frames a second |
| S5 | peek (4.63) | about 1,350 bytes a second |

## What it takes care of

- **Sample Dump into the unit** stores the data one word late (the first two frames read back as 0, the last two
  sent are lost). `sample put` sends the data one word early with two words of padding, so every frame from 2 on
  lands where it should; the sample ends up two frames longer (zeros). The rate travels as a period in whole
  nanoseconds, so 44,100 Hz is stored as 44,099; on 4.63, `sample put` then writes the exact rate into the
  sample's header.
- **Sample Dump out of the unit** runs on the unit's own timer and can't be stopped: it ignores all MIDI input,
  ACKs included, until it has sent the whole sample. `sample get` waits for a previous dump to finish first. What
  arrives is the sample as stored, word for word.
- **The unit drops SysEx** that overflows its 1 KB input queue, so `set` reads each value back before the next.

## Traps

| ID | Trap | What the tool does |
|---|---|---|
| T1 | **A running Diagnostics test** (Master > Utils > Tests) reads only the unit's own panel: a script can start one but not stop it. The RAM test also erases all samples and presets | `key` refuses Master, F1, F5 without `--yes`; `panel` asks first |
| T2 | **Create Sample's input meters** use the same host port as `sread` | `key` refuses Sample Manage, F3 without `--yes`; `sread` checks every block's sum and names the page when one fails |
| T3 | **Peek reads anything**: an unmapped address stops the unit until it is switched off and on | addresses are passed as given: see [eos-4.63.md][eos463] for the memory map |
| T4 | **Disk operations** send no screen until they finish | `key --show` waits up to 30 s for the screen |

The tool never sends a firmware update, and the monitor refuses to poke below 0x200000 (flash and boot ROM).
Uploaded code and changed gates last until the unit is switched off.

## Extensions (4.63)

An extension is a routine of ours, uploaded by the monitor's poke into the 32 KB of RAM 4.63 reserves, and hooked
in by pointing one of its gates at it. Nothing is flashed. Each is a module in `e64/ext/` with its assembly
source beside it (`sread.s`); `tools/build_sread.py` rebuilds it with GNU binutils for m68k and checks the result
against the bytes the tool uploads.

| ID | Name | Gate | What it does |
|---|---|---|---|
| X1 | `sread` | ext (`55 61`) | reads up to 16 KB of sound memory per request through the voice chip's host port; 252-byte blocks packed 7 bytes in 8, then the 32-bit sum |

## Using it from Python

```python
from e64.ports import open_port
from e64.unit import E6400
from e64 import monitor, screen

e = E6400(open_port("rtp:192.168.1.40:5004"))
e.open()
e.press("master", "f1")
print(screen.art(e.screen_rows()))
e.close()

if monitor.ping(e):                        # 4.63
    s = monitor.fetch_sample(e, 12)        # .rate, .data (16-bit frames), .loop, .name
```

## Tests

`python3 -m unittest` runs everything against the simulator (`e64/sim.py`) in a few seconds. The simulator
answers as a unit was measured to; its screens are its own drawings, not the unit's.

## Not here

No E-mu code, fonts or screens are included or read: the screen is shown as pixels, not text. The 4.63 patch
itself, and how to install it from your own copy of the 4.62 OS image, are on the [findings page][eos463].

## Licence

MIT (see `LICENSE`). E-mu, Emulator and EOS are E-mu Systems' names; this project has no connection with them.

[findings]: https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400
[undoc]: https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/e6400/midi-undocumented.md
[eos463]: https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/e6400/eos-4.63.md
[menus]: https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/e6400/menu-map.md
