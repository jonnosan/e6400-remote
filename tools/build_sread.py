#!/usr/bin/env python3
"""Assemble e64/ext/sread.s at its load address and check it against the bytes in e64/ext/sread.py.

Needs GNU binutils for m68k (`m68k-elf-as`, `-ld`, `-objcopy`; Homebrew: `brew install m68k-elf-binutils`).
Exit status 0 when they match; `--hex` prints the assembled bytes.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from e64.ext import sread  # noqa: E402


def assemble(src: str, base: int) -> bytes:
    tools = {t: shutil.which(f"m68k-elf-{t}") for t in ("as", "ld", "objcopy")}
    missing = [f"m68k-elf-{t}" for t, p in tools.items() if not p]
    if missing:
        raise SystemExit(f"not found: {', '.join(missing)}")
    with tempfile.TemporaryDirectory() as d:
        s, o, e, b = (Path(d) / n for n in ("a.s", "a.o", "a.elf", "a.bin"))
        s.write_text(f"\t.cpu 68020\n\t.text\n{src}\n")
        subprocess.run([tools["as"], "-o", str(o), str(s)], check=True)
        subprocess.run([tools["ld"], "-Ttext", f"{base:#x}", "-e", f"{base:#x}", "-o", str(e), str(o)], check=True)
        subprocess.run([tools["objcopy"], "-O", "binary", "-j", ".text", str(e), str(b)], check=True)
        return b.read_bytes()


def main() -> int:
    code = assemble((ROOT / "e64/ext/sread.s").read_text(), sread.BASE)
    if "--hex" in sys.argv:
        print(code.hex())
    if code == sread.CODE:
        print(f"sread.s assembles to the {len(code)} bytes in sread.py")
        return 0
    print(f"sread.s assembles to {len(code)} bytes that differ from sread.py's {len(sread.CODE)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
