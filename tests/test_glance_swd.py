"""glance_swd.py against a stand-in nRF52832 debug port (no probe, no clock). Mostly: that nothing it can
do writes, erases or unlocks.

    .venv/bin/python -m unittest discover -s tests
"""
import hashlib
import json
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import glance_swd as s  # noqa: E402


class StandInChip:
    """DP and AP registers of an nRF52832 as far as SWD reads go, with a memory map behind the AHB-AP.
    Records every write that reaches it."""

    def __init__(self, locked=False, address=(0xC2B4324A, 0xF26C), variant=b"AAE0", fault_from=None):
        self.locked = locked
        self.fault_from = fault_from  # FICR/UICR addresses at or past this fault
        self.writes = []
        self.select = 0
        self.ctrl_stat = 0
        self.csw = 0x23000040
        self.tar = 0
        self.mem = {}
        flash = bytes((i * 7 + (i >> 9)) & 0xFF for i in range(512 * 1024))
        for a in range(0, len(flash), 4):
            self.mem[a] = int.from_bytes(flash[a:a + 4], "little")
        self.flash = flash
        ficr = {s.FICR_CODEPAGESIZE: 4096, s.FICR_CODESIZE: 128, s.FICR_DEVICEADDRTYPE: 1,
                s.FICR_DEVICEADDR0: address[0], s.FICR_DEVICEADDR1: address[1], s.FICR_PART: 0x52832,
                s.FICR_VARIANT: int.from_bytes(variant, "big"), s.FICR_PACKAGE: 0x2000,
                s.FICR_RAM: 64, s.FICR_FLASH: 512}
        for a in range(0, s.FICR_LEN, 4):
            self.mem[s.FICR + a] = ficr.get(a, 0xFFFFFFFF)
        for a in range(0, s.UICR_LEN, 4):
            self.mem[s.UICR + a] = 0xFFFFFF00 if a == 0x208 else 0xFFFFFFFF
        self.changing = None  # an address whose word changes on every read

    def swj_sequence(self, length, bits):
        pass

    def read_dp(self, addr):
        if addr == s.DP_IDCODE:
            return s.NRF52_DP_IDCODE
        if addr == s.DP_CTRL_STAT:
            return self.ctrl_stat | (s.CTRL_STAT_POWER_ACK if self.ctrl_stat else 0)
        raise AssertionError("unexpected DP read 0x%X" % addr)

    def write_dp(self, addr, value):
        self.writes.append(("DP", addr, value))
        if addr == s.DP_SELECT:
            self.select = value
        elif addr == s.DP_CTRL_STAT:
            self.ctrl_stat = value

    def _ap(self):
        return self.select >> 24, (self.select >> 4) & 0xF

    def read_ap(self, addr):
        ap, bank = self._ap()
        reg = (bank << 4) | addr
        if ap == s.CTRL_AP:
            return {s.AP_IDR: 0x12880000, s.CTRL_AP_APPROTECTSTATUS: 0 if self.locked else 1}.get(reg, 0)
        if ap == s.AHB_AP:
            if self.locked:
                raise IOError("AHB-AP blocked")
            if reg == s.AP_CSW:
                return self.csw
            if reg == s.AP_DRW:
                return self.read_ap_multiple(addr, 1)[0]
            if reg == s.AP_IDR:
                return 0x24770011
        raise AssertionError("unexpected AP read %d 0x%X" % (ap, reg))

    def write_ap(self, addr, value):
        ap, bank = self._ap()
        self.writes.append(("AP%d" % ap, (bank << 4) | addr, value))
        if addr == s.AP_CSW:
            self.csw = value
        elif addr == s.AP_TAR:
            self.tar = value

    def read_ap_multiple(self, addr, count):
        assert self._ap() == (s.AHB_AP, 0) and addr == s.AP_DRW
        assert self.csw & 0x3F == 0x12, "CSW not set for 32-bit auto-increment"
        assert (self.tar % 1024) + 4 * count <= 1024, "read crosses a 1 KB boundary"
        if self.locked:
            raise IOError("AHB-AP blocked")
        out = []
        for _ in range(count):
            if self.fault_from is not None and self.tar >= self.fault_from:
                raise IOError("bus fault")
            if self.tar == self.changing:
                self.mem[self.tar] = (self.mem[self.tar] + 1) & 0xFFFFFFFF
            out.append(self.mem[self.tar])
            self.tar += 4
        return out


ALLOWED = {("DP", s.DP_ABORT), ("DP", s.DP_CTRL_STAT), ("DP", s.DP_SELECT), ("AP0", s.AP_CSW), ("AP0", s.AP_TAR)}


def attached(chip_model):
    chip = s.Chip(s.ReadOnlyLink(chip_model))
    chip.attach()
    return chip


class Guard(unittest.TestCase):
    def setUp(self):
        self.model = StandInChip()
        self.link = s.ReadOnlyLink(self.model)

    def refused(self, fn, *args):
        with self.assertRaises(s.ReadOnlyViolation):
            fn(*args)

    def test_ctrl_ap_writes_refused(self):
        self.link.write_dp(s.DP_SELECT, s.CTRL_AP << 24)
        for reg in (0x00, 0x04, 0x08, 0x0C):  # RESET, ERASEALL, ...
            self.refused(self.link.write_ap, reg, 1)

    def test_memory_writes_refused(self):
        self.link.write_dp(s.DP_SELECT, 0)
        self.refused(self.link.write_ap, s.AP_DRW, 0x5A)
        self.refused(self.link.write_ap, 0x10, 0)   # banked data registers BD0..3
        self.refused(self.link.write_ap, 0x08, 0)

    def test_banked_data_registers_refused(self):
        self.link.write_dp(s.DP_SELECT, (s.AHB_AP << 24) | (1 << 4))  # bank 1: 0x14 is BD1
        self.refused(self.link.write_ap, s.AP_TAR, 0)
        self.refused(self.link.write_ap, s.AP_CSW, 0)
        self.link.write_dp(s.DP_SELECT, (s.AHB_AP << 24) | (0xF << 4))
        self.refused(self.link.write_ap, s.AP_CSW, 0)

    def test_ap_write_before_select_refused(self):
        self.refused(self.link.write_ap, s.AP_TAR, 0)

    def test_dp_writes_limited(self):
        self.refused(self.link.write_dp, s.DP_CTRL_STAT, 0x50000020)  # power-up plus something else
        self.refused(self.link.write_dp, s.DP_ABORT, 0x1)              # DAPABORT
        self.refused(self.link.write_dp, s.DP_SELECT, 2 << 24)         # an AP that isn't there
        self.refused(self.link.write_dp, s.DP_SELECT, 1)               # DP bank select
        self.refused(self.link.write_dp, s.DP_RDBUFF, 0)

    def test_refused_writes_never_reach_the_probe(self):
        self.link.write_dp(s.DP_SELECT, s.CTRL_AP << 24)
        self.model.writes.clear()
        self.refused(self.link.write_ap, 0x04, 1)
        self.assertEqual(self.model.writes, [])

    def test_no_erase_or_reset_in_the_source(self):
        src = (Path(s.__file__)).read_text()
        code = "\n".join(l.split("#")[0] for l in src.splitlines())
        code = re.sub(r'"""[\s\S]*?"""', "", code)
        for word in ("assert_reset", "mass_erase", "ERASEALL", "write_memory", "write_ap_multiple",
                     "nrf52_recover", "ConnectHelper", "_probe.reset", "target_nRF52", "auto_unlock=True"):
            self.assertNotIn(word, code)
        # The only Session is pyOCD's options-only one: no probe, so no board or target is built.
        sessions = re.findall(r"Session\([^)]*\)", code)
        self.assertEqual(sessions, ["Session(None, auto_unlock=False, config_file=None, no_config=True)"])

    def test_no_command_or_flag_that_writes(self):
        for argv in (["erase"], ["recover"], ["unlock"], ["write"], ["check", "--recover"],
                     ["dump", "--unlock"], ["--recover", "check"]):
            with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr"):
                s.main(argv)


class Check(unittest.TestCase):
    def test_unlocked(self):
        model = StandInChip()
        lines = []
        with unittest.mock.patch.object(s, "known_clocks", return_value={"F2:6C:C2:B4:32:4A": "shop"}):
            r = s.check(attached(model), say=lines.append)
        self.assertFalse(r["locked"])
        self.assertEqual((r["part"], r["variant"], r["package"]), ("nRF52832", "AAE0", "QF"))
        self.assertEqual(r["flash_bytes"], 512 * 1024)
        self.assertEqual(r["ble_address"], "F2:6C:C2:B4:32:4A")
        self.assertEqual(r["clock"], "shop")
        self.assertFalse(r["hardened_approtect"])
        self.assertTrue(any("the shop clock" in line for line in lines))
        self.assertTrue({(w[0], w[1]) for w in model.writes} <= ALLOWED)

    def test_hardened_revision(self):
        r = s.check(attached(StandInChip(variant=b"AAG0")), say=lambda _: None)
        self.assertTrue(r["hardened_approtect"])

    def test_locked_reads_ctrl_ap_only(self):
        model = StandInChip(locked=True)
        lines = []
        r = s.check(attached(model), say=lines.append)
        self.assertTrue(r["locked"])
        self.assertNotIn("part", r)
        self.assertTrue(lines[1].startswith("LOCKED"))
        self.assertTrue({(w[0], w[1]) for w in model.writes} <= ALLOWED)

    def test_not_an_nrf52_stops(self):
        model = StandInChip()
        model.read_ap = lambda addr: 0x04770031
        with self.assertRaises(RuntimeError):
            s.check(attached(model), say=lambda _: None)

    def test_detach_drops_power_request(self):
        model = StandInChip()
        chip = attached(model)
        chip.detach()
        self.assertEqual(model.writes[-1], ("DP", s.DP_CTRL_STAT, 0))

    def test_address_from_ficr(self):
        self.assertEqual(s.ble_address(0xEA4ADC85, 0x36E0), "F6:E0:EA:4A:DC:85")

    def test_known_clocks_reads_commented_out_ones(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            p.write_text('[clocks.shop]\naddress = "F2:6C:C2:B4:32:4A"\n\n[clocks.shop.mail]\naddress = "x"\n'
                         '# [clocks.family]\n# address = "f6:e0:ea:4a:dc:85"\n[desktop]\naddress = "00:00:00:00:00:00"\n'
                         '# The address = "11:22:33:44:55:66" line goes under the clock\n')
            self.assertEqual(s.known_clocks(p), {"F2:6C:C2:B4:32:4A": "shop", "F6:E0:EA:4A:DC:85": "family"})


class Dump(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        patcher = unittest.mock.patch.object(s, "known_clocks", return_value={"F6:E0:EA:4A:DC:85": "family"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_dump_files_and_sums(self):
        model = StandInChip(address=(0xEA4ADC85, 0x36E0))
        folder = s.dump(attached(model), out=self.out, say=lambda _: None)
        self.assertTrue(folder.name.endswith("-family"))
        self.assertEqual((folder / "flash.bin").read_bytes(), model.flash)
        self.assertEqual(len((folder / "uicr.bin").read_bytes()), s.UICR_LEN)
        self.assertEqual(len((folder / "ficr.bin").read_bytes()), s.FICR_LEN)
        for line in (folder / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), digest)
        info = json.loads((folder / "info.json").read_text())
        self.assertEqual(info["flash_pages_changed_between_reads"], [])
        self.assertEqual(info["uicr_approtect"], "0xFFFFFF00")
        self.assertTrue({(w[0], w[1]) for w in model.writes} <= ALLOWED)

    def test_locked_dumps_nothing(self):
        with self.assertRaises(s.Locked):
            s.dump(attached(StandInChip(locked=True)), out=self.out, say=lambda _: None)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_garbled_ficr_saves_nothing(self):
        model = StandInChip()
        model.mem[s.FICR + s.FICR_CODESIZE] = 0
        with self.assertRaises(RuntimeError):
            s.dump(attached(model), out=self.out, say=lambda _: None)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_failed_flash_read_saves_nothing(self):
        model = StandInChip()
        real = model.read_ap_multiple

        def broken(addr, count):
            if model.tar >= 0x40000 and model.tar < 0x80000:
                raise IOError("wire fell off")
            return real(addr, count)
        model.read_ap_multiple = broken
        with self.assertRaises(IOError):
            s.dump(attached(model), out=self.out, say=lambda _: None)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_a_passing_fault_is_read_again(self):
        model = StandInChip()
        real, failed = model.read_ap_multiple, []

        def flaky(addr, count):
            if model.tar == 0x20000 and not failed:
                failed.append(1)
                raise IOError("one bad transfer")
            return real(addr, count)
        model.read_ap_multiple = flaky
        folder = s.dump(attached(model), out=self.out, say=lambda _: None, verify=False)
        self.assertEqual((folder / "flash.bin").read_bytes(), model.flash)
        self.assertEqual(failed, [1])
        self.assertIn(("DP", s.DP_ABORT, s.ABORT_CLEAR_ALL), model.writes[5:])

    def test_page_changed_while_running(self):
        model = StandInChip()
        model.changing = 0x7F004
        folder = s.dump(attached(model), out=self.out, say=lambda _: None)
        self.assertEqual(json.loads((folder / "info.json").read_text())["flash_pages_changed_between_reads"],
                         ["0x7F000"])

    def test_unreadable_ficr_tail_noted(self):
        model = StandInChip(fault_from=s.FICR + 0x800)
        folder = s.dump(attached(model), out=self.out, say=lambda _: None)
        info = json.loads((folder / "info.json").read_text())
        self.assertEqual(len(info["unreadable"]["ficr"]), 8)
        self.assertEqual((folder / "ficr.bin").read_bytes()[0x800:], b"\xff" * 0x800)

    def test_second_dump_same_day_new_folder(self):
        a = s.dump(attached(StandInChip()), out=self.out, say=lambda _: None, verify=False)
        b = s.dump(attached(StandInChip()), out=self.out, say=lambda _: None, verify=False)
        self.assertNotEqual(a, b)
        self.assertTrue((a / "flash.bin").exists() and (b / "flash.bin").exists())


if __name__ == "__main__":
    unittest.main()
