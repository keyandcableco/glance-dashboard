"""zshows.py: what a clock on our own firmware plays on its rings, and when it leaves them alone.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ringwords  # noqa: E402
import zclock  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402

NOON = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1)) + 30   # half a minute past noon
TURN0 = int(NOON // zshows.TURN_S)


class Switches:
    def __init__(self, screensaver=True, words=True, **others):
        self.state = {"screensaver": screensaver, "words": words, **others}

    def on(self, screen):
        return self.state.get(screen, False)


class Helpers(unittest.TestCase):
    def test_pick(self):
        self.assertEqual(zshows.pick(0, True, None), ("show", "rainbow"))
        self.assertIsNone(zshows.pick(1, True, None))                   # a show every 2 minutes, words or not
        self.assertEqual(zshows.pick(2, True, None), ("show", "fire"))
        self.assertEqual(zshows.pick(12, True, None), ("show", "rainbow"))
        both = [zshows.pick(t, True, ("PAY", (0, 255, 255))) for t in range(4)]
        self.assertEqual(both, [("show", "rainbow"), ("words",), ("show", "fire"), ("words",)])
        self.assertEqual(zshows.pick(5, False, ("PAY", (0, 255, 255))), ("words",))
        self.assertIsNone(zshows.pick(4, False, ("PAY", (0, 255, 255))))  # words every 2 minutes, shows or not
        self.assertIsNone(zshows.pick(5, False, None))
        wet = [zshows.pick(t, True, None, "snow") for t in range(0, 10, 2)]
        self.assertEqual(wet, [("show", "snow"), ("show", "rainbow"), ("show", "snow"), ("show", "fire"), ("show", "snow")])
        self.assertNotIn("rain", zshows.ROUND)

    def test_weather(self):
        for short, want in [("Light Snow", "snow"), ("Rain Showers Likely", "rain"), ("Rain And Snow", "snow"),
                            ("Thunderstorms", "rain"), ("Chance Rain Showers", None), ("Slight Chance Light Snow", None),
                            ("Mostly Cloudy", None), ("Patchy Fog", None), (0, None), (None, None),
                            ("Mostly Cloudy then Chance Showers", None), ("Light Rain then Chance Snow", "rain")]:
            self.assertEqual(zshows.wet_nws(short), want, short)
        for code, want in [(61, "rain"), (51, "rain"), (81, "rain"), (95, "rain"), (73, "snow"), (86, "snow"),
                           (3, None), (45, None), ("x", None)]:
            self.assertEqual(zshows.wet_wmo(code), want, code)

    def test_words(self):
        self.assertEqual(zshows.ring_text("I <3", "MOM"), "I ~ MOM")
        self.assertEqual(zshows.ring_text("JUNO", ""), "JUNO")
        self.assertEqual(len(zshows.ring_text("A" * 40, "B" * 40)), zshows.TEXT_LEN)
        # A is 3 wide, M 5, the heart 5, a space 2: each with a dark column after it
        self.assertAlmostEqual(zshows.text_seconds("AM ~", 1), (4 + 6 + 3 + 6 + zshows.WINDOW) * 0.11 + 1)
        self.assertEqual(zshows.text_seconds("am ~"), zshows.text_seconds("AM ~"))
        self.assertEqual(zshows.show_bytes("fire"), bytes([6, 2, zshows.SHOW_S]))
        self.assertEqual(zshows.words_bytes("PAY", (1, 2, 3)), bytes([7, 2, 1, 2, 3]) + b"PAY")


class RingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = make_clock(self.tmp.name)
        self.clock.ready = True
        self.clock.ring_unknown = False
        self.clock.quiet_hours = (23, 4)
        self.fw = self.clock.client
        self.clock.screens = Switches()
        self.clock.message = ringwords.Message("ztest-none")
        self.clock.message.said = {"top": "PAY", "bottom": "DUES", "at": NOON}  # the words source: not on the rings
        self.rings = zshows.Rings(self.clock)
        self.rings.shop["orders"] = ({"counts": {"to_ship": 2}}, NOON)

    def tearDown(self):
        self.tmp.cleanup()

    def step(self, now, mono=None):
        with mock.patch("time.monotonic", return_value=mono if mono is not None else now):
            return asyncio.run(self.rings.step(now))

    def ring_writes(self):
        return [d for c, d in self.fw.writes if c == zclock.MSG_CHR and d[0] in (6, 7)]

    def test_why_not(self):
        self.assertIsNone(zshows.why_not(self.clock, NOON))
        self.assertEqual(zshows.why_not(self.clock, NOON - 25), "the top of the hour")
        self.assertEqual(zshows.why_not(self.clock, NOON - 60), "the top of the hour")         # 11:59:30
        self.assertIsNone(zshows.why_not(self.clock, NOON - 120))
        self.assertEqual(zshows.why_not(self.clock, NOON + 11.5 * 3600), "quiet hours")      # 23:30
        self.clock.shown[5] = ("gtd", b"")
        self.assertIsNone(zshows.why_not(self.clock, NOON))
        self.clock.shown[6] = (None, b"")                                                    # a passing alert
        self.assertEqual(zshows.why_not(self.clock, NOON), "a message")
        self.clock.shown.pop(6)
        self.clock.ring = (NOON + 300, "t1")
        self.assertEqual(zshows.why_not(self.clock, NOON), "a countdown")
        self.clock.ring = (NOON - zshows.RANG_S - 1, "t1")                                  # rang long ago
        self.assertIsNone(zshows.why_not(self.clock, NOON))
        self.clock.ring_unknown = True                                                       # not yet put right after a link
        self.assertEqual(zshows.why_not(self.clock, NOON), "a countdown")
        self.clock.ring_unknown = False
        self.clock.ready = False
        self.assertEqual(zshows.why_not(self.clock, NOON), "not linked")

    def test_turns(self):
        t = TURN0 * zshows.TURN_S + 30
        first = self.step(t)
        self.assertEqual(first, zshows.pick(TURN0, True, ("2 TO SHIP", (0, 255, 0))))
        self.assertIsNone(self.step(t + 25))                       # once a turn
        second = self.step(t + zshows.TURN_S)
        self.assertNotEqual(first, second)
        sent = self.ring_writes()
        self.assertEqual(len(sent), 2)
        words = next(d for d in sent if d[0] == 7)
        self.assertEqual(words, bytes([7, zshows.PASSES, *zclock.rgb("Lime")]) + b"2 TO SHIP")

    def test_words_every_two_minutes(self):
        start = TURN0 * zshows.TURN_S + 30
        got = [self.step(start + k * zshows.TURN_S, mono=start + k * 999) for k in range(6)]
        self.assertEqual(sum(g == ("words",) for g in got), 3)     # every other minute
        self.assertEqual(zshows.TURN_S * 2, 120)

    def test_waits_for_the_last_to_end(self):
        t = TURN0 * zshows.TURN_S + zshows.TURN_S - 5               # late in a turn: the next turn waits
        self.step(t)
        self.assertIsNone(self.step(t + 10))
        self.assertIsNotNone(self.step(t + zshows.SHOW_S + zshows.GAP_S + 1))

    def test_waits_after_a_busy_clock(self):
        self.clock.shown[3] = ("c1", b"")                          # meds on the clock
        self.assertIsNone(self.step(NOON))
        self.clock.shown.clear()                                   # answered
        self.assertIsNone(self.step(NOON + 5))
        self.assertIsNotNone(self.step(NOON + zshows.GAP_S + 1))

    def test_new_item_or_countdown_stops_the_rings(self):
        now = time.time()
        self.clock.rings_until = time.monotonic() + 30
        self.clock.unread.items = [{"id": "m1", "text": "ORDER SAM", "kind": "mail", "time": now}]
        asyncio.run(self.clock.sync())
        sent = [d for c, d in self.fw.writes if c == zclock.MSG_CHR and d[0] != 2]
        self.assertEqual(sent[:2], [bytes([6, 0xFF]), bytes([7, 0, 0, 0, 0])])
        self.clock.rings_until = time.monotonic() + 30
        self.clock.unread.items = [{"id": "t1", "text": "TEA", "kind": "timer", "due": now + 300, "ring_due": now + 300,
                                    "time": now}]
        asyncio.run(self.clock._ring())
        self.assertEqual(self.fw.writes[-3:], [(zclock.MSG_CHR, bytes([6, 0xFF])), (zclock.MSG_CHR, bytes([7, 0, 0, 0, 0])),
                                               (zclock.TIMERS_CHR, bytes([1]) + (300).to_bytes(4, "little"))])
        self.assertEqual(self.clock.rings_until, 0)

    def test_switches(self):
        self.clock.screens = Switches(screensaver=False, words=False)
        self.assertIsNone(self.step(NOON))
        self.assertEqual(self.ring_writes(), [])
        self.clock.screens = Switches(screensaver=False, words=True)
        self.rings.last_turn = None
        odd = (TURN0 | 1) * zshows.TURN_S + 30                      # the words' turn
        self.assertEqual(self.step(odd), ("words",))
        self.rings.shop.clear()                                     # nothing to say: nothing played
        self.assertIsNone(self.step(odd + 2 * zshows.TURN_S, mono=odd + 999))

    def test_mirror_follows_its_owner(self):
        owner = types.SimpleNamespace(screens=Switches(words=False), message=self.clock.message,
                                      unread=types.SimpleNamespace(items=[]), muted=False)
        self.clock.owner = owner
        rings = zshows.Rings(self.clock)
        with mock.patch("time.monotonic", return_value=NOON):
            got = asyncio.run(rings.step(TURN0 * zshows.TURN_S + 30))
        self.assertEqual(got[0], "show")

    def test_weather_comes_in(self):
        self.clock.screens = Switches(words=False)
        self.rings.values, self.rings.fetched = ["Light Snow"] * 24, NOON
        shows = [self.step(NOON + k * zshows.TURN_S, mono=NOON + k * 999) for k in range(8)]
        self.assertEqual(sum(s is not None for s in shows), 4)       # a show every 2 minutes
        self.assertEqual(sum(s == ("show", "snow") for s in shows), 2)

    def test_a_message_stops_the_rings(self):
        self.step(NOON)
        self.assertGreater(self.clock.rings_until, 0)
        asyncio.run(self.clock.notify(text="MEDS DONE", sound="Radar"))
        sent = [d for c, d in self.fw.writes if c == zclock.MSG_CHR]
        self.assertEqual(sent[-3:-1], [bytes([6, 0xFF]), bytes([7, 0, 0, 0, 0])])
        self.assertEqual(self.fw.texts(), ["MEDS DONE"])
        before = len(self.fw.writes)
        asyncio.run(self.clock.notify(text="AGAIN", sound="Radar"))  # nothing playing: no stop written
        self.assertEqual(len(self.fw.writes), before + 1)


if __name__ == "__main__":
    unittest.main()
