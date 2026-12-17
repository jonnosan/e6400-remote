"""The E6400's SysEx message forms, command codes, parameter ids and key codes, in the unit's own terms. No I/O.

The protocol is written up in jonnosan/jtx-undocumented-midi-details, `e6400/midi-undocumented.md` (remote panel,
editor extras) and `e6400/eos-4.63.md` (the monitor). Messages are lists of ints; `bytes(...)` them for a port.
"""
from __future__ import annotations

EMU, EDITOR, PANEL = 0x18, 0x21, 0x7F       # maker; the two "products": the editor protocol, the remote panel


# ---- numbers
def u14(v: int) -> list[int]:
    """A 14-bit value as two 7-bit bytes, low first (E-mu's form)."""
    v &= 0x3FFF
    return [v & 0x7F, v >> 7]


def s14(lo: int, hi: int) -> int:
    """Two 7-bit bytes, low first, as a signed 14-bit value."""
    v = lo | hi << 7
    return v - 0x4000 if v & 0x2000 else v


def v7(value: int, n: int) -> list[int]:
    """value as n 7-bit bytes, least significant first."""
    return [(value >> (7 * i)) & 0x7F for i in range(n)]


def from7(b) -> int:
    """The value of 7-bit bytes, least significant first."""
    return sum((x & 0x7F) << (7 * i) for i, x in enumerate(b))


def nibbles(data) -> list[int]:
    """Each byte as two 7-bit bytes, high nibble first (the monitor's data form)."""
    return [x for b in data for x in (b >> 4, b & 0x0F)]


def from_nibbles(b) -> bytes:
    return bytes(((b[i] << 4) & 0xF0) | (b[i + 1] & 0x0F) for i in range(0, len(b) - 1, 2))


# ---- universal messages
IDENTITY_REQUEST = [0xF0, 0x7E, 0x7F, 0x06, 0x01, 0xF7]
E6400_MODEL = (0x01, 0x04, 0x06, 0x05)       # family and member in an E6400's Device Inquiry reply


def identity_reply(m) -> tuple[str, tuple[int, ...]] | None:
    """(software version, (family, family, member, member)) if m is a Device Inquiry reply from E-mu."""
    m = list(m)
    if len(m) >= 15 and m[:2] == [0xF0, 0x7E] and m[3:5] == [0x06, 0x02] and m[5] == EMU:
        return bytes(m[10:14]).decode("ascii", "replace"), tuple(m[6:10])
    return None


def mmc(device: int, cmd: int) -> list[int]:
    """A MIDI Machine Control command for the unit's sequencer."""
    return [0xF0, 0x7F, device, 0x06, cmd, 0xF7]


MMC_STOP, MMC_PLAY, MMC_RECORD, MMC_RECORD_EXIT = 0x01, 0x02, 0x06, 0x07


# ---- MIDI Sample Dump (universal 7E): header 01, packet 02, request 03, and the handshake
SDS_HEADER, SDS_PACKET, SDS_REQUEST = 0x01, 0x02, 0x03
SDS_WAIT, SDS_CANCEL, SDS_NAK, SDS_ACK = 0x7C, 0x7D, 0x7E, 0x7F
SDS_WORDS = 40                               # 16-bit words per packet (3 bytes each, 120 bytes)


def b21(v: int) -> list[int]:
    return [v & 0x7F, (v >> 7) & 0x7F, (v >> 14) & 0x7F]


def sds_header(device, n, rate, frames, loop=None) -> list[int]:
    ls, le = loop if loop else (0, 0)
    return [0xF0, 0x7E, device, SDS_HEADER, *u14(n), 16, *b21(round(1e9 / rate)), *b21(frames),
            *b21(ls), *b21(le), 0x00 if loop else 0x7F, 0xF7]


def sds_parse_header(m) -> dict | None:
    m = list(m)
    if len(m) < 21 or m[:2] != [0xF0, 0x7E] or m[3] != SDS_HEADER:
        return None
    period = from7(m[7:10])
    loop = None if m[19] == 0x7F else (from7(m[13:16]), from7(m[16:19]))
    return {"n": m[4] | m[5] << 7, "bits": m[6], "period": period, "frames": from7(m[10:13]), "loop": loop}


def sds_packet(device, k, words) -> list[int]:
    """Packet k of up to 40 words (offset binary, 0..0xFFFF), 3 bytes each, left-justified."""
    body = []
    for v in words:
        body += [(v >> 9) & 0x7F, (v >> 2) & 0x7F, (v & 3) << 5]
    body += [0] * (120 - len(body))
    cs = 0x7E ^ device ^ SDS_PACKET ^ (k & 0x7F)
    for b in body:
        cs ^= b
    return [0xF0, 0x7E, device, SDS_PACKET, k & 0x7F, *body, cs & 0x7F, 0xF7]


def sds_packet_words(m) -> list[int]:
    body = list(m[5:125])
    return [body[i] << 9 | body[i + 1] << 2 | body[i + 2] >> 5 for i in range(0, 120, 3)]


def sds_request(device, n) -> list[int]:
    return [0xF0, 0x7E, device, SDS_REQUEST, *u14(n), 0xF7]


def sds_handshake(device, kind, k=0) -> list[int]:
    return [0xF0, 0x7E, device, kind, k & 0x7F, 0xF7]


def rate_from_period(period: int) -> int:
    """The period is whole nanoseconds: snap to the usual rate it came from."""
    rate = round(1e9 / period) if period else 44100
    for std in (44100, 48000, 22050, 24000, 32000, 11025):
        if abs(rate - std) <= std * 0.001:
            return std
    return rate


# ---- the editor protocol (product 21): `F0 18 21 dd 55 <body> F7`
def editor(device, *body) -> list[int]:
    return [0xF0, EMU, EDITOR, device, 0x55, *body, 0xF7]


def is_editor(m, device, cmd=None) -> bool:
    m = list(m[:6])
    return m[:5] == [0xF0, EMU, EDITOR, device, 0x55] and (cmd is None or m[5:6] == [cmd])


C_PARAM, C_PARAM_REQUEST = 0x01, 0x02
C_PRESET_NAME, C_SAMPLE_NAME = 0x05, 0x09   # `cmd nL nH <16 ASCII>`; cmd + 1 asks for it, answered in this form
C_NEW_VOICE = 0x20                          # `20 presetL presetH`: the new voice is the preset's last
C_NEW_ZONE = 0x30
C_COPY_PRESET = 0x70                        # `70 srcL srcH dstL dstH`
C_ERASE_BANK = 0x74


def param_set(device, pid, value) -> list[int]:
    """Set parameter pid (the last byte, 7F, says "ignore the checksum")."""
    return editor(device, C_PARAM, 0x02, *u14(pid), *u14(value), 0x7F)


def param_request(device, pid) -> list[int]:
    return editor(device, C_PARAM_REQUEST, 0x01, *u14(pid), 0x7F)


def param_value(m, device, pid):
    """The value in m if m is the unit's answer for parameter pid, else None."""
    if is_editor(m, device, C_PARAM) and len(m) > 10 and (m[7] | m[8] << 7) == pid:
        return s14(m[9], m[10])
    return None


# parameter ids (E-mu's parameter list, checked on the unit)
P_PRESET, P_VOICE, P_ZONE = 223, 225, 226   # the selection the preset, voice and zone ids act on
PRESET_PARAMS = {"transpose": 0, "volume": 1}
ZONE_PARAMS = {"sample": 38, "volume": 39, "pan": 40, "coarse": 41, "fine": 42, "root": 44, "key_low": 45,
               "key_high": 47, "vel_low": 49, "vel_high": 51}
VOICE_PARAMS = {"non_transpose": 57, "glide_rate": 63, "glide_curve": 64, "solo": 65, "assign_group": 66,
                "submix": 69, "filter_type": 82, "cutoff": 83, "q": 84, "lfo1_rate": 105, "lfo1_shape": 106}
ENVELOPES = {"amp_env": 70, "filter_env": 93, "aux_env": 117}   # six (rate, level) pairs from here
SEGMENTS = ["atk1", "atk2", "dcy1", "dcy2", "rls1", "rls2"]
MULTIMODE_PARAMS = {"channel": 246, "preset": 247, "volume": 248, "pan": 249, "submix": 250}
MASTER_PARAMS = {"midi_mode": 199, "output_headroom": 185, "output_boost": 186}


def param_names() -> dict[str, int]:
    """Every parameter with a name here: `zone.root`, `voice.cutoff`, `amp_env.rls1.level`, `select.preset` ..."""
    out = {"select.preset": P_PRESET, "select.voice": P_VOICE, "select.zone": P_ZONE}
    for group, table in (("preset", PRESET_PARAMS), ("zone", ZONE_PARAMS), ("voice", VOICE_PARAMS),
                         ("multi", MULTIMODE_PARAMS), ("master", MASTER_PARAMS)):
        out.update({f"{group}.{k}": v for k, v in table.items()})
    for env, base in ENVELOPES.items():
        for i, seg in enumerate(SEGMENTS):
            out[f"{env}.{seg}.rate"] = base + 2 * i
            out[f"{env}.{seg}.level"] = base + 2 * i + 1
    return out


def is_zone_param(pid) -> bool:
    """Zone ids act on the selected zone (on the voice, if none is selected); the rest are the voice's."""
    return 37 <= pid <= 56


# ---- the remote panel (product 7F): `F0 18 7F device session command ... F7`
PANEL_OPEN, PANEL_CLOSE, PANEL_KEY, PANEL_SCREEN_REPLY, PANEL_SCREEN = 0x10, 0x11, 0x40, 0x50, 0x51


def panel(device, session, *body) -> list[int]:
    return [0xF0, EMU, PANEL, device, session, *body, 0xF7]


def is_panel(m, cmd=None) -> bool:
    return len(m) > 6 and list(m[:3]) == [0xF0, EMU, PANEL] and (cmd is None or m[5] == cmd)


# the rack's front-panel keys by name (`40` key codes; 0x15-0x50 are keyboard notes)
KEYS = {"preset_manage": 88, "sample_manage": 89, "preset_edit": 90, "sample_edit": 91, "master": 92, "disk": 93,
        "exit": 94, "assign1": 95, "assign2": 96, "assign3": 99, "audition": 101,
        "f1": 98, "f2": 100, "f3": 102, "f4": 104, "f5": 106, "f6": 108, "prev_page": 105, "next_page": 107,
        "enter": 109, "up": 110, "left": 111, "right": 112, "down": 113, "dec": 114, "inc": 115,
        **{str(d): 115 + d for d in range(1, 10)}, "0": 126, "minus": 125, "dot": 127}
KEY_NAMES = {v: k for k, v in KEYS.items()}


def key_code(name: str) -> int:
    """A key by name (KEYS) or by number."""
    if name.lower() in KEYS:
        return KEYS[name.lower()]
    try:
        return int(name, 0)
    except ValueError:
        raise KeyError(f"no key {name!r} (names: {', '.join(KEYS)})") from None


# ---- the 4.63 monitor: `F0 18 21 dd 55 60 op ... F7` (eos-4.63.md, "The monitor")
C_MONITOR = 0x60
MON_PING, MON_PEEK, MON_POKE, MON_CALL, MON_ERROR = 0x00, 0x01, 0x02, 0x03, 0x7F
MON_REPLY = 0x40                            # added to an op in its reply
MON_MAX_PEEK, MON_MAX_POKE = 120, 249       # bytes per message (EOS drops SysEx over 509 bytes from the 55)
MON_POKE_FLOOR, MON_TOP = 0x200000, 0x1000000
MON_GATES = 0xFFC3E0                        # the gate table in RAM
MON_GATE = {"ext": 0x00, "clock": 0x04, "spp": 0x08, "panel": 0x0C, "wheel": 0x10}
MON_RESERVED = 0x18                         # gate table +0x18: the reserved RAM block's base, +0x1C its size


def mon_ping(device):
    return editor(device, C_MONITOR, MON_PING)


def mon_peek(device, addr, n):
    return editor(device, C_MONITOR, MON_PEEK, *v7(addr, 5), *v7(n, 2))


def mon_poke(device, addr, data):
    return editor(device, C_MONITOR, MON_POKE, *v7(addr, 5), *v7(len(data), 2), *nibbles(data))


def mon_call(device, addr, args=()):
    """Call addr as `int f(u8 *msg, int len)`; args (7-bit bytes) follow the address in msg."""
    return editor(device, C_MONITOR, MON_CALL, *v7(addr, 5), *args)


def mon_reply(m, device):
    """A monitor reply as (op, payload): op is the request's op, or MON_ERROR with payload [the refused op]."""
    m = list(m)
    if not (is_editor(m, device, C_MONITOR) and len(m) >= 8 and m[-1] == 0xF7 and m[6] >= MON_REPLY):
        return None
    op = m[6]
    return (MON_ERROR if op == MON_ERROR else op - MON_REPLY), m[7:-1]


# ---- EOS 4.62/4.63 RAM: where a sample's header is (measured on the unit)
SAMPLE_PTRS = 0xF4C5B8              # 1,000 longs: sample n's RAM header (0 = no sample n)
SAMPLE_HDR_LEN = 0x5C
SAMPLE_HDR = {"start": 0x14, "end": 0x1C, "loop_start": 0x24, "loop_end": 0x2C, "rate": 0x34, "flags": 0x3A,
              "base": 0x3C}          # longs, [left, right] at +0 / +4 (rate: one long, Hz); data = base + start..end


# ---- 7-in-8 packing (the sread extension's data form)
def pack7(data) -> list[int]:
    """7 bytes as 8: a byte of their top bits (bit j for byte j), then their low 7 bits; the last group zero-padded."""
    out = []
    for g in range(0, len(data), 7):
        grp = bytes(data[g:g + 7]).ljust(7, b"\0")
        out += [sum(1 << j for j, b in enumerate(grp) if b & 0x80)] + [b & 0x7F for b in grp]
    return out


def unpack7(b) -> bytes:
    out = bytearray()
    for g in range(0, len(b) - len(b) % 8, 8):
        out += bytes(x | (0x80 if b[g] >> j & 1 else 0) for j, x in enumerate(b[g + 1:g + 8]))
    return bytes(out)
