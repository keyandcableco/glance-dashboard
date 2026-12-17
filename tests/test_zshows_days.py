"""zshows.py's days and words of their own (slice 1e): holidays (their show and greeting), the shop's open sign,
and the forecast line, all taking turns on the rings of a clock on our firmware.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ringwords  # noqa: E402
import zclock  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402


def at(y, mo, d, h, mi=0, s=30):
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


class Switches:
    def __init__(self, **state):
        self.state = {"screensaver": True, "words": True, **state}

    def on(self, screen):
        return self.state.get(screen, False)


class Helpers(unittest.TestCase):
    def test_holidays(self):
        self.assertEqual(zshows.holiday(datetime.date(2026, 12, 25))[0], "snow")
        self.assertEqual(zshows.holiday(datetime.date(2026, 11, 26)), zshows.THANKSGIVING)  # the fourth Thursday
        self.assertIsNone(zshows.holiday(datetime.date(2026, 11, 19)))
        self.assertIsNone(zshows.holiday(datetime.date(2026, 12, 16)))
        for show, greeting, color in list(zshows.HOLIDAYS.values()) + [zshows.THANKSGIVING]:
            self.assertIn(show, zshows.SHOWS)
            self.assertIn(color.lower(), zclock.COLORS)
            self.assertEqual(zshows.ring_ascii(zshows.ring_text(greeting, "")), greeting.replace("<3", "~"))

    def test_opening_hours(self):
        self.assertEqual(zshows.opening_hours({"hours": "10-6", "days": ["Tue", "saturday"]}),
                         (600, 1080, [1, 5], "OPEN 10-6"))
        self.assertEqual(zshows.opening_hours({"hours": "9:30-17:00"}), (570, 1020, None, "OPEN 9:30-17:00"))
        self.assertEqual(zshows.opening_hours({"hours": "8-12"})[:2], (480, 720))
        self.assertEqual(zshows.opening_hours({"hours": "12-5"})[:2], (720, 1020))
        self.assertIsNone(zshows.opening_hours(None))
        for bad in ({"hours": "ten to six"}, {"hours": "18-10"}, {"hours": "10-6", "days": ["Funday"]},
                    "10-6", {"hours": "10-25"}):
            with self.assertRaises(ValueError, msg=bad):
                zshows.opening_hours(bad)

    def test_is_open(self):
        hours = zshows.opening_hours({"hours": "10-6", "days": ["Wed"]})
        self.assertTrue(zshows.is_open(hours, at(2026, 12, 16, 10, 0)))       # a Wednesday, 10:00
        self.assertFalse(zshows.is_open(hours, at(2026, 12, 16, 9, 59)))
        self.assertFalse(zshows.is_open(hours, at(2026, 12, 16, 18, 0)))
        self.assertFalse(zshows.is_open(hours, at(2026, 12, 17, 12, 0)))      # Thursday
        self.assertFalse(zshows.is_open(None, at(2026, 12, 16, 12, 0)))

    def test_forecast_line(self):
        now = at(2026, 12, 16, 12, 10)
        shorts = ["Mostly Cloudy then Chance Light Snow", "Cloudy", "Light Snow Likely", "Snow"]
        self.assertEqual(zshows.forecast_line(shorts, [34.4, 33, 33, 32], now), "34F MOSTLY CLOUDY - SNOW AT 2PM")
        self.assertEqual(zshows.forecast_line(["Rain Showers", "Rain"], [41, 40], now), "41F RAIN SHOWERS")
        self.assertEqual(zshows.forecast_line(["Sunny"], [], now), "SUNNY")
        self.assertEqual(zshows.forecast_line(["Partly Sunny"] * 14 + ["Snow"], [20] * 15, now), "20F PARTLY SUNNY")
        self.assertIsNone(zshows.forecast_line([0, "Snow"], [20], now))  # NWS gave nothing for this hour
        self.assertIsNone(zshows.forecast_line([], [], now))

    def test_hour_name_and_ascii(self):
        self.assertEqual(zshows.hour_name(at(2026, 12, 16, 0, 0)), "MIDNIGHT")
        self.assertEqual(zshows.hour_name(at(2026, 12, 16, 12, 0)), "NOON")
        self.assertEqual(zshows.hour_name(at(2026, 12, 16, 15, 0)), "3PM")
        self.assertEqual(zshows.hour_name(at(2026, 12, 16, 9, 0)), "9AM")
        self.assertEqual(zshows.ring_ascii("T-STORMS/FOG, 40% ~"), "T-STORMS FOG 40 ~")
        self.assertTrue(set(zshows.ring_ascii("ABC 1:2-3?!&*~")) <= set(ringwords.FONT) | {"~"})


class Days(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready, self.clock.ring_unknown = True, False
        self.clock.screens = Switches(animation=True)
        self.clock.message = ringwords.Message("ztest-none")
        self.clock.message.said = {"top": "PAY", "bottom": "DUES", "at": time.time()}
        self.fw = self.clock.client

    def rings(self, hours=None):
        return zshows.Rings(self.clock, hours=zshows.opening_hours(hours) if hours else None)

    def step(self, rings, now, mono=None):
        rings.shop.setdefault("orders", ({"counts": {"to_ship": 2}}, now))  # a line to say: 2 TO SHIP
        with mock.patch("time.monotonic", return_value=now if mono is None else mono):
            return asyncio.run(rings.step(now))

    def played(self):
        out = []
        for c, d in self.fw.writes:
            if c == zclock.MSG_CHR and d[0] == 6 and d[1] != 0xFF:
                out.append(zshows.SHOWS[d[1] - 1])
            elif c == zclock.MSG_CHR and d[0] == 7 and len(d) > 5:
                out.append(d[5:].decode())
        return out

    def run_turns(self, rings, start, turns):
        for k in range(turns):
            self.step(rings, start + k * zshows.TURN_S)
        return self.played()

    def test_christmas_snow_and_greeting(self):
        rings = self.rings()
        start = (int(at(2026, 12, 25, 12, 5) // zshows.TURN_S)) * zshows.TURN_S + 30
        got = self.run_turns(rings, start, 6)
        shows = [p for p in got if p in zshows.SHOWS]
        words = [p for p in got if p not in zshows.SHOWS]
        self.assertEqual(set(shows), {"snow"})
        self.assertEqual(set(words), {"2 TO SHIP", "MERRY CHRISTMAS"})

    def test_animation_switch_off_no_holiday(self):
        self.clock.screens = Switches(animation=False)
        rings = self.rings()
        start = (int(at(2026, 12, 25, 12, 5) // zshows.TURN_S)) * zshows.TURN_S + 30
        got = self.run_turns(rings, start, 6)
        self.assertNotIn("MERRY CHRISTMAS", got)
        self.assertGreater(len({p for p in got if p in zshows.SHOWS}), 1)  # the round

    def test_open_sign_only_at_opening(self):
        rings = self.rings({"hours": "10-6"})
        before = at(2026, 12, 16, 9, 58, 0)
        self.step(rings, before)
        self.assertNotIn("OPEN 10-6", self.played())
        opening = at(2026, 12, 16, 10, 0, 15)
        self.step(rings, opening, mono=before + 1000)  # the last play long over
        self.assertEqual(self.played()[-1], "OPEN 10-6")
        self.assertFalse(rings.open_pending)
        later = before + 1100                                    # past that play and its gap
        rings.shop["orders"] = ({"counts": {"to_ship": 2}}, later)
        got = self.run_turns(rings, later, 8)
        self.assertEqual(got.count("OPEN 10-6"), 1)              # not in turn all day (Greg, 2026-12-17)
        self.assertIn("2 TO SHIP", got)

    def test_no_sign_when_closed_or_words_off(self):
        rings = self.rings({"hours": "10-6"})
        got = self.run_turns(rings, at(2026, 12, 16, 19, 5), 6)
        self.assertNotIn("OPEN 10-6", got)
        self.clock.screens = Switches(words=False)
        rings = self.rings({"hours": "10-6"})
        self.step(rings, at(2026, 12, 16, 9, 58))
        self.step(rings, at(2026, 12, 16, 10, 0, 15), mono=0)
        self.assertFalse(rings.open_pending)
        self.assertNotIn("OPEN 10-6", self.played())

    def test_forecast_line_in_turn(self):
        self.clock.screens = Switches(forecast=True)
        rings = self.rings()
        now = at(2026, 12, 16, 12, 5)
        rings.values, rings.temps, rings.fetched = ["Cloudy", "Light Snow"], [30, 29], now
        got = self.run_turns(rings, (int(now // zshows.TURN_S)) * zshows.TURN_S + 30, 8)
        self.assertIn("30F CLOUDY - SNOW AT 1PM", got)
        self.assertIn("2 TO SHIP", got)

    def test_words_off_none_of_them(self):
        self.clock.screens = Switches(screensaver=False, words=False, animation=True, forecast=True)
        rings = self.rings({"hours": "10-6"})
        now = at(2026, 12, 25, 12, 5)
        rings.values, rings.temps, rings.fetched = ["Cloudy"], [30], now
        self.assertEqual(self.run_turns(rings, (int(now // zshows.TURN_S)) * zshows.TURN_S + 30, 6), [])
        self.assertFalse(rings.wanted_weather())

    def test_held_up_opening_waits_its_turn(self):
        rings = self.rings({"hours": "10-6"})
        self.step(rings, at(2026, 12, 16, 9, 58))
        self.clock.shown[3] = ("c1", b"")                       # meds on the clock from before ten
        self.step(rings, at(2026, 12, 16, 10, 0, 15))
        self.assertTrue(rings.open_pending)
        self.step(rings, at(2026, 12, 16, 10, 31))
        self.assertFalse(rings.open_pending)                     # over half an hour late: no "just opened"

    def test_forecast_off_by_default(self):
        rings = self.rings()
        now = at(2026, 12, 16, 12, 5)
        rings.values, rings.temps, rings.fetched = ["Cloudy"], [30], now
        got = self.run_turns(rings, (int(now // zshows.TURN_S)) * zshows.TURN_S + 30, 8)
        self.assertNotIn("30F CLOUDY", got)
        self.assertFalse(rings.wanted_weather() and not self.clock.screens.on("screensaver"))


if __name__ == "__main__":
    unittest.main()
