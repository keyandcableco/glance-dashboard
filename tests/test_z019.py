"""Firmware 0.19's pieces from glanced: the night flag (the moon in quiet hours), the truck on a package, and a sale's
own sound; each only once the clock's version says 0.19, none on 0.18.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import deliveries  # noqa: E402
import zclock  # noqa: E402
import zrings  # noqa: E402
from test_deliveries import TODAY  # noqa: E402
from test_zclock import make_clock  # noqa: E402


def on(clock, version):
    clock.firmware = ".".join(map(str, version))
    clock.version, clock.icons = version, version >= zrings.ICONS_FROM


class Version19(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready = True
        self.fw = self.clock.client

    def night_writes(self):
        return [d for c, d in self.fw.writes if c == zclock.MSG_CHR and d[0] == 9]

    def test_drawn(self):
        on(self.clock, (0, 18, 0))
        self.assertEqual([zrings.drawn(self.clock, i) for i in (zrings.CAR, zrings.TRUCK, None)], [zrings.CAR, None, None])
        on(self.clock, (0, 19, 0))
        self.assertEqual(zrings.drawn(self.clock, zrings.TRUCK), zrings.TRUCK)
        on(self.clock, (0, 17, 0))
        self.assertIsNone(zrings.drawn(self.clock, zrings.CAR))

    def test_night_flag(self):
        night = datetime.datetime(2026, 12, 16, 23, 30).timestamp()
        day = datetime.datetime(2026, 12, 17, 9, 0).timestamp()
        on(self.clock, (0, 18, 0))
        asyncio.run(self.clock.send_night(night))
        self.assertEqual(self.night_writes(), [])
        on(self.clock, (0, 19, 0))
        for t in (night, night + 60, day, day + 60):
            asyncio.run(self.clock.send_night(t))
        self.assertEqual(self.night_writes(), [bytes([9, 1]), bytes([9, 0])])
        self.clock.night_sent = None                       # a new link (learn_firmware): the flag again
        asyncio.run(self.clock.send_night(day))
        self.assertEqual(self.night_writes()[-1], bytes([9, 0]))
        with unittest.mock.patch.object(self.clock, "_write", unittest.mock.AsyncMock(side_effect=OSError("refused"))):
            with self.assertRaises(OSError):
                asyncio.run(self.clock.send_night(night))
        self.assertFalse(self.clock.night_sent)             # not taken as sent: tried again next look
        asyncio.run(self.clock.send_night(night))
        self.assertEqual(self.night_writes()[-1], bytes([9, 1]))

    def test_truck(self):
        deliveries.note(self.clock, deliveries.read(TODAY))
        item = self.clock.unread.items[0]
        now = datetime.datetime(2026, 12, 16, 9, 20).timestamp()
        on(self.clock, (0, 18, 0))
        self.assertIsNone(self.clock.icon(item))
        self.assertEqual([e[4] for e in zrings.agenda_entries(self.clock, now)], ["UPS"])
        on(self.clock, (0, 19, 0))
        self.assertEqual(self.clock.icon(item), zrings.TRUCK)
        self.assertEqual([e[4] for e in zrings.agenda_entries(self.clock, now)], ["\x09 UPS"])
        self.assertEqual(zclock.message_bytes(1, (0, 0, 0), 0, item["text"], zrings.TRUCK)[6:], b"\x09 UPS 11:45-2:45")
        self.assertEqual("\x09 X".translate(zclock.PANEL_ICONS), "🚚 X")

    def test_sale_sound(self):
        sounds = lambda: [m[2] for m in self.fw.msgs]  # noqa: E731
        bells = zclock.sound_number("Bells")
        with unittest.mock.patch.object(self.clock, "in_quiet_hours", return_value=False):
            on(self.clock, (0, 18, 0))
            asyncio.run(self.clock.alert("mail", keep=True, text="ORDER SAM", color="Lime", sound="Bells", bell=True))
            on(self.clock, (0, 19, 0))
            self.clock.cues.clear()
            asyncio.run(self.clock.alert("mail", keep=True, text="ORDER JO", color="Lime", sound="Bells", bell=True))
            asyncio.run(self.clock.alert("mail", keep=True, text="REPAIR JO", color="Blue", sound="Bells"))
            self.clock.muted = True
            asyncio.run(self.clock.alert("mail", keep=True, text="ORDER AL", color="Lime", sound="Bells", bell=True))
        self.assertEqual(sounds(), [bells, zclock.SALE_SOUND, bells, zclock.NO_SOUND])


if __name__ == "__main__":
    unittest.main()
