"""repair_stock_clock.py: pairing the stock clock again, against a fake bluetoothctl that answers like the real
one did on 12-14 and 12-15 (the passkey question ends without a newline).

    .venv/bin/python -m unittest discover -s tests
"""
import io
import sys
import textwrap
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import repair_stock_clock as rsc  # noqa: E402

ADDR = rsc.STOCK_ADDR

# A stand-in for bluetoothctl. MODE picks how the pairing goes: passkey, nopin, fail, or absent (never seen).
FAKE = textwrap.dedent(f"""
    import re, sys
    mode = sys.argv[1]
    def out(s):
        sys.stdout.write(s); sys.stdout.flush()
    out("Agent registered\\n\\x1b[0;94m[bluetooth]\\x1b[0m# ")
    for line in sys.stdin:
        line = line.strip()
        if line == "scan on":
            out("Discovery started\\r\\n")
            if mode != "absent":
                out("[\\x1b[0;92mNEW\\x1b[0m] Device {ADDR} TOZO-T10\\r\\n")
        elif line.startswith("pair "):
            out("Attempting to pair with {ADDR}\\n[CHG] Device {ADDR} Connected: yes\\n")
            if mode == "passkey":
                out("Request passkey\\n[agent] Enter passkey (number in 0-999999): ")
            elif mode == "nopin":
                out("Pairing successful\\n")
            elif mode == "fail":
                out("Failed to pair: org.bluez.Error.AuthenticationFailed\\n")
        elif re.fullmatch(r"\\d{{6}}", line):
            out("[CHG] Device {ADDR} Paired: yes\\nPairing successful\\n" if line == "751967"
                else "Failed to pair: org.bluez.Error.AuthenticationFailed\\n")
        elif line.startswith("trust "):
            out("[CHG] Device {ADDR} Trusted: yes\\nChanging {ADDR} trust succeeded\\n")
        elif line == "quit":
            break
""")

real_sleep = time.sleep


def fake_bt(mode):
    return rsc.Bluetoothctl(cmd=(sys.executable, "-c", FAKE, mode))


class PairTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(rsc.time, "sleep", lambda s: real_sleep(min(s, 0.02)))
        p.start()
        self.addCleanup(p.stop)

    def pair(self, mode, typed=("751967",)):
        bt = fake_bt(mode)
        out = io.StringIO()
        try:
            with mock.patch("builtins.input", side_effect=list(typed)), mock.patch.object(rsc, "SCAN_S", 1), \
                    mock.patch.object(rsc, "PAIR_S", 2), redirect_stdout(out):
                ok = rsc.pair(ADDR, bt)
        finally:
            bt.close()
        return ok, out.getvalue()

    def test_passkey_pairs_and_trusts(self):
        ok, out = self.pair("passkey")
        self.assertTrue(ok, out)
        self.assertIn("found it: TOZO-T10", out)
        self.assertIn("Paired.", out)
        self.assertIn("Trusted.", out)

    def test_wrong_passkey_fails(self):
        ok, out = self.pair("passkey", typed=("123456",))
        self.assertFalse(ok)
        self.assertIn("AuthenticationFailed", out)

    def test_bad_entry_is_asked_again(self):
        ok, out = self.pair("passkey", typed=("7519", "751967"))
        self.assertTrue(ok, out)
        self.assertIn("isn't six digits", out)

    def test_giving_up_on_the_passkey(self):
        ok, out = self.pair("passkey", typed=("",))
        self.assertFalse(ok)
        self.assertIn("Gave up", out)

    def test_pairing_without_a_passkey_warns(self):
        ok, out = self.pair("nopin", typed=())
        self.assertTrue(ok, out)
        self.assertIn("without asking for a passkey", out)

    def test_refused_pairing(self):
        ok, out = self.pair("fail", typed=())
        self.assertFalse(ok)
        self.assertIn("Pairing failed", out)

    def test_clock_not_advertising(self):
        ok, out = self.pair("absent", typed=())
        self.assertFalse(ok)
        self.assertIn("isn't advertising", out)


class HelpersTest(unittest.TestCase):
    def test_clean_strips_colours_and_returns(self):
        self.assertEqual(rsc.clean("[\x1b[0;92mNEW\x1b[0m] Device X\r\n"), "[NEW] Device X\n\n")

    def test_device_pattern_only_matches_this_clock(self):
        import re
        self.assertIsNone(re.search(rsc.device_pattern(ADDR), "[NEW] Device 12:34:56:78:9A:BC TOZO-T10"))
        self.assertEqual(re.search(rsc.device_pattern(ADDR), f"[NEW] Device {ADDR} TOZO-T10").group(1),
                         " TOZO-T10")

    def test_shop_settings_are_complete(self):
        sys.path.insert(0, str(rsc.HERE / "glance"))
        import glance_pb2 as pb
        self.assertEqual(rsc.shop_settings(pb).FindInitializationErrors(), [])

    def test_colour_code_split_across_reads(self):
        script = ("import sys, time\n"
                  "sys.stdout.write('[NEW] Dev\\x1b[0'); sys.stdout.flush(); time.sleep(0.2)\n"
                  f"sys.stdout.write(';92mice {ADDR} TOZO-T10\\n'); sys.stdout.flush(); sys.stdin.readline()\n")
        bt = rsc.Bluetoothctl(cmd=(sys.executable, "-c", script))
        try:
            self.assertIsNotNone(bt.wait_for([rsc.device_pattern(ADDR)], 3))
        finally:
            bt.close()

    def test_settings_the_clock_kept_win(self):
        sys.path.insert(0, str(rsc.HERE / "glance"))
        import glance_pb2 as pb
        kept = pb.Settings()
        kept.nightModeEnabled = True
        full = rsc.shop_settings(pb)
        full.MergeFrom(kept)
        self.assertTrue(full.nightModeEnabled)
        self.assertEqual(full.dnd.fromHour, 23)
        self.assertEqual(full.FindInitializationErrors(), [])

    def test_a_config_that_doesnt_parse_means_not_driven(self):
        with mock.patch("config.load", side_effect=ValueError("bad toml")):
            self.assertFalse(rsc.glanced_drives(ADDR))

    def test_glanced_drives(self):
        with mock.patch("config.load", return_value={"clocks": {"shop": {"address": ADDR.lower()}}}):
            self.assertTrue(rsc.glanced_drives(ADDR))
        with mock.patch("config.load", return_value={"clocks": {"shop": {"address": "F6:E0:EB:4A:DC:85"}}}):
            self.assertFalse(rsc.glanced_drives(ADDR))


if __name__ == "__main__":
    unittest.main()
