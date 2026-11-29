"""Started markers: the lights and pips, the lanes, the time log, the voice words and the bridge's handlers; and
the clock shared while they run (the stopwatch's hold is gone).

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import time  # noqa: E402

import brain  # noqa: E402
import clockvoice  # noqa: E402
import glanced  # noqa: E402
import marker  # noqa: E402
import statusring  # noqa: E402
import unread  # noqa: E402
from glance import pb  # noqa: E402

T0 = datetime.datetime(2026, 11, 26, 14, 10, 0).timestamp()  # the minute hand at 10: LED 8
GLUE_S = 23 * 60 + 41
GOLD, PLUM = marker.LANES[0][0], marker.LANES[1][0]


class StandInClock:
    """What marker.py and the bridge's /voice and /marker use of glanced's Clock, recording the notices."""
    def __init__(self, folder, name="shop"):
        self.name = name
        self.unread = unread.Unread("stand-in-test")
        self.unread.path = Path(folder) / f"unread-{name}.json"
        self.unread.items = []
        self.sent = []
        self.woken_up = 0

    async def notify(self, **kw):
        self.sent.append(kw)

    def wake(self):
        self.woken_up += 1

    async def alert(self, source, keep=False, flash=False, **kw):
        self.sent.append(kw)

    async def refresh_ring(self):
        pass

    async def countdown(self, due, owner, text):
        pass


def mk(name="", start=T0, id="m1", lane=0):
    item = {"id": id, "kind": "marker", "source": "marker", "name": name, "start": start, "time": start,
            "lane": lane, "color": marker.color_of(lane), "anim": "Wheel", "text": ""}
    item["text"] = marker.text_of(item, start)
    return item


class WithLog(unittest.TestCase):
    """Each test with a time log of its own in a temporary folder, never the bridge's."""
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patch = mock.patch.object(marker, "book", marker.TimeLog(Path(self.folder.name) / "timelog.json"))
        patch.start()
        self.addCleanup(patch.stop)


class Words(unittest.TestCase):
    def test_minutes(self):
        self.assertEqual([marker.minutes(s) for s in (0, 59, 60, GLUE_S, 3600, 3900, 7260)],
                         ["JUST STARTED", "JUST STARTED", "1 MIN", "23 MIN", "1 HR", "1 HR 5 MIN", "2 HR 1 MIN"])

    def test_readout_and_spoken(self):
        self.assertEqual([marker.readout(s) for s in (0, 59.9, GLUE_S, 3912)], ["0:00", "0:59", "23:41", "1:05:12"])
        self.assertEqual([marker.spoken(s) for s in (1, 45, 60, GLUE_S, 3600, 3912, 7200)],
                         ["1 second", "45 seconds", "1 minute", "23 minutes 41 seconds", "1 hour", "1 hour 5 minutes",
                          "2 hours"])

    def test_text_and_called(self):
        self.assertEqual(marker.text_of(mk("GLUE"), T0 + GLUE_S), "GLUE 23 MIN")
        self.assertEqual(marker.text_of(mk(), T0 + 3900), "MARKER 1 HR 5 MIN")
        self.assertEqual([marker.called({"name": n}) for n in ("JUNO BURN-IN", "", "MARKER", "STOPWATCH")],
                         ["the juno burn-in", "the marker", "the marker", "the stopwatch"])

    def test_clean_name(self):
        self.assertEqual(marker.clean_name("the glue"), "GLUE")
        self.assertEqual(marker.clean_name("GLUE STOPWATCH"), "GLUE")
        self.assertEqual(marker.clean_name("the stopwatch"), "STOPWATCH")  # the stopwatch's words alone
        self.assertEqual(marker.clean_name("stop watch"), "STOPWATCH")
        self.assertEqual(marker.clean_name("STOPWATCH"), "STOPWATCH")
        self.assertEqual(marker.clean_name("a marker"), "")
        self.assertEqual(marker.clean_name("Andy's Juno"), "ANDY'S JUNO")
        self.assertEqual(len(marker.clean_name("x" * 40)), marker.NAME_CHARS)

    def test_screen_words(self):
        seconds = (0, 59, 60, GLUE_S, 3599, 3600, 3900, 10 * 3600 - 1, 10 * 3600, 72 * 3600 - 1)
        words = [marker.screen_words(s) for s in seconds]
        self.assertEqual(words, ["0 MIN", "0 MIN", "1 MIN", "23 MIN", "59 MIN", "1H 00M", "1H 05M", "9H 59M", "10 HRS",
                                 "71 HRS"])
        self.assertTrue(all(len(w) <= 6 for w in words))  # longer scrolls on the clock

    def test_names_match_as_dictated(self):
        self.assertTrue(marker.has_words("JUNO BURN-IN", "the burn in"))
        self.assertTrue(marker.has_words("JUNO BURN-IN", "burnin on the juno"))
        self.assertTrue(marker.has_words("SAM'S RHODES GLUE-UP", "sams glue up"))
        self.assertTrue(marker.has_words("CAPACITOR REFORM", "the cap"))  # the start of a word
        self.assertFalse(marker.has_words("JUNO BURN-IN", "rhodes burn-in"))
        self.assertFalse(marker.has_words("OVEN PREHEAT", "the heat"))  # never a piece from inside a word
        self.assertFalse(marker.has_words("SETUP", "up"))
        self.assertFalse(marker.has_words("JUNO BURN-IN", "no"))


class MinutesAgo(unittest.TestCase):
    def test_minutes_and_clock_times(self):
        self.assertEqual(marker.minutes_ago(10, "", T0), 10)
        self.assertEqual(marker.minutes_ago(0, "", T0), 0)
        self.assertEqual(marker.minutes_ago(0, "9:15", T0), 295)  # this morning, 4 h 55 min before 14:10
        self.assertEqual(marker.minutes_ago(0, "12:30", T0), 100)  # half past noon
        self.assertEqual(marker.minutes_ago(0, "2", T0), 10)  # 2 means 14:00 here
        self.assertEqual(marker.minutes_ago(0, "9:15pm", T0), 16 * 60 + 55)  # last night
        self.assertEqual(marker.minutes_ago(0, "21:15", T0), 16 * 60 + 55)
        self.assertEqual(marker.minutes_ago(0, "9:15 p.m.", T0), 16 * 60 + 55)
        self.assertEqual(marker.minutes_ago(0, "2:10", T0 - 30), 0)  # half a minute ahead: now

    def test_refused(self):
        for at in ("25:00", "9:75", "13pm", "soon"):
            with self.assertRaises(ValueError, msg=at):
                marker.minutes_ago(0, at, T0)
        for ago in (-5, 25 * 60, "lots"):
            with self.assertRaises(ValueError, msg=ago):
                marker.minutes_ago(ago, "", T0)


class Drawing(unittest.TestCase):
    def draw(self, seconds, item=None):
        item = item or mk()
        return marker.drawing([item], item["start"] + seconds)

    def test_a_mark_from_the_start(self):
        self.assertEqual(self.draw(0), [(1, 8, 1, GOLD)])

    def test_ends_behind_the_minute_hand(self):  # 14:25: 12 lights, LEDs 8-19, the last one up to minute 25
        self.assertEqual(self.draw(15 * 60), [(1, 8, 12, GOLD)])

    def test_split_past_twelve(self):
        self.assertEqual(self.draw(3599), [(1, 8, 40, GOLD), (1, 0, 7, GOLD)])
        late = mk(start=datetime.datetime(2026, 11, 26, 14, 55).timestamp())  # LED 44
        self.assertEqual(self.draw(10 * 60, late), [(1, 44, 4, GOLD), (1, 0, 4, GOLD)])

    def test_hours_are_pips_on_the_other_ring(self):
        self.assertEqual(self.draw(3600), [(1, 8, 1, GOLD), (2, 8, 2, GOLD)])
        self.assertEqual(self.draw(2.5 * 3600), [(1, 8, 24, GOLD), (2, 8, 2, GOLD), (2, 12, 2, GOLD)])
        self.assertEqual(sum(1 for ring, *_ in self.draw(30 * 3600) if ring == 2), marker.MAX_HOUR_PIPS)

    def test_the_second_lane(self):  # on ring 2 in plum, its hours on ring 1
        second = mk("GLUE", start=T0 + 1800, id="b", lane=1)  # 14:40: LED 32
        self.assertEqual(self.draw(3900, second), [(2, 32, 4, PLUM), (1, 32, 2, PLUM)])

    def test_two_at_once(self):  # both lights first, then the pips over them
        first, second = mk("BURN", id="a", lane=0), mk("GLUE", start=T0 + 1800, id="b", lane=1)
        self.assertEqual(marker.drawing([second, first], T0 + 5400),
                         [(1, 8, 24, GOLD), (2, 32, 1, PLUM), (2, 8, 2, GOLD), (1, 32, 2, PLUM)])

    def test_only_two_lanes_drawn(self):
        self.assertEqual(marker.drawing([mk(lane=2), {**mk(), "lane": None}], T0 + 60), [])

    def test_on_the_status_ring_with_the_rest(self):  # the items, the focus stretch, then the marker
        clock = type("C", (), {})()
        clock.unread = type("U", (), {"items": [{"id": "m", "text": "ORDER", "color": "Red"}, mk("GLUE")]})()
        clock.focus = (T0, 75 * 60)
        segs = statusring.picture(clock, T0 + 15 * 60)
        self.assertEqual([statusring.ring_of(s) for s in segs], [0, 0, 3, 1])
        self.assertEqual(segs[1] >> 16, pb.Color.Value(GOLD))  # its unread segment, in its colour
        self.assertEqual(segs[-1], statusring.segment(8, 12, GOLD, 1))
        scene = pb.CustomScene()
        scene.ParseFromString(statusring.scene_bytes(segs)[4:])
        self.assertEqual(len(scene.object), 2)  # the fill and the oldest item's pulse


class Lanes(WithLog):
    def test_lanes_and_colours(self):
        clock = StandInClock(self.folder.name)

        async def run():
            for n, name in enumerate(("burn", "glue", "oven")):
                await marker.start(clock, name.upper(), now=T0 + n)
            self.assertEqual([(i["lane"], i["color"]) for i in clock.unread.items],
                             [(0, GOLD), (1, PLUM), (2, marker.MORE_COLORS[0])])
            await marker.finish(clock, clock.unread.items[0], T0 + 60)
            await marker.start(clock, "TEA", now=T0 + 90)  # the first lane free again
            self.assertEqual([(i["name"], i["lane"]) for i in clock.unread.items], [("GLUE", 1), ("OVEN", 2), ("TEA", 0)])
        asyncio.run(run())
        self.assertEqual(marker.color_of(5), marker.MORE_COLORS[1])


class ClearAll(WithLog):
    def test_running_one_stays(self):
        clock = StandInClock(self.folder.name)
        clock.unread.items = [mk("GLUE", id="run"), {"id": "mail", "text": "ORDER"},
                              {"id": "meds", "kind": "checkin", "text": "MEDS"}]
        self.assertEqual(clock.unread.clear(), 1)
        self.assertEqual([i["id"] for i in clock.unread.items], ["run", "meds"])

    def test_damaged_one_goes(self):  # no start time (a hand-edited file): not a marker, so a clear-all takes it
        clock = StandInClock(self.folder.name)
        clock.unread.items = [{"id": "bad", "kind": "marker", "text": "GLUE 3 MIN"}, {**mk(), "start": "soon"}]
        self.assertFalse(any(marker.running(i) for i in clock.unread.items))
        marker.tick(clock, T0)  # skipped, no crash
        clock.unread.clear()
        self.assertEqual(clock.unread.items, [])


class Commands(WithLog):
    def setUp(self):
        super().setUp()
        self.clock = StandInClock(self.folder.name)

    def do(self, action, name="", now=T0, item_id="", ago=0, at=""):
        return asyncio.run(marker.command([self.clock], self.clock, action, name, item_id, now=now, ago=ago, at=at))

    def entry(self):
        entry, = marker.logbook().entries
        return entry

    def test_start_sounds_and_logs(self):
        self.assertEqual(self.do("start", "glue"), "Started the glue.")
        item, = self.clock.unread.items
        self.assertEqual((item["kind"], item["start"], item["text"], item["lane"], item["color"]),
                         ("marker", T0, "GLUE JUST STARTED", 0, GOLD))
        self.assertEqual(self.clock.sent[-1], {"text": "GLUE STARTED", "color": GOLD, "anim": "Wheel", "sound": "Rise",
                                               "priority": "critical", "quiet": marker.SWITCH_S})
        self.assertEqual(self.entry(), {"id": item["id"], "name": "GLUE", "clock": "shop", "start": T0, "done": None,
                                        "end": None})
        saved = json.loads((Path(self.folder.name) / "timelog.json").read_text())
        self.assertEqual(saved["entries"][0]["name"], "GLUE")
        self.assertTrue(self.clock.unread.path.exists())

    def test_starts_on_the_sound(self):  # said now, it starts when the clock took the notice and sounded
        async def slow(**kw):
            self.clock.sent.append(kw)
            await asyncio.sleep(0.3)  # the link busy with another write
        self.clock.notify = slow
        asked = time.time()
        self.assertEqual(asyncio.run(marker.command([self.clock], self.clock, "start", "off switch")),
                         "Started the off switch.")
        item, = self.clock.unread.items
        self.assertGreaterEqual(item["start"], asked + 0.3)
        self.assertEqual(self.entry()["start"], item["start"])  # the log has the moved start too
        saved, = json.loads(self.clock.unread.path.read_text())
        self.assertEqual(saved["start"], item["start"])

    def test_done_while_it_starts(self):  # a finish while the start notice goes keeps its time
        async def slow(**kw):
            self.clock.sent.append(kw)
            if kw["sound"] == "Rise":
                await asyncio.sleep(0.3)
        self.clock.notify = slow

        async def run():
            starting = asyncio.create_task(marker.command([self.clock], self.clock, "start", "glue"))
            await asyncio.sleep(0.1)
            said = await marker.command([self.clock], self.clock, "done", "glue")
            self.assertTrue(said.startswith("The glue is done: "), said)
            await starting
        asyncio.run(run())
        self.assertEqual(self.clock.unread.items, [])
        self.assertEqual(self.entry()["end"], "done")
        self.assertLess(self.entry()["start"], self.entry()["done"])

    def test_started_earlier(self):
        self.assertEqual(self.do("start", "glue", ago=10), "Marked the glue as started at 2:00.")
        self.assertEqual(self.do("start", "oven", at="9:15"), "Marked the oven as started at 9:15.")
        glue, oven = self.clock.unread.items
        self.assertEqual((glue["start"], oven["start"]), (T0 - 600, T0 - 295 * 60))
        self.assertEqual(self.clock.sent[-1]["sound"], "Rise")  # still sounds, but doesn't move the start
        self.assertEqual(marker.drawing([glue], T0)[0][:2], (1, 0))  # its mark where the minute hand was at 2:00
        with self.assertRaises(ValueError):
            self.do("start", "bread", at="25:00")

    def test_starts_when_asked_with_the_clock_away(self):
        async def away(**kw):
            raise ConnectionError("clock not connected")
        self.clock.notify = away
        asked = time.time()
        with self.assertLogs("glanced.marker", "WARNING"):
            self.assertEqual(asyncio.run(marker.command([self.clock], self.clock, "start")), "Started the marker.")
        item, = self.clock.unread.items
        self.assertTrue(asked <= item["start"] <= asked + 0.2)

    def test_one_per_name(self):
        self.do("start", "glue")
        self.assertEqual(self.do("start", "the glue", now=T0 + 300), "The glue is already going: started at 2:10, 5 minutes ago.")
        self.assertEqual(self.do("start", "bread", now=T0 + 300), "Started the bread.")
        self.assertEqual(len(self.clock.unread.items), 2)

    def test_check(self):
        self.do("start", "glue")
        self.assertEqual(self.do("check", "glue", now=T0 + GLUE_S), "The glue started at 2:10, 23 minutes 41 seconds ago.")
        self.assertEqual((self.clock.sent[-1]["text"], self.clock.sent[-1]["sound"]), ("GLUE 23:41", "NoneSound"))
        self.do("start", "bread", now=T0 + 60)
        self.assertEqual(self.do("check", now=T0 + GLUE_S), "The bread, 22 minutes 41 seconds. The glue, 23 minutes 41 seconds.")
        self.assertEqual(self.clock.sent[-1]["text"], "BREAD 22:41  GLUE 23:41")

    def test_done_keeps_the_time_in_the_log(self):
        self.do("start", "glue")
        self.assertEqual(self.do("done", "glue", now=T0 + GLUE_S), "The glue is done: 23 minutes 41 seconds, from 2:10.")
        self.assertEqual(self.clock.unread.items, [])
        self.assertEqual((self.entry()["done"], self.entry()["end"]), (T0 + GLUE_S, "done"))
        self.assertEqual((self.clock.sent[-1]["text"], self.clock.sent[-1]["sound"]), ("GLUE DONE 23:41", "NoneSound"))
        self.assertEqual(self.clock.woken_up, 0)  # the notice's quiet wakes the screens once it's shown (Clock.notify)
        self.assertEqual(self.do("check", "glue", now=T0 + 9999), "The glue ran 23 minutes 41 seconds, from 2:10 to 2:33.")
        self.assertEqual(self.do("done", "glue", now=T0 + 9999), "The glue is already done: it ran 23 minutes 41 seconds.")

    def test_done_earlier(self):
        self.do("start", "glue")
        self.assertEqual(self.do("done", "glue", now=T0 + 3600, ago=5), "The glue is done: 55 minutes, from 2:10.")
        self.assertEqual(self.entry()["done"], T0 + 3300)
        self.do("start", "bread", now=T0 + 3600)
        with self.assertRaises(ValueError):  # before it started
            self.do("done", "bread", now=T0 + 3660, ago=5)

    def test_never_a_guess_between_several(self):
        self.do("start", "glue")
        self.do("start", "bread", now=T0 + 60)
        self.assertEqual(self.do("done", now=T0 + 120), "There are 2 going: the bread and the glue. Say which one.")
        self.assertEqual(self.do("done", "clue", now=T0 + 120), "There's no clue running.")
        self.assertEqual(len(self.clock.unread.items), 2)
        self.assertEqual(self.do("done", "glue", now=T0 + 120), "The glue is done: 2 minutes, from 2:10.")
        self.assertEqual(self.do("done", now=T0 + 180), "The bread is done: 2 minutes, from 2:11.")  # the only one

    def test_the_stopwatchs_words(self):
        self.do("start", "glue")
        self.assertEqual(self.do("done", "STOPWATCH", now=T0 + 60), "There's no stopwatch running.")  # never the glue
        self.assertEqual(self.do("start", "STOPWATCH", now=T0 + 60), "Started the stopwatch.")
        self.assertEqual(self.do("stop", "the stopwatch", now=T0 + 180), "The stopwatch is done: 2 minutes, from 2:11.")
        self.assertEqual(self.do("stop", "STOPWATCH", now=T0 + 240),  # said twice: still not the glue
                         "The stopwatch is already done: it ran 2 minutes.")
        self.assertEqual([i["name"] for i in self.clock.unread.items], ["GLUE"])

    def test_nothing_there(self):
        self.assertEqual(self.do("done"), "There's no marker running.")
        self.assertEqual(self.do("check", "glue"), "There's no glue running.")
        self.assertEqual(self.do("cancel", "glue"), "There's no glue running.")
        with self.assertRaises(ValueError):
            self.do("pause")

    def test_cancel_takes_it_off_the_log(self):
        self.do("start", "glue")
        self.do("start", "bread", now=T0 + 60)
        glue, bread = self.clock.unread.items
        self.assertEqual(self.do("cancel", item_id=bread["id"], now=T0 + 120), "Cancelled the bread. It's off the log too.")
        self.assertEqual(self.do("done", item_id=glue["id"], now=T0 + 120), "The glue is done: 2 minutes, from 2:10.")
        self.assertEqual([e["name"] for e in marker.logbook().entries], ["GLUE"])
        self.assertEqual(self.clock.woken_up, 1)  # the cancel had no notice to wait out

    def test_list(self):
        midnight = datetime.datetime(2026, 11, 26).timestamp()
        bread = mk("BREAD", start=midnight - 7 * 3600, id="bread")  # yesterday at 5 pm, still going
        self.clock.unread.items = [bread]
        book = marker.logbook()
        book.entries = [{"id": "old", "name": "TEA", "clock": "shop", "start": midnight - 30 * 3600, "done": None, "end": "done"},
                        {"id": "bread", "name": "BREAD", "clock": "shop", "start": bread["start"], "done": None, "end": None},
                        {"id": "glue", "name": "GLUE", "clock": "shop", "start": T0, "done": T0 + GLUE_S, "end": "done"},
                        {"id": "oven", "name": "OVEN", "clock": "shop", "start": T0 + 60, "done": None, "end": "gone"}]
        self.assertEqual(self.do("list", now=T0 + 3600),
                         "Started today: the bread yesterday at 5:00, going for 22 hours 10 minutes; the glue at 2:10, "
                         "done after 23 minutes 41 seconds; the oven at 2:11, not marked done.")
        book.entries = []
        self.clock.unread.items = []
        self.assertEqual(self.do("list"), "Nothing started today.")

    def test_meant(self):  # what the voice patterns took for a marker command, and is
        clocks = [self.clock]
        self.assertTrue(marker.meant(clocks, {"action": "start", "name": "DISHES"}))
        self.assertTrue(marker.meant(clocks, {"action": "list", "name": ""}))
        self.assertFalse(marker.meant(clocks, {"action": "done", "name": "DISHES"}))  # "the dishes are done": Haiku's
        self.do("start", "dishes")
        self.assertTrue(marker.meant(clocks, {"action": "done", "name": "DISHES"}))
        self.do("done", "dishes", now=T0 + 60)
        self.assertTrue(marker.meant(clocks, {"action": "check", "name": "dishes"}))  # in the log
        self.assertFalse(marker.meant(clocks, {"action": "cancel", "name": "dishes"}))
        self.assertFalse(marker.meant(clocks, {"action": "check", "name": ""}))  # nothing running


class Tick(WithLog):
    def test_words_kept_up_and_the_limit(self):
        clock = StandInClock(self.folder.name)
        clock.unread.items = [mk("GLUE", id="run")]
        marker.logbook().started(clock.unread.items[0], "shop")
        marker.tick(clock, T0 + 59)
        self.assertEqual(clock.unread.items[0]["text"], "GLUE JUST STARTED")
        marker.tick(clock, T0 + GLUE_S)
        self.assertEqual(clock.unread.items[0]["text"], "GLUE 23 MIN")
        self.assertIn("GLUE 23 MIN", clock.unread.path.read_text())
        marker.tick(clock, T0 + marker.MAX_HOURS * 3600 + 20)  # even with the bridge down at its limit
        self.assertEqual((clock.unread.items, clock.woken_up), ([], 1))
        entry, = marker.logbook().entries
        self.assertEqual((entry["end"], entry["done"]), ("limit", None))

    def test_one_that_left_the_clock_some_other_way(self):
        clock = StandInClock(self.folder.name)
        clock.unread.items = [mk("GLUE", id="here")]
        book = marker.logbook()
        book.started(clock.unread.items[0], "shop")
        book.started(mk("GONE", id="gone"), "shop")
        book.started(mk("FAMILY", id="fam"), "family")  # another clock's, left alone
        with self.assertLogs("glanced.marker", "INFO"):
            marker.tick(clock, T0 + 60)
        self.assertEqual([(e["id"], e["end"]) for e in book.entries], [("here", None), ("gone", "gone"), ("fam", None)])

    def test_a_stopwatch_from_before_goes_on_as_a_marker(self):
        clock = StandInClock(self.folder.name)
        clock.unread.items = [{"id": "sw", "kind": "stopwatch", "source": "stopwatch", "name": "", "start": T0, "text": "x"},
                              {"id": "old", "kind": "stopwatch", "name": "GLUE", "start": T0, "stopped": T0 + 9, "text": "y"},
                              {"id": "mail", "text": "ORDER"}]
        marker.adopt(clock, T0 + 120)
        item = clock.unread.items[0]
        self.assertEqual([i["id"] for i in clock.unread.items], ["sw", "mail"])  # the stopped one gone
        self.assertEqual((item["kind"], item["name"], item["lane"], item["color"], item["text"]),
                         ("marker", "STOPWATCH", 0, GOLD, "STOPWATCH 2 MIN"))
        self.assertEqual(marker.logbook().entries[0]["start"], T0)


class Log(unittest.TestCase):
    def test_kept_and_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "timelog.json"
            book = marker.TimeLog(path)
            book.started(mk("GLUE"), "shop")
            book.ended(mk("GLUE"), "shop", T0 + 60)
            again = marker.TimeLog(path)
            self.assertEqual(again.entries, book.entries)
            self.assertEqual(again.last("the glue")["done"], T0 + 60)
            self.assertIsNone(again.last(""))
            path.write_text("not json")
            self.assertEqual(marker.TimeLog(path).entries, [])
            path.write_text(json.dumps({"entries": [{"id": "x"}, "junk", {"id": "y", "start": T0}]}))
            self.assertEqual([e["id"] for e in marker.TimeLog(path).entries], ["y"])

    def test_the_oldest_go_first(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(marker, "MAX_LOG", 3):
            book = marker.TimeLog(Path(folder) / "timelog.json")
            for n in range(5):
                book.started(mk(str(n), id=str(n)), "shop")
            self.assertEqual([e["id"] for e in book.entries], ["2", "3", "4"])

    def test_a_log_that_cant_be_saved(self):
        book = marker.TimeLog(Path("/nonexistent/folder/timelog.json"))
        with self.assertLogs("glanced.marker", "WARNING"):
            book.started(mk("GLUE"), "shop")
        self.assertEqual(len(book.entries), 1)


class Voice(unittest.TestCase):
    def said(self, text):
        return clockvoice.parse(text, ["shop"])

    def test_commands(self):
        for text, body in [
                ("hey glance, started the burn-in on the Juno", {"action": "start", "name": "JUNO BURN-IN"}),
                ("clock, I started the burn-in on the Juno ten minutes ago", {"action": "start", "name": "JUNO BURN-IN", "ago": 10}),
                ("clock, started the burn in at nine fifteen", {"action": "start", "name": "BURN IN", "at": "9:15"}),
                ("clock, glue up started half an hour ago", {"action": "start", "name": "GLUE UP", "ago": 30}),
                ("clock, kicked off the cap reforming on Sam's Rhodes", {"action": "start", "name": "SAM'S RHODES CAP REFORMING"}),
                ("clock, start a marker", {"action": "start", "name": "MARKER"}),
                ("clock, marker for the glue", {"action": "start", "name": "GLUE"}),
                ("clock, the Juno burn-in's done", {"action": "done", "name": "JUNO BURN-IN"}),
                ("clock, I'm done with the glue-up", {"action": "done", "name": "GLUE-UP"}),
                ("clock, finished the glue up 5 minutes ago", {"action": "done", "name": "GLUE UP", "ago": 5}),
                ("clock, how long since I started the Juno burn-in?", {"action": "check", "name": "JUNO BURN-IN"}),
                ("clock, how long has the burn-in been going", {"action": "check", "name": "BURN-IN"}),
                ("clock, what did I start today?", {"action": "list", "name": ""}),
                ("clock, what's running", {"action": "list", "name": ""}),
                ("clock, read me the time log", {"action": "list", "name": ""}),
                ("clock, cancel the burn-in", {"action": "cancel", "name": "BURN-IN"}),
                ("clock, mark the glue done", {"action": "done", "name": "GLUE"}),
                ("clock, log the glue as finished", {"action": "done", "name": "GLUE"}),
                ("clock, mark the glue as started", {"action": "start", "name": "GLUE"}),
                ("clock, show me the time log", {"action": "list", "name": ""}),
                ("clock, show me the stopwatch", {"action": "check", "name": "STOPWATCH"}),
                ("clock, start a stopwatch", {"action": "start", "name": "STOPWATCH"}),
                ("clock, stopwatch for the glue", {"action": "start", "name": "GLUE"}),
                ("clock, start a glue stopwatch", {"action": "start", "name": "GLUE"}),
                ("clock, stop the stopwatch", {"action": "done", "name": "STOPWATCH"}),
                ("clock, stopwatch stop", {"action": "done", "name": "STOPWATCH"}),
                ("clock, stop the glue stopwatch", {"action": "done", "name": "GLUE"}),
                ("clock, how long's the stopwatch", {"action": "check", "name": "STOPWATCH"}),
                ("clock, cancel the stopwatch", {"action": "cancel", "name": "STOPWATCH"})]:
            self.assertEqual(self.said(text), ("/marker", body, None), text)

    def test_not_a_marker_command(self):
        self.assertIsNone(self.said("clock, set a stopwatch for five minutes"))  # a timer: Haiku
        self.assertIsNone(self.said("clock, stop watching the glue"))
        self.assertIsNone(self.said("clock, stop the timer"))  # Haiku's cancel, as before
        self.assertIsNone(self.said("clock, I started working on the Juno"))  # Haiku's switch_job
        self.assertIsNone(self.said("clock, cancel it"))  # Haiku knows what "it" is
        self.assertIsNone(self.said("clock, it's done"))
        self.assertIsNone(self.said("clock, that's done"))
        self.assertIsNone(self.said("clock, how is it going"))
        self.assertIsNone(self.said("clock, check it"))
        self.assertEqual(self.said("clock, say the glue is done")[1]["text"], "THE GLUE IS DONE")  # words on the clock
        self.assertEqual(self.said("clock, show the burn-in started")[1]["text"], "THE BURN-IN STARTED")
        self.assertEqual(self.said("clock, make a note to buy a stopwatch")[0], "/note")
        self.assertEqual(self.said("clock, remind me in 20 minutes to start the burn-in")[1]["kind"], "timer")
        self.assertEqual(self.said("clock, start focus")[0], "/stages")
        self.assertEqual(self.said("clock, Sam dropped off the Rhodes")[0], "/dropoff/arrived")
        self.assertEqual(self.said("clock, clear notifications")[0], "/unread/clear")
        self.assertEqual(self.said("clock, show back in 5")[0], "/notify")

    def test_haiku_tool(self):
        tool = next(t for t in brain.tools(["shop"]) if t["name"] == "marker")
        self.assertTrue(tool["strict"])
        self.assertEqual(tool["input_schema"]["properties"]["action"]["enum"], ["start", "check", "done", "cancel", "list"])
        self.assertEqual(sorted(tool["input_schema"]["required"]), ["action", "clock", "label", "minutes_ago"])
        self.assertFalse(any(t["name"] == "stopwatch" for t in brain.tools(["shop"])))


class Bridge(WithLog):
    """/voice, /marker, /timelog and /unread/clear through the bridge's own handlers, with a stand-in clock and Haiku
    stubbed."""

    def run_app(self, steps):
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            clock = StandInClock(self.folder.name)
            async with TestClient(TestServer(glanced.make_app({"shop": clock}))) as client:
                async def post(path, body):
                    r = await client.post(path, json=body)
                    return r.status, await r.json()

                async def get(path):
                    r = await client.get(path)
                    return r.status, await r.json()
                await steps(clock, post, get)
        asyncio.run(run())

    def test_voice_and_panel(self):
        async def steps(clock, post, get):
            status, r = await post("/voice", {"text": "clock, started the burn-in on the Juno"})
            self.assertEqual((status, r["reply"], r["via"]), (200, "Started the juno burn-in.", "pattern"))
            item, = clock.unread.items
            clock.unread.items.append({"id": "mail", "text": "ORDER", "source": "mail"})
            status, r = await post("/voice", {"text": "clock, clear notifications"})
            self.assertEqual(r["reply"], "Cleared. The juno burn-in keeps going.")
            self.assertEqual([i["id"] for i in clock.unread.items], [item["id"]])
            status, r = await post("/marker", {"action": "check", "name": "juno"})
            self.assertTrue(r["say"].startswith("The juno burn-in started at "), r)
            status, r = await post("/marker", {"action": "done", "id": item["id"]})
            self.assertEqual(status, 200)
            self.assertTrue(r["say"].startswith("The juno burn-in is done: "), r)
            status, r = await get("/timelog")
            self.assertEqual([(e["name"], e["end"]) for e in r["entries"]], [("JUNO BURN-IN", "done")])
            status, r = await post("/marker", {"action": "check"})
            self.assertEqual((status, r["error"]), (404, "There's no marker running."))
            self.assertEqual((await post("/marker", {"action": "jump"}))[0], 400)
            self.assertEqual((await post("/marker", {"action": "start", "at": "25:00"}))[0], 400)
            self.assertEqual((await get("/timelog?limit=x"))[0], 400)
        self.run_app(steps)

    def test_said_earlier_and_listed(self):
        async def steps(clock, post, get):
            status, r = await post("/voice", {"text": "clock, I started the glue-up twenty minutes ago"})
            self.assertTrue(r["reply"].startswith("Marked the glue-up as started at "), r)
            self.assertAlmostEqual(clock.unread.items[0]["start"], time.time() - 1200, delta=5)
            status, r = await post("/voice", {"text": "clock, what did I start today?"})
            self.assertTrue(r["reply"].startswith("Started today: the glue-up at "), r)
        self.run_app(steps)

    def test_no_marker_by_that_name_goes_to_haiku(self):
        async def steps(clock, post, get):
            with mock.patch.object(brain, "understand", mock.AsyncMock(return_value=("reply", "I can't wash dishes."))):
                status, r = await post("/voice", {"text": "clock, the dishes are done"})
            self.assertEqual((r["reply"], r["via"]), ("I can't wash dishes.", "haiku"))
        self.run_app(steps)

    def test_haiku_marker_and_cancel(self):
        async def steps(clock, post, get):
            await post("/marker", {"action": "start", "name": "glue"})
            tool = ("tool", "marker", {"action": "check", "label": "GLUE", "minutes_ago": 0, "clock": ""})
            status, r = await post("/voice", {"text": "clock, how's my glue doing"})  # the patterns know that one
            self.assertEqual((r["via"], r["reply"][:19]), ("pattern", "The glue started at"))
            with mock.patch.object(brain, "understand", mock.AsyncMock(return_value=tool)) as haiku:
                status, r = await post("/voice", {"text": "clock, any news on that glue"})
                self.assertEqual(r["via"], "haiku")
                self.assertTrue(r["reply"].startswith("The glue started at "), r)
                self.assertIn("a started marker, started", haiku.call_args.args[3])  # listed under Set now
            with mock.patch.object(brain, "understand", mock.AsyncMock(return_value=("tool", "cancel", {"what": "GLUE", "clock": ""}))):
                status, r = await post("/voice", {"text": "clock, scrap that glue thing"})
                self.assertEqual(r["reply"], "Cancelled the glue. It's off the log too.")
            self.assertEqual(clock.unread.items, [])
        self.run_app(steps)

    def test_the_lists_clear_is_its_done(self):
        async def steps(clock, post, get):
            await post("/marker", {"action": "start", "name": "glue"})
            item, = clock.unread.items
            sent = len(clock.sent)
            self.assertEqual(await post("/unread/clear", {"id": item["id"]}), (200, {"cleared": 1}))
            self.assertEqual((clock.unread.items, len(clock.sent), clock.woken_up), ([], sent, 1))  # quietly
            status, r = await get("/timelog")
            self.assertEqual(r["entries"][0]["end"], "done")
        self.run_app(steps)


class Done(Exception):
    """Ends a watcher's loop in a test."""


def stepper(steps):
    """A stand-in wait: each call runs the next of steps (a function changing the clock, or None) at once, and
    raises Done when they run out."""
    calls = iter(steps)

    async def wait(*_args):
        step = next(calls, Done)
        if step is Done:
            raise Done
        if step:
            step()
    return wait


class ScreenClock:
    """What statusring.watch uses of glanced's Clock (every screen switched on), recording the writes."""
    def __init__(self, items=()):
        self.name = "shop"
        self.unread = type("U", (), {})()
        self.unread.items = list(items)
        self.client, self.connected, self.last_alert, self.ring = object(), True, 0.0, None
        self.screens = type("S", (), {"on": staticmethod(lambda screen: True)})()
        self.writes = []

    async def write(self, data):
        self.writes.append(bytes(data))


def real_clock(folder):
    """glanced's own Clock on a list in folder, what it would show or write recorded instead."""
    clock = glanced.Clock("stand-in-test", "00:00:00:00:00:00")
    clock.unread.path, clock.unread.items = Path(folder) / "unread.json", []
    clock.shown, clock.writes = [], []

    async def show(data, flash=False, quiet=None):
        clock.shown.append((data, flash))

    async def write(data):
        clock.writes.append(bytes(data))
    clock.show, clock.write = show, write
    return clock


class Link:
    """A stand-in Bluetooth link that's always up, recording what's written over it."""
    is_connected = True

    def __init__(self):
        self.writes = []

    async def write_gatt_char(self, _char, data, response=True):
        self.writes.append(bytes(data))


def linked_clock(folder):
    """glanced's own Clock on a list in folder, its notices and writes going over a stand-in Link."""
    clock = glanced.Clock("stand-in-test", "00:00:00:00:00:00")
    clock.unread.path, clock.unread.items = Path(folder) / "unread.json", []
    clock.client = Link()
    clock.screens = type("S", (), {"on": staticmethod(lambda screen: True)})()
    return clock


class SharedClock(WithLog):
    """A marker shares the clock (Greg, 2026-11-29): the other screens, the replay, countdowns and alerts go on;
    its minutes have a text screen, and a start or finish shows on the ring within seconds."""

    def test_screen_picture_and_bytes(self):
        clock = StandInClock(self.folder.name)
        self.assertEqual(marker.screen(clock, T0), ())
        clock.unread.items = [mk("GLUE", id="a"), mk("BREAD", start=T0 + 600, id="b", lane=1)]
        self.assertEqual(marker.screen(clock, T0 + 600 + GLUE_S), ("23 MIN",))  # the newest one's
        data = marker.screen_bytes(("23 MIN",))
        self.assertEqual(data[:4], bytes([7, 16, 16, 9]))  # ForecastScene, priority 16, text only, slot 9
        scene = pb.ForecastScene()
        scene.ParseFromString(data[4:])
        self.assertEqual((scene.template, len(scene.values)), (b"23 MIN", 48))

    def test_every_screen_shows(self):
        clock = StandInClock(self.folder.name)
        clock.screens = type("S", (), {"on": staticmethod(lambda screen: screen != "forecast")})()
        clock.unread.items = [mk("GLUE")]
        everything = ("status", "schedule", "animation", "screensaver", "claude", "words")
        self.assertEqual([statusring.shows(clock, s) for s in everything + ("forecast", None)], [True] * 6 + [False, True])

    def test_minutes_screen(self):
        clock = ScreenClock()

        def start():
            clock.unread.items.append(mk("GLUE", start=time.time() - GLUE_S))

        def done():
            clock.unread.items.clear()

        async def run():
            with mock.patch.object(statusring, "nap", stepper([None, start, done])), self.assertRaises(Done):
                await statusring.watch(clock, marker.screen, marker.screen_bytes, marker.SCREEN_SLOT, "marker screen", None)
        asyncio.run(run())
        delete = bytes([33, 0, 0, 9])
        self.assertEqual([clock.writes[0], clock.writes[2]], [delete, delete])  # a leftover cleared; gone when done
        scene = pb.ForecastScene()
        scene.ParseFromString(clock.writes[1][4:])
        self.assertEqual((clock.writes[1][:4], scene.template), (bytes([7, 16, 16, 9]), b"23 MIN"))
        self.assertEqual(len(clock.writes), 3)

    def test_the_ring_shows_a_start_and_a_finish_soon(self):
        clock = linked_clock(self.folder.name)
        ring = bytes([0, statusring.PRIORITY, statusring.MODE_WATCHFACE, statusring.SLOT])
        delete = bytes([33, 0, 0, statusring.SLOT])

        def ring_writes():
            return [w for w in clock.client.writes if w[:4] == ring or w == delete]

        async def written(n):
            for _ in range(200):
                if len(ring_writes()) >= n:
                    return
                await asyncio.sleep(0.01)

        async def run():
            loop = asyncio.create_task(statusring.watch(clock))
            await asyncio.sleep(0.05)  # in its first 20 s nap
            with mock.patch.object(marker, "quiet_for", lambda text: 0.05):
                await marker.command([clock], clock, "start", "glue")
                await written(1)
                scene = pb.CustomScene()
                scene.ParseFromString(ring_writes()[0][4:])
                self.assertIn(statusring.segment(marker.mark(clock.unread.items[0]["start"]), 1, GOLD, 1),
                              list(scene.object[0].fill.segment))  # the mark on ring 1
                await marker.command([clock], clock, "done", "glue")
                await written(2)
            self.assertEqual(ring_writes()[1], delete)  # nothing left to draw
            loop.cancel()
        asyncio.run(run())

    def test_the_replay_shows_it(self):
        clock = StandInClock(self.folder.name)
        glue = mk("GLUE", start=time.time())
        clock.unread.items = [{"id": "m", "text": "ORDER", "source": "mail"}, glue]

        async def run():
            with mock.patch.object(unread.asyncio, "sleep", stepper([None, None])), self.assertRaises(Done):
                await unread.replay(clock)
        asyncio.run(run())
        self.assertEqual([kw["text"] for kw in clock.sent], ["ORDER", glue["text"]])

    def test_alerts_and_countdowns_go_on(self):
        async def run():
            clock = real_clock(self.folder.name)
            now = time.time()
            timer = {"id": "t", "kind": "timer", "text": "TIMER", "ring_due": now + 900, "ring_text": "GLUE SET"}
            clock.unread.items = [timer, mk("GLUE", start=now, id="mk")]
            self.assertTrue(await clock.notify(text="PICKUP 10 MIN SAM"))
            self.assertTrue(await clock.alert("mail", keep=True, text="ORDER"))
            self.assertEqual(len(clock.shown), 2)
            await clock.refresh_ring()
            self.assertEqual((clock.ring, clock.writes[-1][0]), ((timer["ring_due"], "t"), glanced.TIMER))
        asyncio.run(run())

    def test_notify_api(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            clock = real_clock(self.folder.name)
            clock.unread.items = [mk("GLUE", start=time.time())]
            async with TestClient(TestServer(glanced.make_app({"shop": clock}))) as client:
                r = await client.post("/notify", json={"text": "GLANCE-CLOCK", "color": "Darkorange", "priority": "critical"})
                self.assertEqual((r.status, await r.json()), (200, {"ok": True}))
            self.assertEqual(len(clock.shown), 1)
        asyncio.run(run())


class Quiet(unittest.TestCase):
    """A marker's notices keep the screens waiting only about as long as they show, then wake them."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def test_short_quiet_after_a_marker_notice(self):  # the screens wait out its notice, not the usual 45 s
        clock = linked_clock(self.folder.name)

        async def run():
            woken = clock.woken
            await clock.notify(text="GLUE STARTED", quiet=3)
            now = time.time()
            self.assertTrue(statusring.busy(clock, now))
            self.assertFalse(statusring.busy(clock, now + 3))
            self.assertFalse(woken.is_set())
            await clock.notify(text="ORDER")  # any other alert: the usual wait
            await clock.notify(text="GLUE 1:00", quiet=3)
            self.assertTrue(statusring.busy(clock, time.time() + 30))  # the alert before it keeps its own
        asyncio.run(run())

    def test_an_alert_that_takes_the_link_first_keeps_its_wait(self):
        clock = linked_clock(self.folder.name)

        async def run():
            async with clock.lock:  # the link busy with another write: both wait, the order first
                order = asyncio.create_task(clock.notify(text="ORDER"))
                await asyncio.sleep(0)
                glue = asyncio.create_task(clock.notify(text="GLUE STARTED", quiet=3))
                await asyncio.sleep(0)
            await order
            await glue
            self.assertEqual(len(clock.client.writes), 2)
            self.assertTrue(statusring.busy(clock, time.time() + 30))
        asyncio.run(run())

    def test_woken_when_the_wait_ends(self):  # half a second after, an earlier alert's longer wait too
        clock = linked_clock(self.folder.name)

        async def run():
            with mock.patch.object(statusring, "QUIET_AFTER_S", 0.3):
                woken = clock.woken
                await clock.notify(text="GLUE STARTED", quiet=0.05)
                await asyncio.wait_for(woken.wait(), 1)
                self.assertIsNot(clock.woken, woken)  # a fresh one for the next nap
                woken = clock.woken
                await clock.notify(text="ORDER")
                await clock.notify(text="GLUE 1:00", quiet=0.05)
                t = time.monotonic()
                await asyncio.wait_for(woken.wait(), 2)
                self.assertGreater(time.monotonic() - t, 0.6)  # the order's 0.3 s, then half a second
                self.assertFalse(statusring.busy(clock, time.time()))
        asyncio.run(run())

    def test_quiet_grows_with_the_text(self):
        self.assertEqual(marker.quiet_for("STOPWATCH 5:44"), marker.SWITCH_S)  # 8.7 s on the clock
        self.assertAlmostEqual(marker.quiet_for("SANDING THE KITCHEN TABLE 23:41"), 22.2)

    def test_nap(self):  # a screen loop's wait: its seconds, or until woken
        clock = real_clock(self.folder.name)

        async def run():
            t = time.monotonic()
            await statusring.nap(clock, 0.05)
            self.assertGreaterEqual(time.monotonic() - t, 0.04)
            napping = asyncio.create_task(statusring.nap(clock, 30))
            await asyncio.sleep(0.01)
            clock.wake()
            await asyncio.wait_for(napping, 1)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
