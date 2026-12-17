"""sread: read sound memory fast on 4.63 (about 2,600 bytes a second, 6.5x MIDI Sample Dump; measured).

The routine (`sread.s`, ours) is uploaded to BASE in the reserved RAM and set as the `55 61` handler (gate "ext").
It reads up to 16 KB of sound memory per request through the voice chip's host port and streams it back in
252-byte blocks packed 7-in-8, then the 32-bit sum of the bytes. Leave the Create Sample page first: its input
meters use the same host port.
"""
from __future__ import annotations

from .. import protocol as p

NAME = "sread"
VERSION = 1
ABOUT = "fast sound-memory read (55 61)"
SOURCE = "sread.s"
GATE = "ext"
BASE = 0xF7BA00
CMD = 0x61
BLOCK, MAX = 252, 16384
DATA, END, REFUSED = 0x40, 0x41, 0x7F
CODE = bytes.fromhex(
    "4e56fda848e73f38246e00080cae0000000b000c6600012c0c2a006100016600014c43ea0007720561000186280043ea000a7203"
    "6100017a2a00670001060c8500004000620000fc7c007e0024050c82000000fc6306243c000000fc41eefda8703f429851c8fffc"
    "2f02200408c0001e2f00486efda84eb90010e17c4fef000c41eefda82002538072001218de8151c8fff847eefeb016fc001816fc"
    "002116f900f065bd16fc005516fc006116fc004020060200007f16c02006ee880200007f16c041eefda826025c8386fc00075343"
    "224b528b720070001698089b0007670201c152000c00000766ee128151cbffe216fc00f7610000804a806b000072d8829a825286"
    "4a856600ff4447eefeb016fc001816fc002116f900f065bd16fc005516fc006116fc0041720420070200007f16c0ee8f51c9fff4"
    "16fc00f761000038602c47eefeb016fc001816fc002116f900f065bd16fc005516fc006116fc007f421b16fc00f76100000e6002"
    "70004cdf1cfc4e5e4e75200b41eefeb09088223c00800000207900f065ce2610d6800c8300000ed86308538166ea70ff4e752f00"
    "486efeb04eb90011249e508f70004e757000ef888021534166f84e75"
)


def request(device: int, addr: int, n: int) -> list[int]:
    return p.editor(device, CMD, *p.v7(addr, 5), *p.v7(n, 3))


def reply(m, device):
    """(DATA, (k, bytes)), (END, sum) or (REFUSED, None) if m is an sread reply from this unit; else None."""
    m = list(m)
    if not (p.is_editor(m, device, CMD) and len(m) >= 8 and m[-1] == 0xF7):
        return None
    kind = m[6]
    if kind == DATA and len(m) >= 10:
        return kind, (p.from7(m[7:9]), p.unpack7(m[9:-1]))
    if kind == END and len(m) == 13:
        return kind, p.from7(m[7:12])
    if kind == REFUSED:
        return kind, None
    return None
