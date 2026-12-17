"""`e64`: a remote front panel and toolkit for an E-mu E6400 (Classic EOS 4.62, and 4.63 with its monitor).

Protocol facts: https://github.com/jonnosan/jtx-undocumented-midi-details/tree/main/e6400
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

from . import monitor as mon
from . import protocol as p
from . import screen as scr
from . import traps, wavfile
from .ext import EXTENSIONS
from .ports import PortError, list_ports, open_port
from .unit import E6400, RemoteError

FINDINGS = "https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/e6400"


class CliError(Exception):
    pass


# ---------------------------------------------------------------------------------------------- helpers

def num(s: str) -> int:
    return int(s, 0)


def span(s: str) -> list[int]:
    """"3", "0-9" or "1,4,7-9" -> numbers."""
    out = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def connect(a) -> E6400:
    spec = a.port or os.environ.get("E64_PORT")
    if not spec:
        raise CliError("no port: give --port (or set E64_PORT); `e64 ports` lists what can be opened")
    port = open_port(spec)
    e = E6400(port, device=a.device, timeout=a.timeout)
    if spec.startswith("sim"):
        e.key_gap = e.press_gap = 0.0
        e.quiet_gap = 0.05
    return e


def bar(label: str):
    t0 = time.monotonic()

    def show(done: int, total: int) -> None:
        if sys.stderr.isatty():
            sys.stderr.write(f"\r{label}  {done:,} / {total:,}  {time.monotonic() - t0:.1f} s ")
            if done >= total:
                sys.stderr.write("\n")
    return show


def warn_traps(keys: list[str], yes: bool) -> None:
    found = traps.check(keys)
    for w in found:
        print(f"warning: {w}", file=sys.stderr)
    if found and not yes:
        raise CliError("not pressed: run it again with --yes to press the keys")


class NavLog:
    """--log DIR: each key step as a line of DIR/navlog.jsonl, each screen once in DIR/screens/ID.bits and .png."""

    def __init__(self, root: str | None):
        self.root = Path(root) if root else None
        if self.root:
            (self.root / "screens").mkdir(parents=True, exist_ok=True)

    def keep(self, rows) -> str:
        sid = scr.screen_id(rows)
        if self.root and not (self.root / "screens" / f"{sid}.bits").exists():
            (self.root / "screens" / f"{sid}.bits").write_bytes(scr.packed(rows))
            (self.root / "screens" / f"{sid}.png").write_bytes(scr.png(rows))
        return sid

    def step(self, keys: list[str], before: str | None, after: str | None, os_version: str | None) -> None:
        if not self.root:
            return
        rec = {"t": datetime.datetime.now().isoformat(timespec="seconds"), "os": os_version, "keys": keys,
               "codes": [p.key_code(k) for k in keys], "before": before, "after": after}
        with open(self.root / "navlog.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")


def show_screen(rows, a) -> None:
    print(scr.art(rows, ascii_only=getattr(a, "ascii", False)))


# ---------------------------------------------------------------------------------------------- commands

def cmd_ports(a) -> None:
    for line in list_ports():
        print(line)


def cmd_info(a) -> None:
    e = connect(a)
    v = mon.version(e)
    print(f"port     {e.port.name}")
    if v.software is None:
        raise CliError("no reply to Device Inquiry: check the port, the cables and the device ID (Master > MIDI)")
    model = " ".join(f"{b:02X}" for b in v.model)
    print(f"unit     {'E-mu E6400' if v.is_e6400 else 'E-mu, not an E6400'} ({model}), device ID {a.device}")
    if v.monitor is None:
        print(f"OS       EOS {v.software}" + (" (stock)" if v.software == "4.62" else "")
              + f". The monitor and fast fetch need 4.63: {FINDINGS}/eos-4.63.md")
        return
    print(f"OS       EOS {v.software} (patched; monitor v{v.monitor})")
    res = f"0x{v.reserved[0]:X}, {v.reserved[1] // 1024} KB" if v.reserved else "none"
    print(f"monitor  gate table 0x{v.gates:X}; reserved RAM {res}")
    for name, x in EXTENSIONS.items():
        print(f"{name:<8} {mon.ext_status(e, name)} (v{x.VERSION} at 0x{x.BASE:X}, gate {x.GATE})")


def cmd_screen(a) -> None:
    e = connect(a)
    e.open()
    try:
        raw = e.screen()
    finally:
        e.close()
    rows = scr.decode(raw)
    if a.png:
        Path(a.png).write_bytes(scr.png(rows, a.scale))
        print(f"wrote {a.png} ({len(rows[0]) * a.scale} x {len(rows) * a.scale})")
    if a.raw:
        Path(a.raw).write_bytes(raw)
        print(f"wrote {a.raw} ({len(raw)} bytes)")
    if not (a.png or a.raw) or a.show:
        show_screen(rows, a)


def cmd_keys(a) -> None:
    for name, code in p.KEYS.items():
        print(f"{name:<14} {code}")


def cmd_key(a) -> None:
    names = [p.KEY_NAMES.get(p.key_code(k), k) for k in a.keys]
    warn_traps(names, a.yes)
    e = connect(a)
    log = NavLog(a.log)
    e.open()
    try:
        before = log.keep(e.screen_rows()) if a.log else None
        e.press(*names)
        rows = None
        if a.show or a.log:
            time.sleep(a.settle)
            rows = e.screen_rows(timeout=30.0)
    finally:
        e.close()
    print(" ".join(names) + f" -> {len(names)} key{'s' * (len(names) != 1)}")
    if rows is not None:
        log.step(names, before, log.keep(rows), None)
        if a.show:
            show_screen(rows, a)


def cmd_watch(a) -> None:
    e = connect(a)
    e.open()
    print("keys pressed on the unit's panel (Ctrl-C to stop)", file=sys.stderr)
    end = time.monotonic() + a.seconds if a.seconds else None
    try:
        while end is None or time.monotonic() < end:
            for code, down in e.panel_keys(0.5):
                name = p.KEY_NAMES.get(code, f"note {code}" if 0x15 <= code <= 0x50 else str(code))
                print(f"{datetime.datetime.now():%H:%M:%S}  {name} ({code}) {'down' if down else 'up'}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        e.close()


def resolve_param(s: str) -> int:
    names = p.param_names()
    if s in names:
        return names[s]
    try:
        return int(s, 0)
    except ValueError:
        raise CliError(f"no parameter {s!r}: `e64 params` lists the names") from None


def select_from(e: E6400, a) -> None:
    e.select(a.preset, a.voice, a.zone)


def cmd_params(a) -> None:
    for name, pid in sorted(p.param_names().items(), key=lambda kv: kv[1]):
        print(f"{pid:>4}  {name}")


def cmd_get(a) -> None:
    e = connect(a)
    select_from(e, a)
    for s in a.param:
        print(f"{s} = {e.get(resolve_param(s))}")


def cmd_set(a) -> None:
    e = connect(a)
    select_from(e, a)
    pid = resolve_param(a.param)
    got = e.set_checked(pid, a.value)
    print(f"{a.param} = {got}" + ("" if got == a.value else f" (set {a.value}; the unit holds it to its range)"))


def cmd_names(a) -> None:
    e = connect(a)
    get = e.sample_name if a.kind == "samples" else e.preset_name
    letter = "S" if a.kind == "samples" else "P"
    for n in span(a.range):
        print(f"{letter}{n:03d} {get(n)}")


def cmd_sample_get(a) -> None:
    e = connect(a)
    fast = not a.dump and mon.ping(e) is not None
    t0 = time.monotonic()
    if fast:
        s = mon.fetch_sample(e, a.n, a.channel, progress=bar("sread"))
        how = f"sread {2 * s.frames:,} bytes"
    else:
        if a.channel:
            raise CliError("MIDI Sample Dump sends the left (or mono) channel only")
        name = e.sample_name(a.n)
        s = e.dump(a.n, a.max_frames, progress=bar("Sample Dump"))
        s.name = name
        how = f"Sample Dump {s.frames:,} frames"
    dt = time.monotonic() - t0
    loop = f"loop {s.loop[0]}-{s.loop[1]}" if s.loop else "no loop"
    print(f"S{a.n:03d} \"{s.name}\": {s.rate:,} Hz, {s.frames:,} frames, {loop}")
    print(f"{how}  {dt:.1f} s")
    out = a.output or f"S{a.n:03d}.wav"
    wavfile.write(out, s.data, s.rate, s.loop)
    print(f"wrote {out}")


def cmd_sample_put(a) -> None:
    data, rate, loop = wavfile.read(a.file, a.channel)
    if a.loop:
        ls, _, le = a.loop.partition("-")
        loop = (int(ls), int(le))
    e = connect(a)
    dt = e.send_sample(a.n, data, rate, loop, progress=bar("Sample Dump"))
    lp = f", loop {loop[0]}-{loop[1]}" if loop else ""
    print(f"S{a.n:03d} <- {a.file}: {rate:,} Hz, {len(data):,} frames{lp}  {dt:.1f} s")
    if a.name:
        e.set_name(p.C_SAMPLE_NAME, a.n, a.name)
        print(f"named \"{a.name[:16]}\"")
    if mon.ping(e) is not None and not a.no_rate_fix:
        mon.set_rate(e, a.n, rate)
        print(f"rate set to {rate:,} Hz in the sample's header (4.63)")


def cmd_header(a) -> None:
    e = connect(a)
    mon.require(e)
    h = mon.sample_header(e, a.n)
    if h is None:
        raise CliError(f"no sample {a.n}")
    loop = "loop" if h["loop"] else "no loop"
    print(f"S{a.n:03d} \"{h['name']}\"  header 0x{h['address']:X}  rate {h['rate']:,}  {loop}  flags {h['flags']:#04x}")
    for i, side in enumerate(("left", "right") if h["stereo"] else ("mono",)):
        print(f"  {side:<5}  base {h['base'][i]:#010x}  start {h['start'][i]:#x}  end {h['end'][i]:#x}"
              f"  loop {h['loop_start'][i]:#x}-{h['loop_end'][i]:#x}")


def cmd_mon(a) -> None:
    e = connect(a)
    mon.require(e)
    if a.op == "ping":
        v, g = mon.ping(e)
        print(f"monitor v{v}, gate table 0x{g:X}")
    elif a.op == "peek":
        data = mon.peek(e, num(a.args[0]), num(a.args[1]) if len(a.args) > 1 else 16)
        if a.output:
            Path(a.output).write_bytes(data)
            print(f"wrote {a.output} ({len(data)} bytes)")
        else:
            print("\n".join(mon.hexdump(num(a.args[0]), data)))
    elif a.op == "poke":
        addr, data = num(a.args[0]), bytes.fromhex("".join(a.args[1:]))
        n = mon.poke(e, addr, data)
        print(f"{len(data)} bytes at 0x{addr:X} ({n} message{'s' * (n != 1)}), checked")
    elif a.op == "call":
        args = [num(x) & 0x7F for x in a.args[1:]]
        print(f"d0 = {mon.call(e, num(a.args[0]), args):#010x}")
    elif a.op == "gate":
        names = [a.args[0]] if a.args else list(p.MON_GATE)
        if len(a.args) > 1:
            mon.gate(e, a.args[0], num(a.args[1]))
        for name in names:
            t = mon.gate_get(e, name)
            print(f"{name:<6} {f'0x{t:X}' if t else 'off'}")


def cmd_ext(a) -> None:
    e = connect(a)
    mon.require(e)
    if a.op == "list":
        for name, x in EXTENSIONS.items():
            print(f"{name:<7} v{x.VERSION}  gate {x.GATE:<5} 0x{x.BASE:X}  {len(x.CODE)} bytes  "
                  f"{mon.ext_status(e, name):<26} {x.ABOUT}")
        return
    if a.name not in EXTENSIONS:
        raise CliError(f"no extension {a.name!r} (have: {', '.join(EXTENSIONS)})")
    if a.op == "install":
        up = mon.ext_install(e, a.name, progress=bar(f"upload {a.name}"))
        print(f"{a.name}: {'uploaded and' if up else 'already'} installed at 0x{EXTENSIONS[a.name].BASE:X}")
    else:
        mon.ext_remove(e, a.name)
        print(f"{a.name}: gate {EXTENSIONS[a.name].GATE} off (the code stays in RAM until power-off)")


# ---------------------------------------------------------------------------------------------- interactive panel

PANEL_KEYS = {"1": "f1", "2": "f2", "3": "f3", "4": "f4", "5": "f5", "6": "f6", "\r": "enter", "\n": "enter",
              "\x1b": "exit", "-": "dec", "+": "inc", "=": "inc", "[": "prev_page", "]": "next_page",
              "m": "master", "p": "preset_manage", "P": "preset_edit", "s": "sample_manage", "S": "sample_edit",
              "d": "disk", "a": "audition", "\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left"}
PANEL_HELP = ("arrows cursor  - + dec/inc  1-6 F1-F6  enter  esc exit  [ ] page  m master  p/P preset manage/edit"
              "  s/S sample manage/edit  d disk  a audition  r redraw  q quit")


def read_key() -> str:
    """One key from the terminal, raw (arrow keys as their escape sequences)."""
    if os.name == "nt":
        import msvcrt
        c = msvcrt.getwch()
        if c in ("\x00", "\xe0"):
            return {"H": "\x1b[A", "P": "\x1b[B", "M": "\x1b[C", "K": "\x1b[D"}.get(msvcrt.getwch(), "")
        return c
    import select
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        c = os.read(fd, 1).decode(errors="replace")
        if c == "\x1b" and select.select([fd], [], [], 0.05)[0]:
            c += os.read(fd, 2).decode(errors="replace")
        return c
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def cmd_panel(a) -> None:
    e = connect(a)
    log = NavLog(a.log)
    history: list[str] = []
    e.open()
    try:
        rows = e.screen_rows()
        before = log.keep(rows)
        while True:
            print("\x1b[2J\x1b[H" + scr.art(rows, ascii_only=a.ascii) + "\n" + PANEL_HELP, flush=True)
            c = read_key()
            if c in ("q", "\x03"):
                break
            if c != "r":
                name = PANEL_KEYS.get(c)
                if not name:
                    continue
                found = traps.check(history[-4:] + [name])
                if found:
                    print("\n".join(f"warning: {w}" for w in found) + "\npress y to send the key, anything else not")
                    if read_key().lower() != "y":
                        continue
                history.append(name)
                e.key(name)
                time.sleep(a.settle)
            rows = e.screen_rows(timeout=30.0)
            after = log.keep(rows)
            if c != "r":
                log.step([history[-1]], before, after, None)
            before = after
    finally:
        e.close()


# ---------------------------------------------------------------------------------------------- parser

def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="e64", description=__doc__.split("\n")[0][7:],
                                 epilog=f"Protocol facts: {FINDINGS}")
    ap.add_argument("--port", help="rtp:HOST:PORT, rtp:NAME, raw:/dev/snd/midiCxDy, midi:NAME or sim[:4.62] "
                                   "(default: $E64_PORT)")
    ap.add_argument("--device", type=int, default=0, help="the unit's SysEx device ID (Master > MIDI; default 0)")
    ap.add_argument("--timeout", type=float, default=2.0, help="seconds to wait for a reply (default 2)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help):
        s = sub.add_parser(name, help=help, description=help)
        s.set_defaults(fn=fn)
        return s

    add("ports", cmd_ports, "list the ports that can be opened")
    add("info", cmd_info, "the unit, its OS, and on 4.63 the monitor and extensions")
    s = add("screen", cmd_screen, "read the screen: pixel art, a PNG, or the raw reply")
    s.add_argument("--png", metavar="FILE")
    s.add_argument("--scale", type=int, default=3)
    s.add_argument("--raw", metavar="FILE", help="the screen reply's bytes")
    s.add_argument("--show", action="store_true", help="draw it as well as writing a file")
    s.add_argument("--ascii", action="store_true", help="# and spaces instead of block characters")
    add("keys", cmd_keys, "the key names and codes")
    s = add("key", cmd_key, "press front-panel keys, by name or code")
    s.add_argument("keys", nargs="+")
    s.add_argument("--show", action="store_true", help="then read the screen")
    s.add_argument("--settle", type=float, default=1.5, help="seconds before reading the screen (default 1.5)")
    s.add_argument("--yes", action="store_true", help="press the keys even into a known trap")
    s.add_argument("--log", metavar="DIR", help="log the step and its screens")
    s.add_argument("--ascii", action="store_true")
    s = add("panel", cmd_panel, "the front panel in the terminal: the screen, keys from the keyboard")
    s.add_argument("--settle", type=float, default=0.3)
    s.add_argument("--log", metavar="DIR", help="log each step and its screens")
    s.add_argument("--ascii", action="store_true")
    s = add("watch", cmd_watch, "print the keys pressed on the unit's own panel")
    s.add_argument("--seconds", type=float, default=0, help="stop after this long (default: Ctrl-C)")
    add("params", cmd_params, "the parameter names get and set know")
    for name, fn, help in (("get", cmd_get, "read parameters (ids or names)"),
                           ("set", cmd_set, "set a parameter and read it back")):
        s = add(name, fn, help)
        if name == "get":
            s.add_argument("param", nargs="+")
        else:
            s.add_argument("param")
            s.add_argument("value", type=int)
        s.add_argument("--preset", type=int)
        s.add_argument("--voice", type=int)
        s.add_argument("--zone", type=int)
    s = add("names", cmd_names, "sample or preset names")
    s.add_argument("kind", choices=["samples", "presets"])
    s.add_argument("range", help="e.g. 0-9 or 1,4,7-9")
    sp = add("sample", None, "samples to and from WAV files")
    ssub = sp.add_subparsers(dest="op", required=True)
    s = ssub.add_parser("get", help="fetch a sample (4.63: sread; otherwise MIDI Sample Dump)")
    s.set_defaults(fn=cmd_sample_get)
    s.add_argument("n", type=int)
    s.add_argument("-o", "--output", help="WAV file (default SNNN.wav)")
    s.add_argument("--dump", action="store_true", help="use MIDI Sample Dump even on 4.63")
    s.add_argument("--channel", type=int, default=0, help="1 = the right side of a stereo sample (sread only)")
    s.add_argument("--max-frames", type=int, help="Sample Dump: stop keeping after this many frames")
    s = ssub.add_parser("put", help="send a WAV as sample N by MIDI Sample Dump")
    s.set_defaults(fn=cmd_sample_put)
    s.add_argument("n", type=int)
    s.add_argument("file")
    s.add_argument("--channel", type=int, default=0, help="which channel of the WAV (default 0)")
    s.add_argument("--loop", metavar="START-END", help="loop frames (default: the WAV's smpl loop, if any)")
    s.add_argument("--name", help="name the sample (16 characters)")
    s.add_argument("--no-rate-fix", action="store_true", help="4.63: leave the rate as the dump stored it")
    s = add("header", cmd_header, "4.63: a sample's RAM header")
    s.add_argument("n", type=int)
    s = add("mon", cmd_mon, "4.63: the monitor (ping; peek ADDR [N]; poke ADDR HEX; call ADDR [ARGS]; "
                            "gate [NAME [ADDR|0]])")
    s.add_argument("op", choices=["ping", "peek", "poke", "call", "gate"])
    s.add_argument("args", nargs="*")
    s.add_argument("-o", "--output", help="peek: write the bytes to a file")
    s = add("ext", cmd_ext, "4.63: extensions uploaded into the reserved RAM (list; install NAME; remove NAME)")
    s.add_argument("op", choices=["list", "install", "remove"])
    s.add_argument("name", nargs="?")
    return ap


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    try:
        a.fn(a)
    except (CliError, RemoteError, PortError, KeyError, ValueError, OSError) as x:
        print(f"e64: {x}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
