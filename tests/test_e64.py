"""Tests against the simulated unit (no hardware): python3 -m unittest"""
from __future__ import annotations

import contextlib
import io
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from e64 import applemidi, cli, traps, wavfile  # noqa: E402
from e64 import monitor as mon  # noqa: E402
from e64 import protocol as p  # noqa: E402
from e64 import screen as scr  # noqa: E402
from e64.ext import sread  # noqa: E402
from e64.ports import MidiStream, SimPort  # noqa: E402
from e64.sim import SimE6400, demo_waves  # noqa: E402
from e64.unit import E6400, RemoteError  # noqa: E402


def unit(os_version="4.63", **kw):
    port = SimPort(sim=SimE6400(os=os_version, **kw))
    e = E6400(port, timeout=0.2, key_gap=0, press_gap=0, quiet_gap=0.02)
    return e, port.sim


class Protocol(unittest.TestCase):
    def test_numbers(self):
        for v in (0, 1, 127, 128, 8191, -1, -8192):
            self.assertEqual(p.s14(*p.u14(v)), v)
        self.assertEqual(p.from7(p.v7(0xF7BA00, 5)), 0xF7BA00)
        self.assertEqual(p.from_nibbles(p.nibbles(b"\x00\x7f\x80\xff")), b"\x00\x7f\x80\xff")

    def test_pack7(self):
        data = bytes(range(256)) * 2
        for n in (1, 7, 8, 252, 500):
            self.assertEqual(p.unpack7(p.pack7(data[:n]))[:n], data[:n])
        self.assertTrue(all(b < 0x80 for b in p.pack7(data)))

    def test_sample_dump_packet(self):
        words = [0, 1, 0x7FFF, 0x8000, 0xFFFF] + [0x1234] * 35
        m = p.sds_packet(0, 3, words)
        self.assertEqual(len(m), 127)
        self.assertEqual(p.sds_packet_words(m), words)
        self.assertTrue(all(b < 0x80 for b in m[1:-1]))
        h = p.sds_parse_header(p.sds_header(0, 12, 44100, 4410, (5, 400)))
        self.assertEqual((h["n"], h["frames"], h["loop"], p.rate_from_period(h["period"])), (12, 4410, (5, 400), 44100))

    def test_names(self):
        names = p.param_names()
        self.assertEqual(names["zone.root"], 44)
        self.assertEqual(names["amp_env.rls1.rate"], 78)
        self.assertEqual(len(set(p.KEYS.values())), len(p.KEYS))
        self.assertEqual(p.key_code("ENTER"), 109)
        self.assertEqual(p.key_code("0x5c"), 92)


class Screen(unittest.TestCase):
    def test_round_trip(self):
        sim = SimE6400()
        rows = sim.screen_rows()
        self.assertEqual(scr.decode(scr.encode(rows)), rows)
        self.assertEqual((len(rows), len(rows[0])), (64, 240))
        self.assertEqual(6 + len(scr.encode(rows)) + 1, 2212)      # the unit's reply: F0 18 7F dd ss 50 ... F7

    def test_drawings(self):
        rows = SimE6400().screen_rows()
        lines = scr.art(rows).split("\n")
        self.assertEqual((len(lines), len(lines[1])), (34, 122))
        self.assertTrue(set(scr.art(rows, ascii_only=True)) <= set("#+-| \n"))
        self.assertTrue(scr.png(rows).startswith(b"\x89PNG"))
        self.assertEqual(len(scr.packed(rows)), 1920)
        self.assertEqual(scr.screen_id(rows), scr.screen_id([r[:] for r in rows]))


class Ports(unittest.TestCase):
    def test_midi_stream(self):
        s = MidiStream()
        out = s.feed([0xF0, 0x18, 0xF8, 0x21]) + s.feed([0x00, 0xF7, 0x90, 60, 100, 62, 0, 0xFE, 0xC0, 5])
        self.assertEqual(out, [[0xF8], [0xF0, 0x18, 0x21, 0x00, 0xF7], [0x90, 60, 100], [0x90, 62, 0], [0xFE],
                               [0xC0, 5]])

    def test_rtp_round_trip(self):
        msgs = [[0xF0, 0x18, 0x21, 0, 0x55, 0x60, 0, 0xF7], [0x90, 60, 100]]
        pkt = applemidi.rtp_packet(1, 0, 0x1234, msgs)
        self.assertEqual(applemidi.parse_rtp_midi(pkt), msgs)
        j = applemidi.SysexJoiner()
        self.assertIsNone(j.feed([0xF0, 1, 2, 0xF0]))
        self.assertIsNone(j.feed([0xF7, 3, 0xF0]))
        self.assertEqual(j.feed([0xF7, 4, 0xF7]), [0xF0, 1, 2, 3, 4, 0xF7])


class Unit(unittest.TestCase):
    def test_identity(self):
        e, _ = unit("4.62")
        self.assertEqual(e.identity(), ("4.62", p.E6400_MODEL))

    def test_panel(self):
        e, sim = unit()
        with self.assertRaises(RemoteError):
            e.screen(timeout=0.05)                  # no screen outside a session
        e.open()
        main = e.screen_rows()
        e.press("master", "f1")
        self.assertEqual(sim.page, "master_utils")
        self.assertNotEqual(e.screen_rows(), main)
        e.key("exit")
        e.key("exit")
        self.assertEqual(e.screen_rows(), main)
        self.assertEqual(sim.keys, [92, 98, 94, 94])

    def test_params(self):
        e, sim = unit()
        e.select(3, 0, 0)
        self.assertEqual(e.set_checked(44, 60), 60)
        self.assertEqual(e.set_checked(44, 300), 127)
        e.select(4, 0, 0)
        self.assertEqual(e.get(44), 72)
        e.set_name(p.C_SAMPLE_NAME, 9, "Kick 1")
        self.assertEqual(e.sample_name(9), "Kick 1")

    def test_upload_then_dump(self):
        e, sim = unit("4.62")
        data = [round(9000 * math.sin(i / 7)) for i in range(1000)]
        e.send_sample(20, data, 44100, (100, 900))
        stored, rate, loop = sim.get_sample(20)
        self.assertEqual(stored[2:len(data)], data[2:])     # sent one word early: in place from frame 2,
        self.assertEqual(stored[:2], [0, 0])                    # frames 0 and 1 zero,
        self.assertEqual(stored[len(data):], [0, 0])            # and two frames longer
        self.assertEqual((rate, loop), (44099, (100, 900)))
        back = e.dump(20)
        self.assertEqual(back.data, stored)         # the dump's leading zero word left out
        self.assertEqual(back.rate, 44100)

    def test_dump_max_frames(self):
        e, _ = unit("4.62")
        s = e.dump(1, max_frames=100)
        self.assertEqual(s.data, demo_waves()[1][1][:100])


class Monitor(unittest.TestCase):
    def test_version(self):
        e, _ = unit()
        v = mon.version(e)
        self.assertEqual((v.software, v.monitor, v.gates, v.reserved), ("4.63", 1, 0xFFC3E0, (0xF7B510, 0x8000)))
        e, _ = unit("4.62")
        v = mon.version(e)
        self.assertEqual((v.software, v.monitor, v.reserved), ("4.62", None, None))

    def test_peek_poke(self):
        e, sim = unit()
        data = bytes(range(256)) * 3
        self.assertEqual(mon.poke(e, 0xF7C000, data), 4)
        self.assertEqual(mon.peek(e, 0xF7C000, len(data)), data)
        with self.assertRaises(mon.MonitorError):
            mon.poke(e, 0x10000, b"\0")             # flash: never

    def test_call_and_gates(self):
        e, sim = unit()
        sim.calls[0xF7B600] = lambda msg, ln: 0x1234
        self.assertEqual(mon.call(e, 0xF7B600), 0x1234)
        self.assertEqual(mon.gate(e, "clock", 0xF7B600), 0xF7B600)
        self.assertEqual(mon.gate(e, "clock", None), 0)

    def test_sread_fetch(self):
        e, sim = unit()
        self.assertEqual(mon.ext_status(e, "sread"), "not installed")
        name, words, loop = demo_waves()[2]
        s = mon.fetch_sample(e, 2)
        self.assertEqual((s.data, s.loop, s.rate, s.name), (words, loop, 44100, name))
        self.assertEqual(mon.ext_status(e, "sread"), "installed")
        self.assertFalse(mon.ext_install(e, "sread"))
        mon.ext_remove(e, "sread")
        self.assertEqual(mon.ext_status(e, "sread"), "uploaded, gate elsewhere")

    def test_sread_large(self):
        e, sim = unit(demo=False)
        words = [(i * 37) % 65536 - 32768 for i in range(20000)]    # more than one 16 KB request
        sim.put_sample(5, words)
        self.assertEqual(mon.fetch_sample(e, 5).data, words)

    def test_sread_refused_and_create_sample(self):
        e, sim = unit()
        mon.ext_install(e, "sread")
        e.send(sread.request(0, 0, 0))
        self.assertEqual(sread.reply(e.wait_for(lambda m: sread.reply(m, 0) is not None), 0)[0], sread.REFUSED)
        sim.page = "create_sample"
        with self.assertRaisesRegex(mon.MonitorError, "Create Sample"):
            mon.fetch_sample(e, 1)

    def test_rate_fix(self):
        e, sim = unit()
        e.send_sample(30, [0] * 200, 44100)
        self.assertEqual(sim.get_sample(30)[1], 44099)
        mon.set_rate(e, 30, 44100)
        self.assertEqual(mon.sample_header(e, 30)["rate"], 44100)

    def test_stock_ignores_monitor(self):
        e, _ = unit("4.62")
        self.assertIsNone(mon.ping(e, timeout=0.05))
        with self.assertRaises(mon.MonitorError):
            mon.require(e)

    def test_diagnostics_trap(self):
        e, sim = unit()
        e.press("master", "f1", "f5", "f6")
        self.assertEqual(sim.page, "test_running")
        self.assertIsNone(e.identity(timeout=0.05))


class Traps(unittest.TestCase):
    def test_check(self):
        self.assertEqual(len(traps.check(["master", "f1", "f5"])), 1)
        self.assertEqual(len(traps.check(["exit", "sample_manage", "f3"])), 1)
        self.assertEqual(traps.check(["master", "f1", "exit", "f5"]), [])


class Wav(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.wav"
            data = [-32768, -1, 0, 1, 32767] * 10
            wavfile.write(f, data, 22050, (3, 40))
            self.assertEqual(wavfile.read(f), (data, 22050, (3, 40)))
            wavfile.write(f, data, 44100)
            self.assertEqual(wavfile.read(f), (data, 44100, None))


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--port", "sim", *args])
        return code, out.getvalue(), err.getvalue()

    def test_commands(self):
        self.assertIn("EOS 4.63 (patched; monitor v1)", self.run_cli("info")[1])
        self.assertIn("EOS 4.62 (stock)", self.run_cli("--port", "sim:4.62", "info")[1])
        self.assertIn("S001 Sim Sine 440", self.run_cli("names", "samples", "0-2")[1])
        self.assertIn("zone.root = 127", self.run_cli("set", "zone.root", "200")[1])
        self.assertIn("00FFC3F0  00 00 00 00 00 00 00 00  00 F7 B5 10 00 00 80 00",
                      self.run_cli("mon", "peek", "0xFFC3E0", "32")[1])
        self.assertEqual(self.run_cli("screen")[1].count("\n"), 34)
        code, out, err = self.run_cli("key", "master", "f1", "f5")
        self.assertEqual(code, 1)
        self.assertIn("Diagnostics", err)
        self.assertIn("-> 3 keys", self.run_cli("key", "master", "f1", "f5", "--yes")[1])

    def test_sample_get(self):
        with tempfile.TemporaryDirectory() as d:
            for extra in ((), ("--dump",)):
                f = str(Path(d) / "s.wav")
                code, out, _ = self.run_cli("sample", "get", "2", "-o", f, *extra)
                self.assertEqual(code, 0, out)
                self.assertEqual(wavfile.read(f)[0], demo_waves()[2][1])

    def test_key_log(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_cli("key", "master", "--log", d)
            self.assertEqual(len((Path(d) / "navlog.jsonl").read_text().splitlines()), 1)
            self.assertEqual(len(list((Path(d) / "screens").glob("*.bits"))), 2)


class Repo(unittest.TestCase):
    def test_sread_source(self):
        if not shutil.which("m68k-elf-as"):
            self.skipTest("m68k-elf-as not installed")
        r = subprocess.run([sys.executable, str(ROOT / "tools/build_sread.py")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
