"""The unit's 240 x 64 screen: decode a `51` reply, draw it as text-mode pixel art or a PNG. Standard library only.

No text is read off the screen: that would need E-mu's fonts, which this project doesn't use.
"""
from __future__ import annotations

import hashlib
import struct
import zlib

from .protocol import u14

QUADS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"           # 2 x 2 pixels per character, bit 1 top left, 2 top right, 4 and 8 below


class ScreenError(ValueError):
    pass


def decode(s: bytes) -> list[list[int]]:
    """A screen reply's body (`01 01`, x, y, w, h as 14-bit pairs, then 7 pixels a byte, MSB first, row by row)
    -> rows of pixels, 1 = dark."""
    if len(s) < 10 or s[:2] != b"\x01\x01":
        raise ScreenError("not a screen dump")
    x, y, w, h = (s[2 + 2 * k] | s[3 + 2 * k] << 7 for k in range(4))
    bits = [(b >> (6 - k)) & 1 for b in s[10:] for k in range(7)]
    if not w or not h or len(bits) < w * h:
        raise ScreenError(f"screen dump too short: {len(bits)} bits for {w}x{h}")
    return [bits[r * w:(r + 1) * w] for r in range(h)]


def encode(rows: list[list[int]]) -> bytes:
    """decode()'s inverse (the simulator uses it)."""
    h, w = len(rows), len(rows[0])
    bits = [b for r in rows for b in r]
    bits += [0] * (-len(bits) % 7)
    data = bytes(int("".join(map(str, bits[i:i + 7])), 2) for i in range(0, len(bits), 7))
    return bytes([1, 1]) + b"".join(bytes(u14(v)) for v in (0, 0, w, h)) + data


def art(rows: list[list[int]], ascii_only: bool = False, frame: bool = True) -> str:
    """Pixel art for a terminal: 2 x 2 pixels a character (120 x 32 for the whole screen). ascii_only: '#' where
    any of the four is dark."""
    h, w = len(rows), len(rows[0])
    px = lambda x, y: rows[y][x] if x < w and y < h else 0          # noqa: E731
    lines = []
    for y in range(0, h, 2):
        cells = [px(x, y) | px(x + 1, y) << 1 | px(x, y + 1) << 2 | px(x + 1, y + 1) << 3 for x in range(0, w, 2)]
        lines.append("".join(("#" if c else " ") if ascii_only else QUADS[c] for c in cells))
    if not frame:
        return "\n".join(lines)
    edge = ("+" + "-" * (w // 2) + "+") if ascii_only else None
    top, bot, side = (edge, edge, "|") if ascii_only else ("┌" + "─" * (w // 2) + "┐", "└" + "─" * (w // 2) + "┘", "│")
    return "\n".join([top] + [side + ln + side for ln in lines] + [bot])


def png(rows: list[list[int]], scale: int = 3) -> bytes:
    """A PNG: dark pixels in an LCD blue on a pale ground."""
    w, h = len(rows[0]) * scale, len(rows) * scale
    ink, paper = (0x3C, 0x46, 0xB4), (0xF4, 0xF6, 0xE4)
    raw = bytearray()
    for r in rows:
        line = b"\x00" + b"".join(bytes(ink if v else paper) * scale for v in r)
        raw += line * scale

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def packed(rows: list[list[int]]) -> bytes:
    """8 pixels a byte, MSB first, row by row (1,920 bytes for the whole screen): the navigation log's form."""
    return bytes(int("".join(map(str, rows[r][c:c + 8])).ljust(8, "0"), 2)
                 for r in range(len(rows)) for c in range(0, len(rows[0]), 8))


def screen_id(rows: list[list[int]]) -> str:
    """The first 16 hex digits of the packed pixels' SHA-256: equal screens, equal ids."""
    return hashlib.sha256(packed(rows)).hexdigest()[:16]
