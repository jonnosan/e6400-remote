"""WAV files in and out, standard library only: 16-bit PCM (24- and 8-bit read too), with the loop in a `smpl`
chunk."""
from __future__ import annotations

import struct
import wave
from pathlib import Path


def write(path, data: list[int], rate: int, loop: tuple[int, int] | None = None) -> None:
    """Mono 16-bit frames to a WAV; a loop (start, end frame) goes in a smpl chunk."""
    path = Path(path)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(data)}h", *data))
    if loop:
        smpl = struct.pack("<9I", 0, 0, round(1e9 / rate), 60, 0, 0, 0, 1, 0)
        smpl += struct.pack("<6I", 0, 0, loop[0], loop[1], 0, 0)
        raw = bytearray(path.read_bytes())
        raw += b"smpl" + struct.pack("<I", len(smpl)) + smpl
        raw[4:8] = struct.pack("<I", len(raw) - 8)
        path.write_bytes(bytes(raw))


def _loop(raw: bytes) -> tuple[int, int] | None:
    i = 12
    while i + 8 <= len(raw):
        cid, size = raw[i:i + 4], struct.unpack("<I", raw[i + 4:i + 8])[0]
        if cid == b"smpl" and size >= 60:
            body = raw[i + 8:i + 8 + size]
            if struct.unpack("<I", body[28:32])[0]:
                start, end = struct.unpack("<II", body[44:52])
                return start, end
        i += 8 + size + (size & 1)
    return None


def read(path, channel: int = 0) -> tuple[list[int], int, tuple[int, int] | None]:
    """(16-bit frames of one channel, rate, loop or None)."""
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if channel >= ch:
        raise ValueError(f"{path} has {ch} channel(s)")
    step = ch * width
    if width == 2:
        data = [struct.unpack_from("<h", raw, i * step + channel * 2)[0] for i in range(n)]
    elif width == 3:
        data = [int.from_bytes(raw[i * step + channel * 3:i * step + channel * 3 + 3], "little", signed=True) >> 8
                for i in range(n)]
    elif width == 1:
        data = [(raw[i * step + channel] - 128) << 8 for i in range(n)]
    else:
        raise ValueError(f"{path}: {8 * width}-bit WAVs aren't read")
    return data, rate, _loop(Path(path).read_bytes())
