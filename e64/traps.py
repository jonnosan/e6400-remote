"""Known one-way traps for remote control, checked before keys are pressed.

The tool can't read the screen's text, so it goes by the keys: those of one command, and (in `panel`) the ones
pressed in the session so far.
"""
from __future__ import annotations

DIAGNOSTICS = ("Diagnostics", ["master", "f1", "f5"],
               "this leads into Diagnostics (Master > Utils > Tests). A running test ignores all remote input: a "
               "script can start one but not stop it; only the unit's own panel can. The RAM test also erases every "
               "sample and preset in RAM.")
CREATE_SAMPLE = ("Create Sample", ["sample_manage", "f3"],
                 "this opens Create Sample. Its input meters use the voice chip's host port, as the fast fetch (sread) "
                 "does: leave the page (EXIT) before fetching samples on 4.63.")
TRAPS = [DIAGNOSTICS, CREATE_SAMPLE]


def check(keys: list[str]) -> list[str]:
    """Warnings for key sequences (names) that contain a known trap's keys in order, one after another."""
    keys = [k.lower() for k in keys]
    out = []
    for name, seq, text in TRAPS:
        if any(keys[i:i + len(seq)] == seq for i in range(len(keys) - len(seq) + 1)):
            out.append(text)
    return out
