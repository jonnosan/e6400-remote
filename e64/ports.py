"""MIDI ports. A port has send(bytes), recv(timeout) -> one whole message or None, and close().

    rtp:HOST:PORT, rtp:NAME   network MIDI (RTP-MIDI / AppleMIDI), standard library
    raw:/dev/snd/midiC1D0     a Linux raw MIDI device, standard library
    midi:NAME                 any port python-rtmidi can open, by part of its name (pip install e6400-remote[rtmidi])
    sim, sim:4.62             the simulated unit (4.63 unless asked for 4.62)

MIDI clock and active sensing are dropped on the way in.
"""
from __future__ import annotations

import os
import select
import time

REALTIME_DROPPED = {0xF8, 0xFE}


class PortError(RuntimeError):
    pass


class MidiStream:
    """Bytes off a MIDI wire -> whole messages (SysEx joined; running status; realtime bytes passed through)."""

    def __init__(self):
        self.sysex: list[int] | None = None
        self.status: int | None = None
        self.data: list[int] = []

    def feed(self, data) -> list[list[int]]:
        out = []
        for b in data:
            if b >= 0xF8:                                   # realtime: may come anywhere, even inside a SysEx
                out.append([b])
                continue
            if self.sysex is not None:
                if b == 0xF7:
                    out.append(self.sysex + [0xF7])
                    self.sysex = None
                    continue
                if b < 0x80:
                    self.sysex.append(b)
                    continue
                self.sysex = None                           # a status byte ends an unterminated SysEx
            if b == 0xF0:
                self.sysex, self.status = [0xF0], None
            elif b >= 0x80:
                self.status, self.data = b, []
                if self._need(b) == 0:
                    out.append([b])
                    self.status = None if b >= 0xF0 else b
            elif self.status is not None:
                self.data.append(b)
                if len(self.data) == self._need(self.status):
                    out.append([self.status, *self.data])
                    self.data = []
                    if self.status >= 0xF0:
                        self.status = None
        return out

    @staticmethod
    def _need(status: int) -> int:
        if status < 0xF0:
            return 1 if 0xC0 <= status < 0xE0 else 2
        return {0xF1: 1, 0xF2: 2, 0xF3: 1}.get(status, 0)


class _Queued:
    """A port whose backend hands over messages by polling `_poll()`."""

    def _poll(self):
        raise NotImplementedError

    def recv(self, timeout: float) -> bytes | None:
        end = time.monotonic() + timeout
        while True:
            m = self._poll()
            if m is not None:
                if len(m) == 1 and m[0] in REALTIME_DROPPED:
                    continue
                return bytes(m)
            if time.monotonic() >= end:
                return None
            time.sleep(0.001)


class RtpPort(_Queued):
    def __init__(self, session: str):
        from .applemidi import AppleMidiPort
        self.name = f"rtp:{session}"
        self.port = AppleMidiPort.open(session, name="e6400-remote")
        self.port.ignore_types(sysex=False, timing=True, active_sense=True)

    def send(self, msg: bytes) -> None:
        self.port.send_message(list(msg))

    def _poll(self):
        m = self.port.get_message()
        return m[0] if m else None

    def close(self) -> None:
        self.port.close()


class RawPort(_Queued):
    """A Linux ALSA raw MIDI device file (`/dev/snd/midiC<card>D<device>`)."""

    def __init__(self, path: str):
        self.name = f"raw:{path}"
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        except OSError as e:
            raise PortError(f"can't open {path}: {e}") from e
        self.stream, self.queue = MidiStream(), []

    def send(self, msg: bytes) -> None:
        view = memoryview(bytes(msg))
        while view:
            select.select([], [self.fd], [], 1.0)
            try:
                n = os.write(self.fd, view)
            except BlockingIOError:
                continue
            view = view[n:]

    def _poll(self):
        if not self.queue:
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                data = b""
            self.queue += self.stream.feed(data)
        return self.queue.pop(0) if self.queue else None

    def close(self) -> None:
        os.close(self.fd)


class RtMidiPort(_Queued):
    def __init__(self, name: str):
        try:
            import rtmidi
        except ImportError as e:
            raise PortError('midi: ports need python-rtmidi: pip install "e6400-remote[rtmidi]"') from e
        self.out, self.inp = rtmidi.MidiOut(), rtmidi.MidiIn()
        self.inp.ignore_types(sysex=False, timing=True, active_sense=True)
        for dev, kind in ((self.out, "out"), (self.inp, "in")):
            names = dev.get_ports()
            hits = [i for i, n in enumerate(names) if name.lower() in n.lower()]
            if not hits:
                raise PortError(f"no MIDI {kind} port matching {name!r} (have: {', '.join(names) or 'none'})")
            dev.open_port(hits[0])
        self.name = f"midi:{name}"

    def send(self, msg: bytes) -> None:
        self.out.send_message(list(msg))

    def _poll(self):
        m = self.inp.get_message()
        return m[0] if m else None

    def close(self) -> None:
        self.inp.close_port()
        self.out.close_port()


class SimPort(_Queued):
    """The simulated unit (`e64.sim.SimE6400`) as a port."""

    def __init__(self, os_version: str = "4.63", sim=None):
        from .sim import SimE6400
        self.sim = sim or SimE6400(os=os_version)
        self.name = f"sim:{self.sim.os}"

    def send(self, msg: bytes) -> None:
        self.sim.send_message(list(msg))

    def _poll(self):
        m = self.sim.get_message()
        return m[0] if m else None

    def recv(self, timeout: float) -> bytes | None:
        m = self._poll()
        if m is None and timeout > 0:
            time.sleep(min(timeout, 0.001))
            m = self._poll()
        return bytes(m) if m is not None else None

    def close(self) -> None:
        pass


def open_port(spec: str):
    kind, _, rest = spec.partition(":")
    if kind == "rtp" and rest:
        return RtpPort(rest)
    if kind == "raw" and rest:
        return RawPort(rest)
    if kind == "midi" and rest:
        return RtMidiPort(rest)
    if kind == "sim":
        return SimPort(rest or "4.63")
    raise PortError(f"unknown port {spec!r}: rtp:HOST:PORT, rtp:NAME, raw:/dev/snd/midiCxDy, midi:NAME or sim")


def list_ports() -> list[str]:
    """What can be opened from here, as --port values."""
    out = []
    try:
        import rtmidi
        out += [f"midi:{n}" for n in rtmidi.MidiOut().get_ports()]
    except ImportError:
        out.append("(midi: ports need python-rtmidi)")
    if os.path.isdir("/dev/snd"):
        out += [f"raw:/dev/snd/{n}" for n in sorted(os.listdir("/dev/snd")) if n.startswith("midi")]
    from .applemidi import browse
    out += [f"rtp:{host}:{port}   ({name})" for name, host, port in browse(3)]
    return out + ["sim", "sim:4.62"]
