"""The gates in glance_flash.py: what it refuses before anything is erased or written."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from intelhex import IntelHex
except ImportError:  # the bridge's venv has no intelhex; the glance-swd venv does
    IntelHex = None

import glance_flash as gf  # noqa: E402

FAMILY_FACTS = {"locked": False, "part": "nRF52832", "flash_bytes": 512 * 1024, "hardened_approtect": False,
                "clock": "family", "ble_address": "F6:E0:EA:4A:DC:85", "build_code": "E1"}


class ChipGate(unittest.TestCase):
    def test_family_passes(self):
        gf.check_chip(FAMILY_FACTS)

    def test_refusals(self):
        for change in ({"locked": True}, {"clock": "shop"}, {"clock": None}, {"hardened_approtect": True},
                       {"part": "nRF52840"}, {"flash_bytes": 256 * 1024}):
            with self.subTest(change=change), self.assertRaises(gf.Refused):
                gf.check_chip(dict(FAMILY_FACTS, **change))


def make_backup(folder, address="F6:E0:EA:4A:DC:85", flash=None, changed=()):
    folder.mkdir(parents=True)
    files = {"flash.bin": flash or b"\x00\x04\x00\x20\xe5\x08\x00\x00" + b"\xff" * (512 * 1024 - 8),
             "uicr.bin": b"\xff" * 1024, "ficr.bin": b"\xff" * 4096,
             "info.json": json.dumps({"ble_address": address, "unreadable": {"uicr": [], "ficr": []},
                                       "flash_pages_changed_between_reads": list(changed)}).encode()}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    (folder / "SHA256SUMS").write_text("".join("%s  %s\n" % (hashlib.sha256(d).hexdigest(), n)
                                               for n, d in sorted(files.items())))
    return folder


class BackupGate(unittest.TestCase):
    ADDR = "F6:E0:EA:4A:DC:85"

    def test_good_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            gf.backup_of(make_backup(Path(tmp) / "2026-12-15-family"), self.ADDR)

    def test_other_chip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = make_backup(Path(tmp) / "2026-12-15-shop", address="AA:BB:CC:DD:EE:FF")
            with self.assertRaises(gf.Refused):
                gf.backup_of(folder, self.ADDR)

    def test_tampered_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = make_backup(Path(tmp) / "2026-12-15-family")
            (folder / "flash.bin").write_bytes(b"\x00" * (512 * 1024))
            with self.assertRaises(gf.Refused):
                gf.backup_of(folder, self.ADDR)

    def test_sums_must_list_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = make_backup(Path(tmp) / "x")
            lines = (folder / "SHA256SUMS").read_text().splitlines()
            (folder / "SHA256SUMS").write_text("\n".join(l for l in lines if "flash.bin" not in l) + "\n\n")
            with self.assertRaises(gf.Refused):
                gf.verified_backup(folder)
            (folder / "SHA256SUMS").write_text("")
            with self.assertRaises(gf.Refused):
                gf.verified_backup(folder)

    def test_blank_line_is_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = make_backup(Path(tmp) / "x")
            (folder / "SHA256SUMS").write_text("\n" + (folder / "SHA256SUMS").read_text() + "\n")
            gf.verified_backup(folder)

    def test_short_flash(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_backup(Path(tmp) / "x", flash=b"\x00" * 1024)
            with self.assertRaises(gf.Refused):
                gf.verified_backup(Path(tmp) / "x")

    def test_blank_flash(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_backup(Path(tmp) / "x", flash=b"\xff" * (512 * 1024))
            with self.assertRaises(gf.Refused):
                gf.verified_backup(Path(tmp) / "x")

    def test_torn_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_backup(Path(tmp) / "x", changed=["0x7F000"])
            with self.assertRaises(gf.Refused):
                gf.verified_backup(Path(tmp) / "x")


@unittest.skipIf(IntelHex is None, "intelhex not installed (run with ~/.venvs/glance-swd)")
class ImageGate(unittest.TestCase):
    def image(self, sp=0x20010000, reset=0x225, extra=None):
        ih = IntelHex()
        ih.frombytes(sp.to_bytes(4, "little") + reset.to_bytes(4, "little"), offset=0)
        for addr, data in (extra or {}).items():
            ih.frombytes(data, offset=addr)
        return ih

    def test_good(self):
        gf.check_image(self.image(extra={0x10001200: b"\x15\0\0\0" * 2 + b"\xff" * 4 + b"\xfe\xff\xff\xff"}))

    def test_refusals(self):
        bad = [dict(sp=0x10000000), dict(sp=0x20010004 + 4), dict(reset=0x224), dict(reset=0x80001),
               dict(extra={0x10001208: b"\x00\0\0\0"}), dict(extra={0x10000000: b"\0" * 4}),
               dict(extra={0x7FFFE: b"\0" * 4}), dict(extra={0x20000000: b"\0" * 4})]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(gf.Refused):
                gf.check_image(self.image(**kw))

    def test_backup_image_keeps_used_pages_and_uicr(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = make_backup(Path(tmp) / "b")
            ih = gf.backup_image(folder)
            self.assertEqual(ih.segments(), [(0, 4096), (0x10001000, 0x10001400)])
            gf.check_image(ih)

    def test_expected_contents_pad_with_erased(self):
        flash, uicr = gf.expected_contents(self.image(extra={0x10001200: b"\x15\0\0\0"}))
        self.assertEqual((len(flash), len(uicr)), (512 * 1024, 1024))
        self.assertEqual(flash[8:], b"\xff" * (512 * 1024 - 8))
        self.assertEqual(uicr[0x200:0x208], b"\x15\0\0\0\xff\xff\xff\xff")

    def test_hello_hex_if_built(self):
        path = Path(__file__).resolve().parent.parent / "firmware" / "hello" / "hello.hex"
        if not path.exists():
            self.skipTest("hello.hex not built")
        gf.check_image(IntelHex(str(path)))


class ExternalFlashSize(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(gf.xf_size(0xEF4016), 4 * 1024 * 1024)     # a W25Q32
        self.assertEqual(gf.xf_size(0xC22018), 16 * 1024 * 1024)
        for bad in (0, 0xFFFFFF, 0xEF4019, 0xEF400F):
            self.assertIsNone(gf.xf_size(bad))


if __name__ == "__main__":
    unittest.main()
