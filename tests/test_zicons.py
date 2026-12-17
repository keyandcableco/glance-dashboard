"""Firmware 0.18's 8x8 icons from glanced: the running version read over MCUmgr on every link, then an icon ahead
of a message's words and an agenda entry's label; none on an older clock, where the bytes would show as '?'.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import zclock  # noqa: E402
import zrings  # noqa: E402
from test_zclock import make_clock  # noqa: E402
from test_zrings import NOW, FakeCheckins, Firmware14  # noqa: E402


def tstr(s):
    b = s.encode()
    return bytes([0x60 | len(b)]) + b


def image(slot, version, active):
    """One image as zcbor writes it: an indefinite map."""
    return (b"\xbf" + tstr("slot") + bytes([slot]) + tstr("version") + tstr(version) + tstr("hash") + b"\x58\x20"
            + bytes(range(32)) + tstr("bootable") + b"\xf5" + tstr("pending") + b"\xf4" + tstr("confirmed")
            + (b"\xf5" if active else b"\xf4") + tstr("active") + (b"\xf5" if active else b"\xf4")
            + tstr("permanent") + b"\xf4" + b"\xff")


def answer(body, seq=zclock.SMP_SEQ, op=1):
    return bytes([op, 0]) + len(body).to_bytes(2, "big") + bytes([0, 1, seq, 0]) + body


STATE = b"\xbf" + tstr("images") + b"\x9f" + image(0, "0.18.0", True) + image(1, "0.17.0", False) + b"\xff" \
    + tstr("splitStatus") + b"\x00" + b"\xff"


class Firmware18(Firmware14):
    """Firmware14 that also answers MCUmgr's image state read, in 20-byte notifications (a small MTU)."""

    def __init__(self, state=STATE, answers=True):
        super().__init__()
        self.state, self.answers, self.notify, self.stopped = state, answers, None, False

    async def start_notify(self, char, callback):
        assert char == zclock.SMP_CHR
        self.notify = callback

    async def stop_notify(self, char):
        self.stopped = True

    async def write_gatt_char(self, char, data, response=True):
        if char != zclock.SMP_CHR:
            return await super().write_gatt_char(char, data, response)
        assert (bytes(data), response) == (zclock.SMP_STATE_READ, False)
        if self.answers:
            whole = answer(self.state)
            loop = asyncio.get_running_loop()
            for i in range(0, len(whole), 20):
                loop.call_soon(self.notify, char, bytearray(whole[i:i + 20]))


class Cbor(unittest.TestCase):
    def test_values(self):
        c = zclock.cbor
        self.assertEqual(c(b"\xa1" + tstr("abc") + b"\x82\x01\x20"), {"abc": [1, -1]})
        self.assertEqual(c(b"\x19\x01\x00"), 256)
        self.assertEqual(c(b"\x7f" + tstr("ab") + tstr("c") + b"\xff"), "abc")
        self.assertEqual(c(b"\xc1\x1a\x00\x01\x00\x00"), 65536)  # a tag: its value
        self.assertEqual(c(b"\x9f\xf5\xf4\xf6\xff"), [True, False, None])

    def test_bad(self):
        for data in (b"", b"\x62a", b"\xff", b"\xf9\x00\x00", b"\x82\x01\xff", b"\xbf\x01\xff", b"\x1f",
                     b"\x7f\x01\xff", b"\xa1\x80\x01", b"\xc1" * 5000):
            with self.subTest(data=data), self.assertRaises(ValueError):
                zclock.cbor(data)


class Version(unittest.TestCase):
    def test_the_active_image(self):
        self.assertEqual(zclock.image_version(answer(STATE)), "0.18.0")
        none_active = b"\xbf" + tstr("images") + b"\x9f" + image(0, "0.18.0", False) + b"\xff\xff"
        self.assertIsNone(zclock.image_version(answer(none_active)))

    def test_not_an_answer(self):
        for data in (answer(STATE, seq=1), answer(STATE, op=0), b"\x01\x00", answer(b"\xa1" + tstr("rc") + b"\x08")):
            with self.subTest(data=data[:8]), self.assertRaises(ValueError):
                zclock.image_version(data)

    def test_tuples(self):
        t = zclock.version_tuple
        self.assertEqual([t("0.18.0"), t("0.17.0"), t("1.2"), t(None), t("0.18.3+2")], [(0, 18, 0), (0, 17, 0), (), (), (0, 18, 3)])
        self.assertTrue(t("0.18.0") >= zrings.ICONS_FROM > t("0.17.0") > t(None))

    def test_read_in_pieces(self):
        fw = Firmware18()
        self.assertEqual(asyncio.run(zclock.firmware_version(fw)), "0.18.0")
        self.assertTrue(fw.stopped)

    def test_no_answer(self):
        fw = Firmware18(answers=False)
        with self.assertRaises(asyncio.TimeoutError):
            asyncio.run(zclock.firmware_version(fw, wait=0.05))
        self.assertTrue(fw.stopped)


class Learn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)

    def test_018_017_and_unread(self):
        asyncio.run(self.clock.learn_firmware(Firmware18()))
        self.assertEqual((self.clock.firmware, self.clock.icons), ("0.18.0", True))
        old = b"\xbf" + tstr("images") + b"\x9f" + image(0, "0.17.0", True) + b"\xff\xff"
        asyncio.run(self.clock.learn_firmware(Firmware18(old)))
        self.assertEqual((self.clock.firmware, self.clock.icons), ("0.17.0", False))
        none_active = b"\xbf" + tstr("images") + b"\x9f" + image(0, "0.18.0", False) + b"\xff\xff"
        with self.assertLogs("glanced.zclock", "WARNING"):
            asyncio.run(self.clock.learn_firmware(Firmware18(none_active)))
        self.assertEqual((self.clock.firmware, self.clock.icons), (None, False))
        self.clock.firmware, self.clock.icons = "0.18.0", True
        with self.assertLogs("glanced.zclock", "WARNING"):
            asyncio.run(self.clock.learn_firmware(Firmware14()))  # no notify at all: an older bleak stand-in
        self.assertEqual((self.clock.firmware, self.clock.icons), (None, False))


class Messages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready = True
        now = time.time()
        self.clock.unread.items = [
            {"id": "p", "kind": "pickup", "source": "pickup", "text": "PICKUP NOW SAM", "due": now - 60, "time": 5},
            {"id": "m", "kind": "checkin", "source": "checkin", "text": "TAKE YOUR MEDS", "time": 4},
            {"id": "t", "source": "text", "text": "SAM: ON MY WAY", "time": 3},
        ]

    def texts(self):
        return sorted(self.clock.client.texts())

    def test_icons_on_018(self):
        self.clock.icons = True
        asyncio.run(self.clock.sync())
        self.assertEqual(self.texts(), ["\x01 PICKUP NOW SAM", "\x02 TAKE YOUR MEDS", "\x03 SAM: ON MY WAY"])
        self.clock.order = [m[0] for m in self.clock.client.msgs]
        shown = sorted(m["text"] for m in self.clock.panel_json()["messages"])
        self.assertEqual(shown, ["✉ SAM: ON MY WAY", "💊 TAKE YOUR MEDS", "🚗 PICKUP NOW SAM"])

    def test_none_before_018(self):
        asyncio.run(self.clock.sync())
        self.assertEqual(self.texts(), ["PICKUP NOW SAM", "SAM: ON MY WAY", "TAKE YOUR MEDS"])

    def test_kept_alert_and_the_cut(self):
        self.clock.icons = True
        self.clock.unread.items = []
        asyncio.run(self.clock.alert("mail", keep=True, text="X" * 130, color="Blue", sound="NoneSound"))
        self.assertEqual(self.texts(), ["\x03 " + "X" * 118])
        self.assertEqual(zclock.message_bytes(1, (0, 0, 0), 0, "A" * 117 + " B", zrings.CAR)[6:], b"\x01 " + b"A" * 117)
        self.assertEqual(zclock.icon_of({"source": "calendar"}), zrings.CALENDAR)
        self.assertEqual(zclock.icon_of({"kind": "claude", "source": "claude"}), zrings.SPARK)
        self.assertIsNone(zclock.icon_of({"kind": "timer", "source": "timer"}))


class Agenda(unittest.TestCase):
    def test_icons_lead_the_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = make_clock(tmp)
            clock.unread.items = [{"id": "p1", "kind": "pickup", "due": NOW + 1800},
                                  {"id": "d1", "kind": "dropoff", "due": NOW + 2400},
                                  {"id": "s1", "kind": "stop", "due": NOW + 3000}]
            clock.events = [("u1", NOW + 3600, "Jones - upright", NOW + 5400)]
            clock.checkins = FakeCheckins([{"name": "MEDS", "times": [(13, 0)], "clocks": ["ztest"]}])
            plain = [e[4] for e in zrings.agenda_entries(clock, NOW)]
            clock.icons = True
            got = [e[4] for e in zrings.agenda_entries(clock, NOW)]
        self.assertEqual(plain, ["PICKUP", "DROP", "STOP", "JONES", "MEDS"])
        self.assertEqual(got, ["\x01 PICKUP", "\x07 DROP", "STOP", "\x08 JONES", "\x02 MEDS"])
        self.assertEqual(zrings.agenda_bytes(1, NOW, 0, "pickup", got[0])[14:], b"\x01 PICKUP")


if __name__ == "__main__":
    unittest.main()
