"""A minimal AppleMIDI (RTP-MIDI, "network MIDI") session initiator, standard library only.

Talks to a network MIDI session (an interface that offers one, rtpmidid, macOS Network MIDI) with no driver:

    port = AppleMidiPort.open("192.168.1.40:5004")  # "host:port", or a Bonjour name
    port.send_message([0xF0, 0x18, 0x0A, 0x00, 0x0A, 0xF7])
    msg = port.get_message()                        # -> (bytes list, 0.0) or None, like rtmidi
    port.close()

The interface mimics python-rtmidi's MidiOut/MidiIn (send_message, get_message).

Protocol (Apple's "MIDI Network Driver Protocol" + RFC 6295):
- two UDP ports: control (P) and data (P + 1). The initiator sends IN (invitation) to each and waits for OK.
- clock sync on the data port: CK0 (us) -> CK1 (them) -> CK2 (us), timestamps in 100 us units. Repeated
  every SYNC_INTERVAL so the peer keeps the session. A session opens with SYNC_BURST syncs back to back, as
  Apple's driver does: some interfaces pass no MIDI either way until about four syncs have completed (measured on
  one: ~31 s with one sync at connect and then one every 10 s; 1.6 s with a burst).
- MIDI travels as RTP packets (payload type 0x61) on the data port: a MIDI command section (flags B J Z P +
  length), then delta-timed commands with running status. SysEx can be split over packets: F0..F0 (first),
  F7..F0 (middle), F7..F7 (last). We send without a recovery journal (J = 0); received journals are skipped.
- BY ends the session.
"""

import atexit
import os
import queue
import random
import socket
import struct
import subprocess
import threading
import time

SIGNATURE = 0xFFFF
VERSION = 2
SYNC_INTERVAL = 10.0          # seconds between clock syncs
SYNC_BURST = 6                # syncs at connect (some interfaces need about 4 before they pass MIDI)
INVITE_TIMEOUT = 1.0          # seconds to wait for OK, per try
INVITE_TRIES = 3


def _now_100us(t0):
    return int((time.monotonic() - t0) * 10000) & 0xFFFFFFFFFFFFFFFF


# --- packets ----------------------------------------------------------------------------------

def control_packet(cmd, token, ssrc, name=None):
    """IN / OK / NO / BY."""
    pkt = struct.pack(">H2sIII", SIGNATURE, cmd, VERSION, token, ssrc)
    if name is not None:
        pkt += name.encode()[:63] + b"\0"
    return pkt


def parse_control(pkt):
    """-> (cmd, token, ssrc, name) for IN/OK/NO/BY, or None."""
    if len(pkt) < 16 or struct.unpack(">H", pkt[:2])[0] != SIGNATURE:
        return None
    cmd = pkt[2:4]
    if cmd not in (b"IN", b"OK", b"NO", b"BY"):
        return None
    _, token, ssrc = struct.unpack(">III", pkt[4:16])
    name = pkt[16:].split(b"\0")[0].decode(errors="replace") if len(pkt) > 16 else ""
    return cmd.decode(), token, ssrc, name


def sync_packet(ssrc, count, ts):
    ts = list(ts) + [0] * (3 - len(ts))
    return struct.pack(">H2sIB3xQQQ", SIGNATURE, b"CK", ssrc, count, *ts)


def parse_sync(pkt):
    """-> (ssrc, count, [ts1, ts2, ts3]) or None."""
    if len(pkt) < 36 or pkt[:4] != b"\xff\xffCK":
        return None
    ssrc, count, t1, t2, t3 = struct.unpack(">IB3xQQQ", pkt[4:36])
    return ssrc, count, [t1, t2, t3]


def rtp_packet(seq, timestamp, ssrc, commands):
    """An RTP-MIDI packet carrying complete MIDI messages, all at delta time 0, no journal."""
    body = b""
    for i, msg in enumerate(commands):
        if i:
            body += b"\x00"                     # delta time 0 before every command but the first
        body += bytes(msg)
    if len(body) > 0x0FFF:
        raise ValueError("MIDI list too long for one packet")
    if len(body) <= 15:
        header = bytes([len(body)])
    else:
        header = bytes([0x80 | (len(body) >> 8), len(body) & 0xFF])
    return struct.pack(">BBHII", 0x80, 0x61, seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc) + header + body


def _data_len(status):
    if status < 0xF0:
        return 1 if 0xC0 <= status < 0xE0 else 2
    return {0xF1: 1, 0xF2: 2, 0xF3: 1}.get(status, 0)


def parse_rtp_midi(pkt):
    """An RTP-MIDI packet -> list of commands (lists of ints). SysEx segments keep their F0/F7 framing
    (first F0..F0, middle F7..F0, last F7..F7) for the caller to join. Returns None if not RTP-MIDI."""
    if len(pkt) < 13 or (pkt[0] >> 6) != 2 or (pkt[1] & 0x7F) != 0x61:
        return None
    i = 12
    flags = pkt[i]
    if flags & 0x80:
        length = ((flags & 0x0F) << 8) | pkt[i + 1]
        i += 2
    else:
        length = flags & 0x0F
        i += 1
    end = min(i + length, len(pkt))
    z = flags & 0x20
    cmds, running, first = [], None, True
    while i < end:
        if not first or z:
            while i < end and pkt[i] & 0x80:        # delta time: up to 4 bytes, high bit = more
                i += 1
            i += 1
        first = False
        if i >= end:
            break
        b = pkt[i]
        if b in (0xF0, 0xF7):                       # SysEx (whole or a segment)
            j = i + 1
            while j < end and pkt[j] not in (0xF0, 0xF7, 0xF4):
                j += 1
            cmds.append(list(pkt[i:j + 1]))
            i = j + 1
            continue
        if b & 0x80:
            status = b
            i += 1
            if status < 0xF0:
                running = status
            elif status < 0xF8:
                running = None
        else:
            if running is None:
                break                                # can't parse data without a status
            status = running
        n = _data_len(status)
        cmds.append([status] + list(pkt[i:i + n]))
        i += n
    return cmds


class SysexJoiner:
    """Joins RTP-MIDI SysEx segments into whole F0..F7 messages."""

    def __init__(self):
        self.buf = None

    def feed(self, cmd):
        """-> a complete message, or None while a SysEx is still arriving."""
        if not cmd or cmd[0] not in (0xF0, 0xF7):
            return cmd
        head, tail = cmd[0], cmd[-1]
        if head == 0xF0 and tail == 0xF7:
            self.buf = None
            return cmd
        if tail == 0xF4:                              # cancelled
            self.buf = None
            return None
        if head == 0xF0:                              # first segment (ends F0)
            self.buf = cmd[:-1]
            return None
        if self.buf is None:                          # middle/last without a start
            return None
        self.buf += cmd[1:-1]
        if tail == 0xF7:                              # last segment
            out, self.buf = self.buf + [0xF7], None
            return out
        return None                                   # middle segment


# --- Bonjour lookup (optional: "host:port" always works) ------------------------------------------------

def resolve(name, timeout=5):
    """A session as "host:port", or a Bonjour _apple-midi._udp instance name -> (address, control port)."""
    if ":" in name and not name.startswith("["):
        host, port = name.rsplit(":", 1)
        return socket.gethostbyname(host), int(port)
    hits = [s for s in browse(timeout) if name.lower() in s[0].lower()]
    if not hits:
        raise ConnectionError(f"no network MIDI session matching {name!r}: give it as host:port "
                              "(Bonjour lookup needs avahi-browse on Linux or dns-sd on macOS)")
    hits.sort(key=lambda h: (h[0].lower() != name.lower(), h[0]))
    return socket.gethostbyname(hits[0][1]), hits[0][2]


def _run(cmd, timeout):
    """A command's output so far; None if it isn't installed (dns-sd never ends by itself: it is cut off)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired as e:
        out = e.stdout or b""
        return out.decode(errors="replace") if isinstance(out, bytes) else out


def browse(timeout=5):
    """[(session name, host, port)] for the network MIDI sessions Bonjour can see; [] without a browser."""
    out = _run(["avahi-browse", "-rpt", "_apple-midi._udp"], timeout)
    if out is not None:
        seen = set()
        for line in out.splitlines():
            f = line.split(";")
            if f[0] == "=" and len(f) >= 9 and f[2] == "IPv4":
                seen.add((f[3], f[7], int(f[8])))
        return sorted(seen)
    out = _run(["dns-sd", "-B", "_apple-midi._udp"], min(timeout, 2))
    if out is None:
        return []
    names = set()
    for line in out.splitlines():
        f = line.split(None, 6)
        if len(f) == 7 and f[1] == "Add":
            names.add(f[6].strip())
    found = []
    for n in sorted(names):
        res = _run(["dns-sd", "-L", n, "_apple-midi._udp"], 2) or ""
        for line in res.splitlines():
            if "can be reached at" in line:
                hostport = line.split("can be reached at", 1)[1].split()[0]
                host, port = hostport.rsplit(":", 1)
                found.append((n, host.rstrip("."), int(port)))
                break
    return found


# --- the session ------------------------------------------------------------------------------

class AppleMidiPort:
    """One AppleMIDI session to a peer, as initiator. Thread-safe send; received messages are queued."""

    def __init__(self, host, port, name=None):
        self.peer_ctrl, self.peer_data = (host, port), (host, port + 1)
        self.name = name or f"{socket.gethostname().split('.')[0]} {os.getpid()}"
        self.ssrc = random.getrandbits(32)
        self.token = random.getrandbits(32)
        self.t0 = time.monotonic()
        self.seq = random.getrandbits(16)
        self.ctrl, self.data = self._bind_pair()
        self.inbox = queue.Queue()
        self.joiner = SysexJoiner()
        self.peer_ssrc = None
        self.peer_name = None
        self.alive = False
        self.lock = threading.Lock()
        self.ignore_timing = True
        self._stop = threading.Event()
        self.synced = threading.Event()
        self.callback, self.callback_data = None, None
        self._last_rx = None

    @staticmethod
    def _bind_pair():
        """Control and data sockets on consecutive ports (P, P + 1): peers expect that pairing."""
        for _ in range(50):
            base = random.randrange(20000, 60000, 2)
            ctrl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            data = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                ctrl.bind(("", base))
                data.bind(("", base + 1))
                return ctrl, data
            except OSError:
                ctrl.close()
                data.close()
        raise OSError("no free pair of UDP ports")

    @classmethod
    def open(cls, session, name=None, wait=90):
        """Connect, as initiator. Interfaces take one connection per session and hold a dropped one until it
        times out (about a minute), so a decline is retried for up to `wait` seconds."""
        host, port = resolve(session)
        end = time.monotonic() + wait
        while True:
            p = cls(host, port, name)
            try:
                p.connect()
                break
            except ConnectionRefusedError:
                p.close()
                if time.monotonic() > end:
                    raise ConnectionRefusedError(f"{session} is in use (another computer, or a session that "
                                                 "hasn't timed out yet)")
                time.sleep(5)
            except BaseException:
                p.close()                              # no answer, or interrupted: don't leave its sockets open
                raise
        atexit.register(p.close)                       # say BY on exit, or the session stays taken
        return p

    # rtmidi-style API
    def ignore_types(self, sysex=True, timing=True, active_sense=True):
        self.ignore_timing = timing

    def send_message(self, msg):
        self.send_many([msg])

    def send_many(self, msgs):
        with self.lock:
            self.seq = (self.seq + 1) & 0xFFFF
            pkt = rtp_packet(self.seq, _now_100us(self.t0), self.ssrc, msgs)
            self.data.sendto(pkt, self.peer_data)

    def set_callback(self, fn, data=None):
        """rtmidi-style: fn((message, delta), data) for every message received, instead of the queue."""
        self.callback, self.callback_data = fn, data

    def get_message(self):
        """(message, seconds since the previous message arrived) or None. Arrival times, so the deltas
        include network jitter."""
        try:
            msg, t = self.inbox.get_nowait()
        except queue.Empty:
            return None
        delta = 0.0 if self._last_rx is None else t - self._last_rx
        self._last_rx = t
        return msg, delta

    def close_port(self):
        self.close()

    def close(self):
        if self._stop.is_set():
            return
        if self.alive:
            bye = control_packet(b"BY", self.token, self.ssrc)
            for sock, peer in ((self.ctrl, self.peer_ctrl), (self.data, self.peer_data)):
                try:
                    sock.sendto(bye, peer)
                except OSError:
                    pass
        self.alive = False
        self._stop.set()
        self.ctrl.close()
        self.data.close()

    # session set-up
    def _invite(self, sock, peer):
        pkt = control_packet(b"IN", self.token, self.ssrc, self.name)
        sock.settimeout(INVITE_TIMEOUT)
        for _ in range(INVITE_TRIES):
            sock.sendto(pkt, peer)
            end = time.monotonic() + INVITE_TIMEOUT
            while time.monotonic() < end:
                try:
                    reply, _ = sock.recvfrom(2048)
                except socket.timeout:
                    break
                c = parse_control(reply)
                if not c or c[1] != self.token:
                    continue
                if c[0] == "OK":
                    self.peer_ssrc, self.peer_name = c[2], c[3]
                    return
                if c[0] == "NO":
                    raise ConnectionRefusedError(f"{peer[0]}:{peer[1]} declined the session")
        raise TimeoutError(f"no answer from {peer[0]}:{peer[1]}")

    def connect(self):
        self._invite(self.ctrl, self.peer_ctrl)
        self._invite(self.data, self.peer_data)
        self.alive = True
        self.data.settimeout(0.2)
        self.ctrl.settimeout(0.2)
        threading.Thread(target=self._rx, args=(self.data,), daemon=True).start()
        threading.Thread(target=self._rx, args=(self.ctrl,), daemon=True).start()
        threading.Thread(target=self._sync_loop, daemon=True).start()
        for k in range(SYNC_BURST):                 # peers may drop MIDI until enough syncs have completed
            self.synced.clear()
            self._sync()
            if not self.synced.wait(2.0):
                if k == 0:
                    raise TimeoutError(f"{self.peer_data[0]}:{self.peer_data[1]} didn't complete the clock sync")
                break

    def _sync(self):
        with self.lock:
            self.data.sendto(sync_packet(self.ssrc, 0, [_now_100us(self.t0)]), self.peer_data)

    def _sync_loop(self):
        while not self._stop.wait(SYNC_INTERVAL):
            if self.alive:
                try:
                    self._sync()
                except OSError:
                    return

    def _rx(self, sock):
        while not self._stop.is_set():
            try:
                pkt, peer = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            s = parse_sync(pkt)
            if s:
                ssrc, count, ts = s
                if count == 1:                               # their CK1: finish with CK2
                    ts[2] = _now_100us(self.t0)
                    with self.lock:
                        sock.sendto(sync_packet(self.ssrc, 2, ts), peer)
                    self.synced.set()
                elif count == 0:                             # they started a sync: answer CK1
                    ts[1] = _now_100us(self.t0)
                    with self.lock:
                        sock.sendto(sync_packet(self.ssrc, 1, ts), peer)
                continue
            c = parse_control(pkt)
            if c:
                if c[0] == "BY":
                    self.alive = False
                continue
            cmds = parse_rtp_midi(pkt)
            for cmd in cmds or []:
                if self.ignore_timing and len(cmd) == 1 and cmd[0] >= 0xF8:
                    continue
                whole = self.joiner.feed(cmd)
                if whole:
                    if self.callback:
                        self.callback((whole, 0.0), self.callback_data)
                    else:
                        self.inbox.put((whole, time.monotonic()))
