"""Cues on the rings of a clock on our firmware (zshows.Rings.play_cue): the sale bell (an email rule with bell = true:
the party show, the box on its message) and the hyperfocus nudge (the aurora then STRETCH at 1 hour, WATER at 2, on
the newest running started marker).

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mailwatch  # noqa: E402
import zclock  # noqa: E402
import zrings  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402
from test_zshows import NOON, Switches  # noqa: E402

AURORA = bytes([6, zshows.SHOWS.index("aurora") + 1, zshows.SHOW_S])
PARTY = bytes([6, zshows.SHOWS.index("party") + 1, zshows.SHOW_S])


class Cues(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready, self.clock.ring_unknown = True, False
        self.clock.screens = Switches(screensaver=False, words=False)  # cues play whatever the switches say
        self.fw = self.clock.client
        self.rings = zshows.Rings(self.clock)

    def step(self, now, mono=None):
        with mock.patch("time.monotonic", return_value=mono if mono is not None else now):
            return asyncio.run(self.rings.step(now))

    def ring_writes(self):
        return [d for c, d in self.fw.writes if c == zclock.MSG_CHR and d[0] in (6, 7)]

    def marker(self, started, mid="m1"):
        self.clock.unread.items.append({"id": mid, "kind": "marker", "source": "marker", "text": "", "start": started,
                                        "time": started})

    def test_why_not_for_a_cue(self):
        self.clock.shown[6] = ("mail1", b"")
        self.assertEqual(zshows.why_not(self.clock, NOON), "a message")
        self.assertIsNone(zshows.why_not(self.clock, NOON, cue=True))
        self.clock.ring = (NOON + 300, "t1")                       # a countdown running
        self.assertEqual(zshows.why_not(self.clock, NOON), "a countdown")
        self.assertIsNone(zshows.why_not(self.clock, NOON, cue=True))
        self.clock.ring = (NOON - 60, "t1")                        # ringing
        self.assertEqual(zshows.why_not(self.clock, NOON, cue=True), "a countdown")
        self.clock.ring = None
        self.assertEqual(zshows.why_not(self.clock, NOON + 11.5 * 3600, cue=True), "quiet hours")

    def test_a_failed_write_is_tried_again(self):
        self.marker(NOON - 3600 - 10)
        self.step(NOON - 15)                                       # seen before it's due
        with mock.patch.object(self.clock, "_write", mock.AsyncMock(side_effect=OSError("refused"))), \
                self.assertRaises(OSError):
            self.step(NOON)
        self.assertEqual(self.step(NOON + 5), ("cue", "aurora"))
        self.assertEqual(self.step(NOON + zshows.SHOW_S + 6), ("cue", "STRETCH"))

    def test_nudge_at_one_hour_then_two(self):
        self.marker(NOON - 3600 - 10)
        self.assertIsNone(self.step(NOON - 15))                    # seen running before it's due
        self.clock.shown[6] = ("mail1", b"")                       # an email left unread doesn't hold it back
        self.assertEqual(self.step(NOON), ("cue", "aurora"))
        self.assertIsNone(self.step(NOON + 5))                    # the show still plays
        self.assertEqual(self.step(NOON + zshows.SHOW_S + 1), ("cue", "STRETCH"))
        words = zshows.words_bytes("STRETCH", (255, 130, 0))
        self.assertEqual(self.ring_writes(), [AURORA, words])
        later = NOON + 3600 + 20                                   # two hours in, past the top of the hour
        self.assertEqual(self.step(later), ("cue", "aurora"))
        self.assertEqual(self.step(later + zshows.SHOW_S + 1), ("cue", "WATER"))
        self.assertEqual(self.ring_writes()[-1], zshows.words_bytes("WATER", (255, 30, 0)))
        self.assertIsNone(self.step(later + 200))                  # each once
        self.assertEqual(self.clock.cues, [])

    def test_late_or_quiet_nudges_go(self):
        self.marker(NOON - 3600 - 300)                             # glanced (re)started after it came due, or
        self.assertIsNone(self.step(NOON))                         # a marker started "65 minutes ago"
        self.assertEqual((self.ring_writes(), self.clock.cues), ([], []))
        self.assertEqual(self.step(NOON + 3600 - 300 + 1), ("cue", "aurora"))  # its 2 h nudge, seen coming, plays
        self.assertEqual(self.clock.cues[0]["why"], "water at 2 h")
        self.clock.cues.clear()
        quiet = NOON + 11.5 * 3600                                  # 23:30
        self.clock.unread.items = []
        self.marker(quiet - 3600, "m2")
        self.assertIsNone(self.step(quiet - 10))
        self.assertIsNone(self.step(quiet))
        self.assertEqual(len(self.clock.cues), 1)                  # waits...
        self.assertIsNone(self.step(quiet + zclock.CUE_KEEP_S + 1))
        self.assertEqual((len(self.ring_writes()), self.clock.cues), (1, []))  # ...then goes (1: the aurora above)

    def test_sale_bell(self):
        self.clock.icons = True
        with mock.patch("time.time", return_value=NOON):
            asyncio.run(self.clock.alert("mail", keep=True, text="{bell} ORDER SAM", color="Lime", sound="Bells", bell=True))
        self.assertEqual(self.fw.texts(), ["\x07 ORDER SAM"])
        self.assertEqual(self.step(NOON), ("cue", "party"))        # over the message
        self.assertEqual(self.ring_writes(), [PARTY])
        self.assertIsNone(self.step(NOON + zshows.SHOW_S + 1))    # one show, and the turns wait their gap
        for _ in range(3):                                         # a burst of sales: one party at a time
            asyncio.run(self.clock.alert("mail", keep=True, text="{bell} ORDER JO", color="Lime", bell=True))
        self.assertEqual(len(self.clock.cues), 1)
        self.clock.cues.clear()
        asyncio.run(self.clock.alert("mail", keep=True, text="{bell} REPAIR SAM", color="RoyalBlue"))
        self.assertEqual(self.clock.cues, [])                      # no bell, no show
        self.assertEqual(zclock.icon_of(self.clock.unread.items[-1]), zrings.ENVELOPE)


class MailRules(unittest.TestCase):
    CFG = {"sender": "shop@example.com", "rules": [
        {"match": r"^New order \S+ from (.+)", "label": "ORDER", "color": "Lime", "sound": "Bells", "bell": True},
        {"match": r"^New Service Request from (.+)", "label": "REPAIR", "color": "RoyalBlue"}]}

    def msg(self, subject):
        return {"From": "Shop <shop@example.com>", "Subject": subject}

    def test_bell_rule(self):
        self.assertEqual(mailwatch.alert_for(self.msg("New order R-1 from Sam"), self.CFG),
                         {"text": "{bell} ORDER Sam", "color": "Lime", "sound": "Bells", "bell": True})
        self.assertNotIn("bell", mailwatch.alert_for(self.msg("New Service Request from Sam"), self.CFG))

    def test_stock_clock_gets_no_bell(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "INBOX"
            inbox.write_bytes(b"")
            got = []

            async def alert(source, keep=False, **fields):
                got.append(fields)

            async def go(kind):
                clock = types.SimpleNamespace(name="x", kind=kind, alert=alert)
                task = asyncio.create_task(mailwatch.watch(clock, {**self.CFG, "inbox": str(inbox)}))
                await asyncio.sleep(0.05)
                with open(inbox, "ab") as f:
                    f.write(b"From x Wed Dec 16 12:00:00 2026\nFrom: Shop <shop@example.com>\n"
                            b"Subject: New order R-1 from Sam\n\nhi\n")
                await asyncio.sleep(0.1)
                task.cancel()
            with mock.patch.object(mailwatch, "POLL_SECONDS", 0.01), mock.patch.object(mailwatch.desktop, "show_kept"):
                asyncio.run(go("glance"))
                asyncio.run(go("zephyr"))
        self.assertEqual([("bell" in f) for f in got], [False, True])


if __name__ == "__main__":
    unittest.main()
