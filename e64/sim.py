"""A simulated E6400 for the tests and for trying the commands with no unit (`--port sim`, `--port sim:4.62`).

It answers as a unit was measured to: the editor (parameters kept per preset/voice/zone, held to their ranges,
names, new voice), the remote panel (a session; keys move between pages; the screen is sent only in an open
session; keys pressed get no reply), Device Inquiry, MIDI Sample Dump both ways (a received sample is stored one
word late; a dump sends it as stored), and on "4.63" the monitor (peek, poke, call,
gates; RAM 0xF00000-0xFFFFFF only) and the sread extension once it is uploaded and gated.

Modelled, not measured: the pages are a small subset, drawn with this file's own 3 x 5 font (not the unit's);
once a Diagnostics test runs the sim answers nothing more (as the unit); on the Create Sample page sread's data
comes back damaged (the unit's input meters use the same host port; what exactly happens there isn't measured).
"""
from __future__ import annotations

from collections import deque

from . import protocol as p
from .ext import sread as sread_ext
from .screen import encode

LAST_ID = 270                                # parameter ids above this get no reply
DEFAULTS = {44: 72, 47: 127, 51: 127, 83: 255, 185: 3, 186: 1, 199: 2}      # in an erased bank, where not 0
LIMITS = {0: (-24, 24), 1: (-96, 10), 38: (0, 999), 39: (-96, 10), 40: (-64, 63), 42: (-64, 64), 44: (0, 127),
          45: (0, 127), 47: (0, 127), 49: (0, 127), 51: (0, 127), 63: (0, 127), 64: (0, 8), 65: (0, 8),
          69: (0, 3), 83: (0, 255), 84: (0, 127)}
RAM_BASE, RAM_SIZE = 0xF00000, 0x100000
RESERVED_BASE, RESERVED_SIZE = 0xF7B510, 0x8000
MONITOR_VERSION = 1
HEADERS = 0xFE10A0                           # sample n's RAM header: HEADERS + 0x5C n

# ---- pages: title, soft keys, and where keys lead
PAGES = {
    "main": ("MAIN", ["", "", "", "", "", ""]),
    "master": ("MASTER", ["UTILS", "BANK", "SETUP", "", "SEQ", "MIDI"]),
    "master_utils": ("MASTER", ["ASNKY", "CHVOL", "TONES", "RECAL", "TESTS", "ABOUT"]),
    "tests": ("DIAGNOSTICS", ["", "", "", "", "", "OK"]),
    "test_running": ("TEST RUNNING", ["", "", "", "", "", ""]),
    "preset_manage": ("PRESET MANAGE", ["UTILS", "NAME", "NEW", "COPY", "EXPORT", "INFO"]),
    "preset_edit": ("PRESET EDIT", ["UTILS", "SZONE", "GLOBAL", "LINKS", "VOICES", "EDITVCE"]),
    "sample_manage": ("SAMPLE MANAGE", ["UTILS", "NAME", "NEW", "PLACE", "EXPORT", "INFO"]),
    "create_sample": ("CREATE SAMPLE", ["", "", "", "", "ARM", ""]),
    "sample_edit": ("SAMPLE EDIT", ["UTILS", "TOOLS1", "TOOLS2", "TOOLS3", "TOOLS4", ""]),
    "disk": ("DISK", ["UTILS", "BROWSE", "VIEW", "LOAD", "SAVE", "INFO"]),
}
MODULE_KEYS = {"master": "master", "preset_manage": "preset_manage", "preset_edit": "preset_edit",
               "sample_manage": "sample_manage", "sample_edit": "sample_edit", "disk": "disk"}
SOFT = {"master": {"f1": "master_utils"}, "master_utils": {"f5": "tests"}, "tests": {"f6": "test_running"},
        "sample_manage": {"f3": "create_sample"}}

FONT = {  # 3 x 5, ours: each glyph is five rows of three bits
    "A": "010101111101101", "B": "110101110101110", "C": "011100100100011", "D": "110101101101110",
    "E": "111100110100111", "F": "111100110100100", "G": "011100101101011", "H": "101101111101101",
    "I": "111010010010111", "J": "001001001101010", "K": "101101110101101", "L": "100100100100111",
    "M": "101111111101101", "N": "110101101101101", "O": "010101101101010", "P": "110101110100100",
    "Q": "010101101110011", "R": "110101110101101", "S": "011100010001110", "T": "111010010010010",
    "U": "101101101101111", "V": "101101101101010", "W": "101101111111101", "X": "101101010101101",
    "Y": "101101010010010", "Z": "111001010100111", "0": "111101101101111", "1": "010110010010111",
    "2": "110001010100111", "3": "110001010001110", "4": "101101111001001", "5": "111100110001110",
    "6": "011100111101111", "7": "111001010010010", "8": "111101111101111", "9": "111101111001110",
    " ": "000000000000000", ".": "000000000000010", ":": "000010000010000", "-": "000000111000000",
}


def draw_text(rows, x, y, text, scale=1, ink=1):
    for ch in text.upper():
        g = FONT.get(ch, FONT[" "])
        for r in range(5):
            for c in range(3):
                if g[3 * r + c] == "1":
                    for dy in range(scale):
                        for dx in range(scale):
                            yy, xx = y + r * scale + dy, x + c * scale + dx
                            if 0 <= yy < len(rows) and 0 <= xx < len(rows[0]):
                                rows[yy][xx] = ink
        x += 4 * scale


def page_rows(title: str, soft: list[str], body: list[str] = ()) -> list[list[int]]:
    rows = [[0] * 240 for _ in range(64)]
    draw_text(rows, 4, 3, title, scale=2)
    for i, line in enumerate(body):
        draw_text(rows, 4, 18 + 7 * i, line)
    for i, label in enumerate(soft):
        x0 = 40 * i
        for x in range(x0 + 1, x0 + 39):
            rows[53][x] = 1
        for y in range(53, 64):
            rows[y][x0 + 1] = rows[y][x0 + 38] = 1
        draw_text(rows, x0 + 20 - 2 * len(label), 56, label)
    return rows


def demo_waves() -> dict[int, tuple[str, list[int], tuple[int, int] | None]]:
    """Two short samples the simulator starts with: a sine and a looped saw (0.1 s each at 44.1 kHz)."""
    import math
    sine = [round(12000 * math.sin(2 * math.pi * 440 * i / 44100)) for i in range(4410)]
    saw = [round(16000 * ((i * 110 / 44100) % 1.0 * 2 - 1)) for i in range(4410)]
    return {1: ("Sim Sine 440", sine, None), 2: ("Sim Saw 110", saw, (401, 4409))}


class SimE6400:
    def __init__(self, device: int = 0, os: str = "4.63", demo: bool = True):
        self.dev, self.os = device, os
        self.out: deque = deque()
        self.sent: list[list[int]] = []
        self.session_open, self.page, self.keys = False, "main", []
        self.params: dict = {}
        self.sel = [0, 0, None]
        self.names: dict[int, str] = {}
        self.preset_names = {0: "Untitled Preset"}
        self.voices = {0: 1}
        self.ram = bytearray(RAM_SIZE)
        g = p.MON_GATES - RAM_BASE + p.MON_RESERVED
        self.ram[g:g + 8] = RESERVED_BASE.to_bytes(4, "big") + RESERVED_SIZE.to_bytes(4, "big")
        self.io: dict[int, int] = {}
        self.calls: dict = {}                    # {address: fn(msg, len) -> d0} for call and the gates
        self.sound = bytearray()                 # sound memory
        self.incoming = None                     # a Sample Dump arriving: [n, frames, rate, loop, words]
        self.dumping: deque | None = None
        if demo:
            for n, (name, words, loop) in demo_waves().items():
                self.put_sample(n, words, 44100, loop, name)

    # ---- the port side
    def reply(self, msg) -> None:
        self.out.append(list(msg))

    def get_message(self):
        return (self.out.popleft(), 0.0) if self.out else None

    def send_message(self, msg) -> None:
        msg = list(msg)
        self.sent.append(msg)
        if self.page == "test_running":          # a running Diagnostics test reads only its own panel
            return
        if p.is_editor(msg, self.dev) or p.is_editor(msg, 0x7F):
            for r in self.editor(msg):
                self.reply(r)
        elif msg[:3] == [0xF0, p.EMU, p.PANEL] and len(msg) > 6:
            self.panel(msg)
        elif msg[:2] == [0xF0, 0x7E] and len(msg) >= 6 and msg[2] in (self.dev, 0x7F):
            if msg[3:5] == [0x06, 0x01]:
                self.reply([0xF0, 0x7E, self.dev, 0x06, 0x02, p.EMU, *p.E6400_MODEL, *self.os[:4].encode(), 0xF7])
            else:
                self.sds(msg)

    # ---- the remote panel
    def panel(self, m) -> None:
        dd, ss, cmd = m[3], m[4], m[5]
        if cmd == p.PANEL_OPEN:
            self.session_open = True
            self.reply([0xF0, p.EMU, p.PANEL, ss, dd, 0x7F, 0x11, 0x00, 0x08, 0xF7])
        elif cmd == p.PANEL_CLOSE:
            self.session_open = False
        elif cmd == p.PANEL_KEY and len(m) > 9 and m[8] == 1:
            code = m[6] | m[7] << 7
            self.keys.append(code)
            self.key_pressed(p.KEY_NAMES.get(code, str(code)))
        elif cmd == p.PANEL_SCREEN and self.session_open:
            self.reply([0xF0, p.EMU, p.PANEL, dd, ss, p.PANEL_SCREEN_REPLY, *encode(self.screen_rows()), 0xF7])

    def key_pressed(self, name: str) -> None:
        if name == "exit":
            self.page = "master" if self.page == "master_utils" else "main"
        elif name in MODULE_KEYS:
            self.page = "main" if self.page == MODULE_KEYS[name] else MODULE_KEYS[name]
        else:
            self.page = SOFT.get(self.page, {}).get(name, self.page)

    def screen_rows(self) -> list[list[int]]:
        title, soft = PAGES[self.page]
        body = []
        if self.page == "main":
            body = [f"P{self.sel[0]:03d} {self.preset_names.get(self.sel[0], 'EMPTY PRESET')}"]
        return page_rows(title, soft, body)

    # ---- the editor
    def _key(self, pid):
        return (self.sel[0], self.sel[1], self.sel[2] if p.is_zone_param(pid) else None)

    def editor(self, m) -> list:
        cmd = m[5]
        if self.os == "4.63" and cmd == p.C_MONITOR:
            return self.monitor(m)
        if self.os == "4.63" and 0x61 <= cmd <= 0x6F:
            target = self.gate("ext")
            if target == sread_ext.BASE and self.read(target, len(sread_ext.CODE)) == sread_ext.CODE:
                return self.sread(m)
            fn = self.calls.get(target)
            return (fn(m[4:], len(m) - 4) or []) if fn else []
        n = m[6] | m[7] << 7 if len(m) > 8 else 0
        if cmd == p.C_PARAM and len(m) > 11:
            pid, v = m[7] | m[8] << 7, p.s14(m[9], m[10])
            if pid == p.P_PRESET:
                self.sel = [v, 0, None]
            elif pid == p.P_VOICE:
                self.sel[1:] = [v, None]
            elif pid == p.P_ZONE:
                self.sel[2] = v
            else:
                lo, hi = LIMITS.get(pid, (v, v))
                self.params[(self._key(pid), pid)] = max(lo, min(hi, v))
        elif cmd == p.C_PARAM_REQUEST and len(m) > 9:
            pid = m[7] | m[8] << 7
            if pid > LAST_ID:
                return []
            v = {p.P_PRESET: self.sel[0], p.P_VOICE: self.sel[1], p.P_ZONE: self.sel[2] or 0}.get(pid)
            if v is None:
                v = self.params.get((self._key(pid), pid), DEFAULTS.get(pid, 0))
            return [p.editor(self.dev, p.C_PARAM, 0x02, *p.u14(pid), *p.u14(v), 0x7F)]
        elif cmd == p.C_SAMPLE_NAME + 1:
            name = self.names.get(n, "Empty Sample")
            return [p.editor(self.dev, p.C_SAMPLE_NAME, m[6], m[7], *name.ljust(16).encode("latin-1"))]
        elif cmd == p.C_PRESET_NAME + 1:
            name = self.preset_names.get(n, "Empty Preset")
            return [p.editor(self.dev, p.C_PRESET_NAME, m[6], m[7], *name.ljust(16).encode("latin-1"))]
        elif cmd == p.C_SAMPLE_NAME:
            self.names[n] = bytes(m[8:-1]).decode("latin-1").rstrip()
        elif cmd == p.C_PRESET_NAME:
            self.preset_names[n] = bytes(m[8:-1]).decode("latin-1").rstrip()
        elif cmd == p.C_NEW_VOICE:
            self.voices[n] = self.voices.get(n, 0) + 1
        return []

    # ---- samples: kept as EOS keeps them, a header in RAM and 16-bit big-endian data in sound memory
    def put_sample(self, n: int, words, rate: int = 44100, loop=None, name: str | None = None) -> None:
        """Sample n (mono), loop (start, end) in frames."""
        self.sound += b"\0" * 0x5C
        base = len(self.sound)
        self.sound += b"".join(int(w & 0xFFFF).to_bytes(2, "big") for w in words)
        h = bytearray(p.SAMPLE_HDR_LEN)
        name = name if name is not None else f"Sample {n:03d}"
        h[:16] = name.ljust(16).encode("latin-1")[:16]
        H = p.SAMPLE_HDR
        for side in (0, 4):                      # a mono sample repeats its left side as the right (measured)
            h[H["end"] + side:H["end"] + side + 4] = (2 * (len(words) - 1)).to_bytes(4, "big")
            h[H["base"] + side:H["base"] + side + 4] = base.to_bytes(4, "big")
            if loop:
                h[H["loop_start"] + side:H["loop_start"] + side + 4] = (2 * loop[0]).to_bytes(4, "big")
                h[H["loop_end"] + side:H["loop_end"] + side + 4] = (2 * loop[1]).to_bytes(4, "big")
        if loop:
            h[H["flags"]] |= 0x40
        h[H["rate"]:H["rate"] + 4] = rate.to_bytes(4, "big")
        addr = HEADERS + p.SAMPLE_HDR_LEN * n
        self.write(addr, bytes(h))
        self.write(p.SAMPLE_PTRS + 4 * n, addr.to_bytes(4, "big"))
        self.names[n] = name

    def get_sample(self, n: int):
        """(words, rate, loop) of sample n, or None."""
        ptr = int.from_bytes(self.read(p.SAMPLE_PTRS + 4 * n, 4), "big")
        if not ptr:
            return None
        h, H = self.read(ptr, p.SAMPLE_HDR_LEN), p.SAMPLE_HDR
        long = lambda off: int.from_bytes(h[off:off + 4], "big")         # noqa: E731
        base, end = long(H["base"]), long(H["end"])
        raw = self.sound[base:base + end + 2]
        words = [int.from_bytes(raw[i:i + 2], "big", signed=True) for i in range(0, len(raw), 2)]
        loop = (long(H["loop_start"]) // 2, long(H["loop_end"]) // 2) if h[H["flags"]] & 0xC0 else None
        return words, long(H["rate"]), loop

    def sds(self, m) -> None:
        sub = m[3]
        if sub == p.SDS_HEADER:
            h = p.sds_parse_header(m)
            rate = round(1e9 / h["period"])                  # whole ns: 44,100 Hz arrives as 44,099
            self.incoming = [h["n"], h["frames"], rate, h["loop"], []]
            self.reply(p.sds_handshake(self.dev, p.SDS_ACK, 0))
        elif sub == p.SDS_PACKET and self.incoming:
            n, frames, rate, loop, words = self.incoming
            words += [w - 0x8000 for w in p.sds_packet_words(m)]
            if len(words) >= frames:
                got = words[:frames]
                late = [0, 0] + got[1:frames - 3] + [0, 0]  # stored one word late; first two 0, last two lost
                self.put_sample(n, late[:frames], rate, loop, name=self.names.get(n, "Untitled"))
                self.incoming = None
            self.reply(p.sds_handshake(self.dev, p.SDS_ACK, m[4]))
        elif sub == p.SDS_REQUEST:
            n = m[4] | m[5] << 7
            s = self.get_sample(n)
            if s is None:
                self.reply(p.sds_handshake(self.dev, p.SDS_CANCEL, 0))
                return
            words, rate, loop = s
            data = [(w + 0x8000) & 0xFFFF for w in words]
            self.reply(p.sds_header(self.dev, n, rate, len(data), loop))
            self.dumping = deque(p.sds_packet(self.dev, k, data[i:i + p.SDS_WORDS])
                                 for k, i in enumerate(range(0, len(data), p.SDS_WORDS)))
            if self.dumping:                                    # the unit doesn't wait for the ACK: nor does this
                self.reply(self.dumping.popleft())
        elif sub == p.SDS_ACK and self.dumping:
            self.reply(self.dumping.popleft())
        elif sub == p.SDS_CANCEL:
            self.dumping = None

    # ---- 4.63
    def gate(self, name: str) -> int:
        return int.from_bytes(self.read(p.MON_GATES + p.MON_GATE[name], 4), "big")

    def read(self, addr: int, n: int) -> bytes:
        return bytes(self.ram[a - RAM_BASE] if RAM_BASE <= a < RAM_BASE + RAM_SIZE else self.io.get(a, 0)
                     for a in range(addr, addr + n))

    def write(self, addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            a = addr + i
            if RAM_BASE <= a < RAM_BASE + RAM_SIZE:
                self.ram[a - RAM_BASE] = b
            else:
                self.io[a] = b

    def monitor(self, m) -> list:
        """`55 60 op ...`, checked in the order the 4.63 code checks it. ln counts from the 55, F7 included."""
        body, ln = m[4:], len(m) - 4
        op = body[2] if ln > 2 else 0xF7
        if op >= p.MON_REPLY:
            return []
        head = [0xF0, p.EMU, p.EDITOR, self.dev, 0x55, p.C_MONITOR]
        err = [[*head, p.MON_ERROR, op, 0xF7]]
        if ln < 4:
            return err
        if op == p.MON_PING:
            return [[*head, op | p.MON_REPLY, MONITOR_VERSION, *p.v7(p.MON_GATES, 5), 0xF7]]
        if ln < 9:
            return err
        addr = p.from7(body[3:8]) & 0xFFFFFF
        if op == p.MON_CALL:
            fn = self.calls.get(addr)
            d0 = (fn(body, ln) if fn else 0) & 0xFFFFFFFF
            return [[*head, op | p.MON_REPLY, *p.v7(d0, 5), 0xF7]]
        if ln < 11:
            return err
        n = p.from7(body[8:10])
        if (addr + n - 1) & 0xFFFFFFFF >= p.MON_TOP:
            return err
        if op == p.MON_PEEK and n <= p.MON_MAX_PEEK:
            return [[*head, op | p.MON_REPLY, *body[3:10], *p.nibbles(self.read(addr, n)), 0xF7]]
        if op == p.MON_POKE and addr >= p.MON_POKE_FLOOR and 2 * n + 11 <= ln:
            self.write(addr, p.from_nibbles(body[10:10 + 2 * n]))
            return [[*head, op | p.MON_REPLY, *body[3:10], sum(self.read(addr, n)) & 0x7F, 0xF7]]
        return err

    def sread(self, m) -> list:
        head = [0xF0, p.EMU, p.EDITOR, self.dev, 0x55, sread_ext.CMD]
        if m[5] != sread_ext.CMD:
            return []
        if len(m) != 15:
            return [[*head, sread_ext.REFUSED, 0, 0xF7]]
        addr, n = p.from7(m[6:11]), p.from7(m[11:14])
        if not 1 <= n <= sread_ext.MAX:
            return [[*head, sread_ext.REFUSED, 0, 0xF7]]
        data = bytearray(bytes(self.sound[addr:addr + n]).ljust(n, b"\0"))
        total = sum(data) & 0xFFFFFFFF
        if self.page == "create_sample":
            data[0] ^= 0x55                      # modelled: the meters' reads get in the way
        out = [[*head, sread_ext.DATA, *p.v7(k, 2), *p.pack7(data[o:o + sread_ext.BLOCK]), 0xF7]
               for k, o in enumerate(range(0, n, sread_ext.BLOCK))]
        return out + [[*head, sread_ext.END, *p.v7(total, 5), 0xF7]]
