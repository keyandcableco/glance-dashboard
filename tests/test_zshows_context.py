"""zshows.py's ring words that fit the moment (Greg, 2026-12-17: "more often", and "context dependent"): the next
timed thing, time on the job, rain or snow, orders to ship, the next repair on the bench; typed words first.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import contextlib
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ringwords  # noqa: E402
import zclock  # noqa: E402
import zrings  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402


def at(h, mi=0, s=0):
    return time.mktime((2026, 12, 17, h, mi, s, 0, 0, -1))


NOW = at(14, 10)
GOLD, LIME, TURQ, BLUE = zrings.KINDS["pickup"][0], zclock.rgb("Lime"), zclock.rgb("Turquoise"), zclock.rgb("CornflowerBlue")
SCHEDULE = {"today": "2026-12-17", "days": [
    {"day": "2026-12-17", "repairs": [{"customer": "Pat Dunmore", "status": "Waiting on parts"},
                                      {"customer": "Dana A Hartley", "instrument": "Rhodes Mark I",
                                       "status": "Preliminary  check"},
                                      {"customer": "Dee Ostrander", "status": "in progress"}]},
    {"day": "2026-12-18", "repairs": [{"customer": "Sid Quill", "status": "in progress"}]}]}


class Switches:
    def __init__(self, **state):
        self.state = {"screensaver": True, "words": True, **state}

    def on(self, screen):
        return self.state.get(screen, False)


def pickup(name, due, kind="pickup", **more):
    return {"id": f"p-{name}-{due}", "kind": kind, "name": name, "due": due, "text": name, "time": NOW - 999, **more}


def running(name, start):
    return {"id": f"m-{name}", "kind": "marker", "name": name, "start": start, "text": name, "time": start}


class Lines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)

    def test_at_time(self):
        self.assertEqual(zshows.at_time(at(18)), "6PM")
        self.assertEqual(zshows.at_time(at(12)), "NOON")
        self.assertEqual(zshows.at_time(at(15, 30)), "3:30")
        self.assertEqual(zshows.at_time(at(0, 5)), "12:05")

    def test_due_line(self):
        self.assertIsNone(zshows.due_line(self.clock, NOW))
        self.clock.unread.items = [pickup("Bob - Juno 106", at(16)), pickup("Sam", at(16, 30))]
        self.assertEqual(zshows.due_line(self.clock, NOW), ("BOB 4PM", GOLD))
        self.clock.unread.items = [pickup("Bob", at(16, 11))]                    # past 2 hours: not yet
        self.assertIsNone(zshows.due_line(self.clock, NOW))
        self.clock.unread.items = [pickup("Bob", at(14, 0)), pickup("Sam", at(15, 45), kind="dropoff")]
        self.assertEqual(zshows.due_line(self.clock, NOW), ("SAM 3:45", zrings.KINDS["dropoff"][0]))  # one to come first
        self.clock.unread.items = [pickup("Bob", at(14, 0))]                     # 10 minutes late: still up
        self.assertEqual(zshows.due_line(self.clock, NOW)[0], "BOB 2PM")
        self.clock.unread.items = [pickup("Bob", at(13, 50))]                    # 20 minutes late: gone
        self.assertIsNone(zshows.due_line(self.clock, NOW))
        self.clock.unread.items = [pickup("", at(15), kind="stop"), pickup("Al", at(15, 5), done=True)]
        self.assertEqual(zshows.due_line(self.clock, NOW), ("STOP 3PM", zrings.KINDS["stop"][0]))
        self.clock.unread.items = [pickup("Al", at(15), kind="timer"), pickup("Al", "soon")]
        self.assertIsNone(zshows.due_line(self.clock, NOW))                        # timers have their own arc

    def test_due_line_calendar(self):
        self.clock.events = [("u1", at(15, 30), "Okafor call", at(16)), ("u2", at(14), "Already on", at(15))]
        self.assertEqual(zshows.due_line(self.clock, NOW), ("OKAFOR 3:30", zrings.KINDS["calendar"][0]))
        self.clock.unread.items = [pickup("Bob", at(15))]
        self.assertEqual(zshows.due_line(self.clock, NOW)[0], "BOB 3PM")       # the soonest
        self.clock.unread.items, self.clock.events = [], [("u3", at(15), "", at(16)), "bad"]
        self.assertEqual(zshows.due_line(self.clock, NOW)[0], "EVENT 3PM")

    def test_job_name(self):
        self.assertEqual(zshows.job_name("Dana A Hartley's Rhodes Mark I"), "HARTLEY")
        self.assertEqual(zshows.job_name("Chris Jones' Fender Twin"), "JONES")
        self.assertEqual(zshows.job_name("Shop time"), "SHOP")
        self.assertEqual(zshows.job_name("an instrument since deleted"), "JOB")
        self.assertEqual(zshows.job_name(None), "JOB")

    def test_job_line(self):
        job = {"label": "Ron Pruitt's Juno-106", "minutes": 50, "at": NOW - 300}
        self.assertIsNone(zshows.job_line(self.clock, None, NOW))
        self.assertIsNone(zshows.job_line(self.clock, job, NOW))                   # 55 minutes in
        self.assertEqual(zshows.job_line(self.clock, job, NOW + 600), ("1H PRUITT", zshows.JOB_RGB))
        job["minutes"] = 150
        self.assertEqual(zshows.job_line(self.clock, job, NOW)[0], "2H PRUITT")
        self.clock.unread.items = [running("Juno burn-in", NOW - 30 * 60)]       # the newest marker wins, as ring 1
        self.assertIsNone(zshows.job_line(self.clock, job, NOW))
        self.clock.unread.items = [running("Juno burn-in", NOW - 3.2 * 3600), running("", NOW - 7200)]
        self.assertEqual(zshows.job_line(self.clock, None, NOW)[0], "2H MARKER")
        self.clock.unread.items = [running("Juno burn-in", NOW - 3.2 * 3600)]
        self.assertEqual(zshows.job_line(self.clock, None, NOW)[0], "3H JUNO")

    def test_wet_line(self):
        hour = (NOW // 3600) * 3600
        self.assertIsNone(zshows.wet_line([], 0, NOW))
        self.assertEqual(zshows.wet_line(["Cloudy", "Cloudy", "Light Rain"], hour, NOW), ("RAIN AT 4PM", BLUE))
        self.assertEqual(zshows.wet_line(["Light Snow"], hour, NOW)[0], "SNOW NOW")
        self.assertIsNone(zshows.wet_line(["Cloudy", "Chance Rain Showers"], hour, NOW))
        late = ["Cloudy"] * 10 + ["Rain"]                                           # midnight on: tomorrow's
        self.assertIsNone(zshows.wet_line(late, hour, NOW))
        self.assertEqual(zshows.wet_line(["Cloudy"] * 9 + ["Rain"], hour, NOW)[0], "RAIN AT 11PM")
        self.assertEqual(zshows.wet_line([3, 3, 61], hour, NOW, nws=False)[0], "RAIN AT 4PM")  # Open-Meteo's codes

    def test_ship_and_bench(self):
        self.assertEqual(zshows.ship_line({"counts": {"to_ship": 2}}), ("2 TO SHIP", LIME))
        for odd in ({"counts": {"to_ship": 0}}, {"counts": {"to_ship": True}}, {"counts": None}, {}, None, []):
            self.assertIsNone(zshows.ship_line(odd), odd)
        self.assertEqual(zshows.bench_line(SCHEDULE), ("NEXT HARTLEY", TURQ))
        self.assertIsNone(zshows.bench_line({"today": "2026-12-19", "days": SCHEDULE["days"]}))
        self.assertIsNone(zshows.bench_line({"today": "2026-12-17", "days": [{"day": "2026-12-17", "repairs": []}]}))
        self.assertIsNone(zshows.bench_line({"today": "2026-12-17", "days": [{"day": "2026-12-17", "repairs": ["x"]}]}))
        waiting = {"today": "2026-12-17", "days": [{"day": "2026-12-17", "repairs": SCHEDULE["days"][0]["repairs"][:1]}]}
        self.assertIsNone(zshows.bench_line(waiting))                               # waiting on parts: not next
        self.assertIsNone(zshows.bench_line(None))

    def test_each_line_reads_in_a_second_or_two(self):
        """Greg's 2026-12-16 rule: a name and a time or a count, no more than about a dozen characters."""
        self.clock.unread.items = [pickup("Bartholomew Featherstonehaugh - Juno 106", at(15, 45))]
        lines = [zshows.due_line(self.clock, NOW)[0], zshows.job_name("Featherstonehaugh's Juno"),
                 zshows.bench_line({"today": "d", "days": [{"day": "d", "repairs": [
                     {"customer": "Al Featherstonehaugh", "status": "in progress"}]}]})[0],
                 zshows.wet_line(["Cloudy", "Thunderstorms"], (NOW // 3600) * 3600, NOW)[0]]
        for line in lines:
            self.assertLessEqual(len(line), 15, line)
            self.assertLess(zshows.text_seconds(line), 20, line)                   # both passes, start to end
            self.assertTrue(set(line) <= set(ringwords.FONT), line)


class InTurn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready, self.clock.ring_unknown = True, False
        self.clock.screens = Switches()
        self.clock.message = ringwords.Message("ztest-none")
        self.clock.message.said = {"top": "SALES", "bottom": "TAX", "at": NOW}  # the to-do item: the matrix's only
        self.rings = zshows.Rings(self.clock)

    def texts(self, now=NOW):
        return [t for t, _ in self.rings.words_in_turn(now, True)]

    def test_all_the_lines(self):
        self.assertEqual(self.texts(), [])                                          # nothing fits: shows only
        self.clock.unread.items = [pickup("Bob", at(16))]
        self.rings.shop = {"clock": ({"clocked_in": True, "job": {"label": "Dana A Hartley's Rhodes", "minutes": 75}},
                                     NOW - 60),
                           "orders": ({"counts": {"to_ship": 3}}, NOW), "schedule": (SCHEDULE, NOW)}
        self.rings.values, self.rings.fetched = ["Cloudy", "Rain"], NOW
        self.assertEqual(self.texts(), ["BOB 4PM", "1H HARTLEY", "RAIN AT 3PM", "3 TO SHIP"])  # a job: no bench line
        self.rings.shop["clock"] = ({"clocked_in": True, "job": None}, NOW)
        self.assertEqual(self.texts(), ["BOB 4PM", "RAIN AT 3PM", "3 TO SHIP", "NEXT HARTLEY"])
        self.clock.unread.items.append(running("Juno", NOW - 600))                # a marker runs: no bench line
        self.assertEqual(self.texts(), ["BOB 4PM", "RAIN AT 3PM", "3 TO SHIP"])
        self.assertNotIn("SALES TAX", self.texts())

    def test_typed_words_alone(self):
        self.rings.shop = {"orders": ({"counts": {"to_ship": 3}}, NOW)}
        self.clock.message.typed = {"top": "BACK", "bottom": "AT 3", "top_color": "Red", "bottom_color": "Aqua",
                                    "until": NOW + 300}
        self.assertEqual(self.rings.words_in_turn(NOW, True), [("BACK AT 3", zclock.rgb("Red"))])
        with mock.patch.object(self.clock.message, "_save", lambda typed: setattr(self.clock.message, "typed", typed)):
            self.assertEqual(self.texts(NOW + 301), ["3 TO SHIP"])               # their minutes are up
        self.assertEqual(self.rings.words_in_turn(NOW, False), [])                 # the Words switch off: nothing

    def test_stale_shop_app(self):
        self.rings.shop = {"orders": ({"counts": {"to_ship": 3}}, NOW - zshows.SHOP_STALE_S - 1),
                           "clock": ({"clocked_in": False, "job": None}, NOW - zshows.SHOP_STALE_S - 1)}
        self.assertEqual(self.texts(), [])

    def test_forecast_switch_keeps_one_weather_line(self):
        self.clock.screens = Switches(forecast=True)
        self.rings.values, self.rings.temps, self.rings.fetched = ["Cloudy", "Rain"], [50, 49], NOW
        self.assertEqual(self.texts(), ["50F CLOUDY - RAIN AT 3PM"])

    def test_a_mirror_uses_its_owners_events(self):
        owner = make_clock(self.tmp.name)
        owner.screens, owner.message = Switches(), self.clock.message
        owner.events = [("u1", at(15), "Okafor call", at(16))]
        self.clock.owner, self.clock.events = owner, []
        rings = zshows.Rings(self.clock)
        self.assertEqual([t for t, _ in rings.words_in_turn(NOW, True)], ["OKAFOR 3PM"])

    def test_weather_read_with_words_alone(self):
        self.clock.screens = Switches(screensaver=False)
        self.assertTrue(self.rings.wanted_weather())


class FakeResponse:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class FakeHttp:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def get(self, url, timeout=None):
        self.asked.append(url)
        answer = self.answers.get(url.rsplit(":8001", 1)[1])
        if isinstance(answer, BaseException):
            raise answer
        return FakeResponse(*answer) if answer else FakeResponse(404, {})


class FetchShop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.shop_url = "http://pi:8001/"
        self.rings = zshows.Rings(self.clock)

    def fetch(self, http, now=NOW):
        asyncio.run(self.rings.fetch_shop(http, now))

    def test_reads_all_three_every_two_minutes(self):
        http = FakeHttp({"/api/clock": (200, {"clocked_in": False}), "/api/orders": (200, {"counts": {"to_ship": 1}}),
                         "/api/schedule": (200, SCHEDULE)})
        self.fetch(http)
        self.assertEqual(http.asked, ["http://pi:8001/api/clock", "http://pi:8001/api/orders", "http://pi:8001/api/schedule"])
        self.assertEqual(self.rings.shop["orders"], ({"counts": {"to_ship": 1}}, NOW))
        self.fetch(http, NOW + 60)
        self.assertEqual(len(http.asked), 3)                                        # not again so soon
        self.fetch(http, NOW + zshows.SHOP_EVERY_S)
        self.assertEqual(len(http.asked), 6)

    def test_unreachable_stops_the_round_and_keeps_the_last(self):
        self.rings.shop["orders"] = ({"counts": {"to_ship": 1}}, NOW - 60)
        http = FakeHttp({"/api/clock": aiohttp.ClientConnectionError("refused")})
        with self.assertLogs("glanced.zshows", "WARNING"):
            self.fetch(http)
        self.assertEqual(len(http.asked), 1)
        self.assertEqual(self.rings.shop["orders"][1], NOW - 60)

    def test_bad_replies_are_skipped(self):
        http = FakeHttp({"/api/clock": (500, {}), "/api/orders": (200, ValueError("not json")),
                         "/api/schedule": (200, ["a list"])})
        with self.assertLogs("glanced.zshows", "WARNING"):
            self.fetch(http)
        self.assertEqual(self.rings.shop, {})

    def test_anything_odd_is_logged_not_raised(self):
        self.clock.shop_url = 8001                                                  # not a url: .rstrip fails
        with self.assertLogs("glanced.zshows", "WARNING"):
            self.fetch(FakeHttp({}))
        self.assertEqual(self.rings.shop, {})

    def test_watch_reads_the_shop_app_beside_the_steps(self):
        """A slow shop app doesn't hold up the steps (cues, nudges): watch runs the read as a task of its own."""
        steps, started = [], asyncio.Event()

        async def slow(http, now):
            started.set()
            await asyncio.sleep(3600)

        async def run():
            with mock.patch.object(zshows, "LOOK_S", 0), \
                    mock.patch.object(zshows.Rings, "fetch_shop", lambda self, http, now: slow(http, now)), \
                    mock.patch.object(zshows.Rings, "step", lambda self, now: steps.append(now) or asyncio.sleep(0)), \
                    mock.patch.object(zshows.Rings, "switches", lambda self: (False, True)):
                task = asyncio.create_task(zshows.watch(self.clock))
                await started.wait()
                for _ in range(20):
                    await asyncio.sleep(0)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        asyncio.run(run())
        self.assertGreater(len(steps), 3)

    def test_no_shop_app(self):
        self.clock.shop_url = None
        http = FakeHttp({})
        self.fetch(http)
        self.assertEqual(http.asked, [])


if __name__ == "__main__":
    unittest.main()
