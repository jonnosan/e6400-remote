"""EOS 4.63's SysEx monitor from the host: which OS runs, peek, poke, call, gates, extensions, and the fast sample
fetch. Stock 4.62 doesn't answer any of it (it ignores `55 60`). Facts: e6400/eos-4.63.md in
jonnosan/jtx-undocumented-midi-details.

Long transfers are split into messages the unit takes (peek 120 bytes, poke 249), and each poke is checked by the
7-bit sum of the bytes read back that the unit replies with.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import protocol as p
from .ext import EXTENSIONS, sread
from .unit import E6400, RemoteError, Sampled

PING_TIMEOUT = 0.5               # a stock unit doesn't answer the monitor at all
SREAD_WAIT = 3.0                 # seconds without a block before a read counts as lost (a block takes ~0.1 s)


class MonitorError(RemoteError):
    pass


@dataclass
class Version:
    software: str | None          # the Device Inquiry's 4 characters ("4.62", "4.63"), None if no reply
    model: tuple[int, ...]
    monitor: int | None           # the monitor's version, None if it didn't answer (stock EOS)
    gates: int | None             # the gate table's address
    reserved: tuple[int, int] | None    # the RAM block reserved for uploaded code: (base, size)

    @property
    def is_e6400(self) -> bool:
        return self.model == p.E6400_MODEL


def _ask(e: E6400, msg, op: int, timeout: float | None = None) -> list[int]:
    e.send(msg)
    m = e.wait_for(lambda m: p.mon_reply(m, e.device) is not None, timeout)
    got, payload = p.mon_reply(m, e.device)
    if got == p.MON_ERROR:
        raise MonitorError(f"the monitor refused op {payload[0] if payload else '?'} (55 60 7F)")
    if got != op:
        raise MonitorError(f"the monitor answered op {got:#x}, not {op:#x}")
    return payload


def ping(e: E6400, timeout: float = PING_TIMEOUT) -> tuple[int, int] | None:
    """(monitor version, gate table address), or None if nothing answers (stock EOS)."""
    try:
        payload = _ask(e, p.mon_ping(e.device), p.MON_PING, timeout)
    except RemoteError:
        return None
    return payload[0], p.from7(payload[1:6])


def require(e: E6400) -> None:
    if ping(e) is None:
        raise MonitorError("the monitor didn't answer: this needs EOS 4.63 (e6400/eos-4.63.md)")


def version(e: E6400) -> Version:
    ident = e.identity()
    software, model = ident if ident else (None, ())
    pg = ping(e)
    reserved = None
    if pg:
        w = peek(e, pg[1] + p.MON_RESERVED, 8)
        base, size = int.from_bytes(w[:4], "big"), int.from_bytes(w[4:], "big")
        reserved = (base, size) if size else None
    return Version(software, model, pg[0] if pg else None, pg[1] if pg else None, reserved)


def peek(e: E6400, addr: int, n: int, progress=None) -> bytes:
    """n bytes from addr. Peek reads anything: I/O can have side effects, and an unmapped address bus-errors (the
    unit then stops until it is switched off and on)."""
    out = bytearray()
    while len(out) < n:
        k = min(p.MON_MAX_PEEK, n - len(out))
        a = addr + len(out)
        payload = _ask(e, p.mon_peek(e.device, a, k), p.MON_PEEK)
        if p.from7(payload[:5]) != a or p.from7(payload[5:7]) != k or len(payload) != 7 + 2 * k:
            raise MonitorError(f"peek {a:#x}: the reply doesn't match the request")
        out += p.from_nibbles(payload[7:])
        if progress:
            progress(len(out), n)
    return bytes(out)


def poke(e: E6400, addr: int, data: bytes, progress=None) -> int:
    """Write data at addr, checked message by message; returns the number of messages. The unit refuses addresses
    below 0x200000 (flash, boot ROM) and past 0xFFFFFF."""
    if addr < p.MON_POKE_FLOOR or addr + len(data) > p.MON_TOP:
        raise MonitorError(f"poke {addr:#x}: outside {p.MON_POKE_FLOOR:#x}-{p.MON_TOP - 1:#x}")
    done = msgs = 0
    while done < len(data):
        chunk = data[done:done + p.MON_MAX_POKE]
        a = addr + done
        payload = _ask(e, p.mon_poke(e.device, a, chunk), p.MON_POKE)
        if p.from7(payload[:5]) != a or payload[7] != sum(chunk) & 0x7F:
            raise MonitorError(f"poke {a:#x}: the sum read back is {payload[7]:#x}, not {sum(chunk) & 0x7F:#x}")
        done, msgs = done + len(chunk), msgs + 1
        if progress:
            progress(done, len(data))
    return msgs


def call(e: E6400, addr: int, args=(), timeout: float | None = None) -> int:
    """Run the code at addr as `int f(u8 *msg, int len)` (args are 7-bit bytes in msg after the address); its d0."""
    return p.from7(_ask(e, p.mon_call(e.device, addr, list(args)), p.MON_CALL, timeout))


def gate_address(name: str) -> int:
    return p.MON_GATES + p.MON_GATE[name]


def gate_get(e: E6400, name: str) -> int:
    return int.from_bytes(peek(e, gate_address(name), 4), "big")


def gate(e: E6400, name: str, target: int | None) -> int:
    """Point a gate at target (None or 0: off) and read it back. Names: ext (55 61-6F), clock, spp, panel, wheel."""
    poke(e, gate_address(name), (target or 0).to_bytes(4, "big"))
    return gate_get(e, name)


def hexdump(addr: int, data: bytes) -> list[str]:
    out = []
    for i in range(0, len(data), 16):
        row = data[i:i + 16]
        h = " ".join(f"{b:02X}" for b in row[:8]) + ("  " + " ".join(f"{b:02X}" for b in row[8:]) if len(row) > 8 else "")
        out.append(f"{addr + i:08X}  {h}")
    return out


# ---------------------------------------------------------------------------------------------- extensions

def ext_status(e: E6400, name: str) -> str:
    """"installed", "uploaded, gate elsewhere", or "not installed"."""
    x = EXTENSIONS[name]
    if peek(e, x.BASE, len(x.CODE)) != x.CODE:
        return "not installed"
    return "installed" if gate_get(e, x.GATE) == x.BASE else "uploaded, gate elsewhere"


def ext_install(e: E6400, name: str, progress=None) -> bool:
    """Upload an extension and point its gate at it, unless it is there already; True if it uploaded."""
    x = EXTENSIONS[name]
    if gate_get(e, x.GATE) == x.BASE and peek(e, x.BASE, len(x.CODE)) == x.CODE:
        return False
    gate(e, x.GATE, None)                            # off while the code changes under it
    poke(e, x.BASE, x.CODE, progress)
    if peek(e, x.BASE, len(x.CODE)) != x.CODE:
        raise MonitorError(f"{name} doesn't read back as uploaded")
    if gate(e, x.GATE, x.BASE) != x.BASE:
        raise MonitorError(f"gate {x.GATE} didn't take {name}")
    return True


def ext_remove(e: E6400, name: str) -> None:
    """Turn an extension's gate off (the code stays in RAM until power-off)."""
    x = EXTENSIONS[name]
    if gate_get(e, x.GATE) == x.BASE:
        gate(e, x.GATE, None)


# ---------------------------------------------------------------------------------------------- samples on 4.63

def sound_read(e: E6400, addr: int, n: int, progress=None) -> bytes:
    """n bytes of sound memory from byte address addr, by sread (install it first); each request's blocks and sum
    are checked."""
    out = bytearray()
    while len(out) < n:
        k = min(sread.MAX, n - len(out))
        a = addr + len(out)
        e.send(sread.request(e.device, a, k))
        blocks: dict[int, bytes] = {}
        total = None
        while total is None:
            try:
                m = e.wait_for(lambda m: sread.reply(m, e.device) is not None, SREAD_WAIT)
            except RemoteError:
                raise MonitorError(f"sread at {a:#x}: no reply. Is sread installed (e64 ext install sread)?") from None
            kind, value = sread.reply(m, e.device)
            if kind == sread.REFUSED:
                raise MonitorError(f"sread refused {k} bytes at {a:#x}")
            if kind == sread.DATA:
                blocks[value[0]] = value[1]
            else:
                total = value
        want = (k + sread.BLOCK - 1) // sread.BLOCK
        if sorted(blocks) != list(range(want)):
            raise MonitorError(f"sread at {a:#x}: blocks {sorted(blocks)} of {want}")
        data = b"".join(blocks[i][:min(sread.BLOCK, k - i * sread.BLOCK)] for i in range(want))
        if sum(data) & 0xFFFFFFFF != total:
            raise MonitorError(f"sread at {a:#x}: the data doesn't add up to the unit's sum. If the Create Sample "
                               "page is open, leave it (its meters use the same host port) and try again")
        out += data
        if progress:
            progress(len(out), n)
    return bytes(out)


def sample_header(e: E6400, n: int) -> dict | None:
    """Sample n's RAM header as numbers, or None if there is no sample n. start, end, loop_start, loop_end, base:
    [left, right] (byte offsets; base is the channel's sound-memory address); rate (Hz); flags; stereo."""
    if not 0 <= n < 1000:
        raise MonitorError("samples are numbered 0-999")
    ptr = int.from_bytes(peek(e, p.SAMPLE_PTRS + 4 * n, 4), "big")
    if not ptr:
        return None
    h = peek(e, ptr, p.SAMPLE_HDR_LEN)
    H = p.SAMPLE_HDR

    def pair(off: int) -> list[int]:
        return [int.from_bytes(h[off:off + 4], "big"), int.from_bytes(h[off + 4:off + 8], "big")]
    out = {"address": ptr, "name": h[:16].decode("latin-1").rstrip(), "start": pair(H["start"]),
           "end": pair(H["end"]), "loop_start": pair(H["loop_start"]), "loop_end": pair(H["loop_end"]),
           "base": pair(H["base"]), "rate": int.from_bytes(h[H["rate"]:H["rate"] + 4], "big"), "flags": h[H["flags"]]}
    out["loop"] = bool(out["flags"] & 0xC0)
    out["stereo"] = out["base"][1] != out["base"][0]     # a mono sample repeats its left side as the right (measured)
    return out


def fetch_sample(e: E6400, n: int, channel: int = 0, progress=None) -> Sampled:
    """Sample n's channel (0 = left or mono) by sread, exactly as stored. Installs sread if needed."""
    h = sample_header(e, n)
    if h is None:
        raise MonitorError(f"no sample {n}")
    if channel and not h["stereo"]:
        raise MonitorError(f"sample {n} is mono")
    ext_install(e, "sread")
    start, end = h["start"][channel], h["end"][channel]
    data = sound_read(e, h["base"][channel] + start, end - start + 2, progress)
    words = [int.from_bytes(data[i:i + 2], "big", signed=True) for i in range(0, len(data), 2)]
    loop = None
    if h["loop"]:
        loop = ((h["loop_start"][channel] - start) // 2, (h["loop_end"][channel] - start) // 2)
    return Sampled(n, h["rate"], words, loop, h["name"])


def set_rate(e: E6400, n: int, rate: int) -> None:
    """Write sample n's rate (Hz) into its RAM header (a Sample Dump upload stores 44,100 as 44,099)."""
    ptr = int.from_bytes(peek(e, p.SAMPLE_PTRS + 4 * n, 4), "big")
    if not ptr:
        raise MonitorError(f"no sample {n}")
    poke(e, ptr + p.SAMPLE_HDR["rate"], rate.to_bytes(4, "big"))
