"""Extensions: routines of ours that the host uploads into a 4.63 unit's reserved RAM and hooks into a gate.

Nothing is flashed: an extension lasts until the unit is switched off. Each one is a module here with NAME,
VERSION, BASE (its load address), GATE (the gate it takes), CODE (its bytes), ABOUT (one line) and SOURCE (its
assembly file next to it).
"""
from __future__ import annotations

from . import sread

EXTENSIONS = {sread.NAME: sread}
