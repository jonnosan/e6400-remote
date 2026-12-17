"""An E6400 over a MIDI port: the remote panel, the editor protocol and MIDI Sample Dump (all stock EOS 4.62).

    from e64.ports import open_port
    from e64.unit import E6400
    e = E6400(open_port("rtp:192.168.1.40:5004"))
    e.open(); e.key("master"); rows = e.screen_rows(); e.close()

Facts: jonnosan/jtx-undocumented-midi-details, e6400/midi-undocumented.md. Timings below were measured on a unit.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import protocol as p

DUMP_FIRST_S, DUMP_FRAMES_PER_S = 3.6, 190.0    # a dump's first packet comes ~3.55 s after its header; then ~195
                                                # frames a second, on the unit's own timer


class RemoteError(RuntimeError):
    pass


@dataclass
class Sampled:
    number: int
    rate: int
    data: list[int]                     # signed 16-bit frames, one channel
    loop: tuple[int, int] | None = None
    name: str = ""

    @property
    def frames(self) -> int:
        return len(self.data)


@dataclass
class E6400:
    port: object
    device: int = 0           # the unit's SysEx device ID (Master > MIDI)
    session: int = 0          # the byte the unit echoes in panel replies
    timeout: float = 2.0
    key_gap: float = 0.08     # seconds between a key's press and release
    press_gap: float = 0.25   # seconds between keys (the unit drops keys sent faster than it redraws)
    quiet_gap: float = 4.0    # silence that means "the unit has stopped sending" (> its 3.5 s pause in a dump)
    sent: list[bytes] = field(default_factory=list)
    dump_until: float = 0.0   # when a dump the unit began will have ended (it can't be stopped)

    # ---- plumbing
    def send(self, msg) -> None:
        msg = bytes(msg)
        self.sent.append(msg)
        self.port.send(msg)

    def wait_for(self, match, timeout: float | None = None) -> bytes:
        end = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise RemoteError("no reply from the unit")
            m = self.port.recv(left)
            if m is not None and match(m):
                return m

    def drain(self, gap: float = 0.05) -> None:
        """Drop whatever has arrived (until `gap` s of silence)."""
        while self.port.recv(gap) is not None:
            pass

    def identity(self, timeout: float | None = None) -> tuple[str, tuple[int, ...]] | None:
        """(software version, model bytes) from the Device Inquiry, or None if nothing answered."""
        self.send(p.IDENTITY_REQUEST)
        try:
            return p.identity_reply(self.wait_for(lambda m: p.identity_reply(m) is not None, timeout))
        except RemoteError:
            return None

    # ---- remote panel (product 7F)
    def panel_msg(self, *body: int) -> list[int]:
        return p.panel(self.device, self.session, *body)

    def open(self) -> None:
        """Open a panel session (needed for screen reads; the unit then also reports its own panel's keys)."""
        self.send(self.panel_msg(p.PANEL_OPEN))
        self.wait_for(lambda m: p.is_panel(m) and list(m[5:7]) == [0x7F, 0x11])

    def close(self) -> None:
        self.send(self.panel_msg(p.PANEL_CLOSE))

    def key(self, key: int | str) -> None:
        """Press and release a front-panel key, by code or name (`protocol.KEYS`)."""
        code = p.key_code(key) if isinstance(key, str) else key
        for down in (1, 0):
            self.send(self.panel_msg(p.PANEL_KEY, *p.u14(code), down))
            time.sleep(self.key_gap)

    def press(self, *keys: int | str) -> None:
        for k in keys:
            self.key(k)
            time.sleep(self.press_gap)

    def screen(self, timeout: float = 5.0) -> bytes:
        """The screen as the unit sends it (`01 01 x y w h <bitmap>`; `screen.decode` reads it). Needs open()."""
        self.send(self.panel_msg(p.PANEL_SCREEN))
        m = self.wait_for(lambda m: p.is_panel(m, p.PANEL_SCREEN_REPLY), timeout)
        return m[6:-1]

    def screen_rows(self, timeout: float = 5.0) -> list[list[int]]:
        from .screen import decode
        return decode(self.screen(timeout))

    def panel_keys(self, timeout: float) -> list[tuple[int, int]]:
        """Keys pressed on the unit's own panel within timeout: (code, 1 down / 0 up). Needs open()."""
        out, end = [], time.monotonic() + timeout
        while time.monotonic() < end:
            m = self.port.recv(max(0.0, end - time.monotonic()))
            if m and p.is_panel(m, p.PANEL_KEY) and len(m) >= 10:
                out.append((m[6] | m[7] << 7, m[8]))
        return out

    # ---- editor protocol (product 21)
    def set(self, pid: int, value: int) -> None:
        self.send(p.param_set(self.device, pid, value))

    def get(self, pid: int) -> int:
        self.send(p.param_request(self.device, pid))
        m = self.wait_for(lambda m: p.param_value(m, self.device, pid) is not None)
        return p.param_value(m, self.device, pid)

    def set_checked(self, pid: int, value: int, tries: int = 3) -> int:
        """set() then read back; the read also paces the stream (the unit drops SysEx that overflows its 1 KB
        queue). Returns what reads back (the unit holds a value to its range)."""
        got = None
        for _ in range(tries):
            self.set(pid, value)
            try:
                return self.get(pid)
            except RemoteError as e:
                got = e
        raise RemoteError(f"parameter {pid}: no read-back ({got})")

    def select(self, preset: int | None = None, voice: int | None = None, zone: int | None = None) -> None:
        for pid, v in ((p.P_PRESET, preset), (p.P_VOICE, voice), (p.P_ZONE, zone)):
            if v is not None:
                self.set(pid, v)

    def _name(self, cmd: int, n: int) -> str:
        self.send(p.editor(self.device, cmd + 1, *p.u14(n)))
        m = self.wait_for(lambda m: p.is_editor(m, self.device, cmd) and (m[6] | m[7] << 7) == n)
        return bytes(m[8:-1]).decode("latin-1").rstrip()

    def sample_name(self, n: int) -> str:
        return self._name(p.C_SAMPLE_NAME, n)

    def preset_name(self, n: int) -> str:
        return self._name(p.C_PRESET_NAME, n)

    def set_name(self, cmd: int, n: int, text: str) -> None:
        """Name sample n (cmd `protocol.C_SAMPLE_NAME`) or preset n (`C_PRESET_NAME`), checked by reading it back."""
        text = text[:16].ljust(16)
        got = None
        for _ in range(3):
            self.send(p.editor(self.device, cmd, *p.u14(n), *text.encode("ascii", "replace")))
            try:
                got = self._name(cmd, n)
            except RemoteError:
                continue
            if got == text.rstrip():
                return
        raise RemoteError(f"name {n}: set {text.rstrip()!r}, reads back {got!r}")

    def new_voice(self, preset: int) -> None:
        """Add a voice to the preset; it is then the preset's last voice."""
        self.send(p.editor(self.device, p.C_NEW_VOICE, *p.u14(preset)))

    # ---- MIDI Sample Dump (universal 7E)
    def send_sample(self, n: int, data, rate: int = 44100, loop: tuple[int, int] | None = None,
                    progress=None) -> float:
        """Send 16-bit mono frames as sample n, handshaked; the seconds taken (about 860 frames a second).

        The unit stores a received sample one word late (measured: stored[i+1] = sent[i], its first two frames 0,
        the last two sent lost), so the data goes one word early with two words of padding: frames 2 on land in
        place, frames 0 and 1 are 0. Loop points are stored as sent. The rate travels as a period in whole
        nanoseconds, so 44,100 Hz is stored as 44,099 (on 4.63, `monitor.set_rate` puts it right)."""
        early = list(data[1:]) + [0, 0, 0]
        words = [(int(v) + 0x8000) & 0xFFFF for v in early]
        t0 = time.monotonic()
        header = p.sds_header(self.device, n, rate, len(words), loop)
        for tries in range(3):
            self.send(header)
            try:
                self._handshake("header")
                break
            except RemoteError as x:
                if "CANCEL" in str(x) or tries == 2:
                    raise
        packets = (len(words) + p.SDS_WORDS - 1) // p.SDS_WORDS
        for k in range(packets):
            msg = p.sds_packet(self.device, k, words[k * p.SDS_WORDS:(k + 1) * p.SDS_WORDS])
            for _ in range(5):
                self.send(msg)
                try:
                    if self._handshake(f"packet {k}", nak_ok=True):
                        break
                except RemoteError as x:
                    if "CANCEL" in str(x):
                        raise                       # no answer at all: the packet was lost, so send it again
            else:
                raise RemoteError(f"sample {n}: packet {k} refused 5 times")
            if progress:
                progress(min(len(words), (k + 1) * p.SDS_WORDS), len(words))
        return time.monotonic() - t0

    def _handshake(self, what: str, nak_ok: bool = False) -> bool:
        kinds = {p.SDS_WAIT: "WAIT", p.SDS_CANCEL: "CANCEL", p.SDS_NAK: "NAK", p.SDS_ACK: "ACK"}

        def hs(m):
            return m[:2] == b"\xf0\x7e" and len(m) >= 6 and m[3] in kinds
        m = self.wait_for(hs)
        while m[3] == p.SDS_WAIT:
            m = self.wait_for(lambda m: hs(m) and m[3] != p.SDS_WAIT, 4 * self.timeout)
        if m[3] == p.SDS_ACK:
            return True
        if m[3] == p.SDS_NAK and nak_ok:
            return False
        raise RemoteError(f"sample dump {what}: {kinds[m[3]]}")

    def quiet(self, gap: float | None = None, limit: float = 900.0) -> None:
        """Wait until nothing has arrived for `gap` seconds (e.g. the rest of a dump the unit is still sending)."""
        gap = self.quiet_gap if gap is None else gap
        limit = max(limit, self.dump_until - time.monotonic() + 30.0)
        end, last = time.monotonic() + limit, time.monotonic()
        while time.monotonic() < end:
            if self.port.recv(min(0.05, gap)) is not None:
                last = time.monotonic()
            elif time.monotonic() - last >= gap:
                return
        raise RemoteError("the unit kept sending")

    def dump(self, n: int, max_frames: int | None = None, progress=None) -> Sampled:
        """Fetch sample n (its left/mono channel) by MIDI Sample Dump. While it sends a dump the unit ignores all
        incoming MIDI: it waits ~3.5 s after the header, then sends a packet every ~0.2 s whether ACKed or not
        (~190 frames a second). So: wait for quiet first, ACK anyway, and with max_frames let the rest go by. The
        dump is the sample as stored, word for word (measured against a direct read of sound memory on 4.63)."""
        self.quiet()
        self.send(p.sds_request(self.device, n))
        h = p.sds_parse_header(self.wait_for(lambda m: p.sds_parse_header(m) is not None, timeout=8.0))
        if h["bits"] != 16:
            raise RemoteError(f"sample {n}: {h['bits']}-bit dumps aren't handled")
        frames = h["frames"]
        self.dump_until = time.monotonic() + DUMP_FIRST_S + frames / DUMP_FRAMES_PER_S
        want = frames if max_frames is None else min(frames, max_frames)
        words: list[int] = []
        k, first = -1, True
        self.send(p.sds_handshake(self.device, p.SDS_ACK, 0))
        while len(words) < want:
            try:
                m = self.wait_for(lambda m: m[:2] == b"\xf0\x7e" and len(m) > 125 and m[3] == p.SDS_PACKET,
                                  timeout=8.0 if first else 3.0)
            except RemoteError:
                if len(words) >= frames - p.SDS_WORDS:      # the unit leaves out a last packet of a few words
                    break
                raise
            first = False
            if k >= 0 and m[4] != (k + 1) & 0x7F:
                raise RemoteError(f"sample {n}: packet {(k + 1) & 0x7F} lost (got {m[4]})")
            k = m[4]
            words += p.sds_packet_words(m)
            self.send(p.sds_handshake(self.device, p.SDS_ACK, k))
            if progress:
                progress(min(len(words), want), want)
        if want < frames:
            self.quiet()
        words += [0x8000] * (want - len(words))
        data = [w - 0x8000 for w in words[:want]]
        return Sampled(n, p.rate_from_period(h["period"]), data, h["loop"])
