"""Stopwatch: counts up, shows its minutes and an arc, survives a clear-all, stops and clears itself.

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
import forecast  # noqa: E402
import glanced  # noqa: E402
import pickups  # noqa: E402
import statusring  # noqa: E402
import stopwatch  # noqa: E402
import unread  # noqa: E402
from glance import pb  # noqa: E402

T0 = datetime.datetime(2026, 11, 26, 14, 10, 0).timestamp()  # the minute hand at 10: LED 8
GLUE_S = 23 * 60 + 41


class StandInClock:
    """What stopwatch.py and the bridge's /voice and /stopwatch use of glanced's Clock, recording the notices."""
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


def sw(name="", start=T0, stopped=None, id="sw1"):
    item = {"id": id, "kind": "stopwatch", "source": "stopwatch", "name": name, "start": start, "time": start,
            "color": "Google26", "anim": "Wheel", "text": ""}
    if stopped:
        item["stopped"] = stopped
    item["text"] = stopwatch.text_of(item, stopped or start)
    return item


class Words(unittest.TestCase):
    def test_minutes(self):
        self.assertEqual([stopwatch.minutes(s) for s in (0, 59, 60, GLUE_S, 3600, 3900, 7260)],
                         ["JUST STARTED", "JUST STARTED", "1 MIN", "23 MIN", "1 HR", "1 HR 5 MIN", "2 HR 1 MIN"])

    def test_readout(self):
        self.assertEqual([stopwatch.readout(s) for s in (0, 59.9, GLUE_S, 3912)], ["0:00", "0:59", "23:41", "1:05:12"])

    def test_spoken(self):
        self.assertEqual([stopwatch.spoken(s) for s in (1, 45, 60, GLUE_S, 3600, 3912, 7200)],
                         ["1 second", "45 seconds", "1 minute", "23 minutes 41 seconds", "1 hour", "1 hour 5 minutes",
                          "2 hours"])

    def test_text(self):
        self.assertEqual(stopwatch.text_of(sw("GLUE"), T0 + GLUE_S), "GLUE 23 MIN")
        self.assertEqual(stopwatch.text_of(sw(), T0 + 3900), "STOPWATCH 1 HR 5 MIN")
        self.assertEqual(stopwatch.text_of(sw("GLUE", stopped=T0 + GLUE_S), T0 + 9999), "GLUE 23:41")

    def test_clean_name(self):
        self.assertEqual(stopwatch.clean_name("the glue"), "GLUE")
        self.assertEqual(stopwatch.clean_name("GLUE STOPWATCH"), "GLUE")
        self.assertEqual(stopwatch.clean_name("the stopwatch"), "")
        self.assertEqual(stopwatch.clean_name("stop watch"), "")
        self.assertEqual(stopwatch.clean_name("Andy's Juno"), "ANDY'S JUNO")
        self.assertEqual(len(stopwatch.clean_name("x" * 40)), stopwatch.NAME_CHARS)


class Arc(unittest.TestCase):
    def arc(self, seconds, start=T0, items=None):
        return stopwatch.arc(items or [sw(start=start)], start + seconds)

    def test_a_mark_from_the_start(self):
        self.assertEqual(self.arc(0), [(1, 8, 1)])

    def test_ends_behind_the_minute_hand(self):  # 14:25: 12 lights, LEDs 8-19, the last one up to minute 25
        self.assertEqual(self.arc(15 * 60), [(1, 8, 12)])

    def test_split_past_twelve(self):
        self.assertEqual(self.arc(3599), [(1, 8, 40), (1, 0, 7)])
        start = datetime.datetime(2026, 11, 26, 14, 55).timestamp()  # LED 44
        self.assertEqual(self.arc(10 * 60, start), [(1, 44, 4), (1, 0, 4)])

    def test_hours_are_pips(self):
        self.assertEqual(self.arc(3600), [(1, 8, 1), (2, 8, 2)])
        self.assertEqual(self.arc(2.5 * 3600), [(1, 8, 24), (2, 8, 2), (2, 12, 2)])
        self.assertEqual(sum(1 for ring, _f, _n in self.arc(30 * 3600) if ring == 2), stopwatch.MAX_HOUR_PIPS)

    def test_newest_running_only(self):
        older, newer = sw("GLUE", start=T0, id="a"), sw("BREAD", start=T0 + 300, id="b")  # BREAD from LED 12
        self.assertEqual(stopwatch.arc([older, newer], T0 + 300), [(1, 12, 1)])
        self.assertEqual(stopwatch.arc([sw(stopped=T0 + 60)], T0 + 120), [])

    def test_alone_on_the_status_ring(self):  # only the stopwatch shows: no unread items, no focus stretch
        clock = type("C", (), {})()
        glue = sw("GLUE")
        clock.unread = type("U", (), {"items": [{"id": "m", "text": "ORDER", "color": "Red"}, glue]})()
        clock.focus = (T0, 75 * 60)
        segs = statusring.picture(clock, T0 + 15 * 60)
        self.assertEqual(segs, (statusring.segment(8, 12, "Google26", 1),))
        self.assertEqual(segs[0] >> 16, pb.Color.Value("Google26"))
        scene = pb.CustomScene()
        scene.ParseFromString(statusring.scene_bytes(segs)[4:])
        self.assertEqual(len(scene.object), 1)  # the arc alone: no pulse
        glue["stopped"] = T0 + 15 * 60  # stopped: the items and the focus stretch are back, and no arc
        segs = statusring.picture(clock, T0 + 16 * 60)
        self.assertEqual([statusring.ring_of(s) for s in segs], [0, 0, 3])


class ClearAll(unittest.TestCase):
    def test_running_one_stays(self):
        with tempfile.TemporaryDirectory() as folder:
            clock = StandInClock(folder)
            clock.unread.items = [sw("GLUE", id="run"), sw("OLD", stopped=T0 + 9, id="done"),
                                  {"id": "mail", "text": "ORDER"}, {"id": "meds", "kind": "checkin", "text": "MEDS"}]
            self.assertEqual(clock.unread.clear(), 2)
            self.assertEqual([i["id"] for i in clock.unread.items], ["run", "meds"])
            clock.unread.clear("run")  # its own Clear: gone
            self.assertEqual([i["id"] for i in clock.unread.items], ["meds"])

    def test_damaged_one_goes(self):  # no start time (a hand-edited file): not running, so a clear-all takes it
        with tempfile.TemporaryDirectory() as folder:
            clock = StandInClock(folder)
            clock.unread.items = [{"id": "bad", "kind": "stopwatch", "text": "GLUE 3 MIN"}, {**sw(), "start": "soon"}]
            self.assertFalse(any(stopwatch.running(i) for i in clock.unread.items))
            stopwatch.tick(clock, T0)  # skipped, no crash
            clock.unread.clear()
            self.assertEqual(clock.unread.items, [])


class Commands(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.clock = StandInClock(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def do(self, action, name="", now=T0, item_id=""):
        return asyncio.run(stopwatch.command([self.clock], self.clock, action, name, item_id, now=now))

    def test_start_shows_zero(self):
        self.assertEqual(self.do("start"), "Started the stopwatch.")
        item, = self.clock.unread.items
        self.assertEqual((item["kind"], item["start"], item["text"], item["color"]), ("stopwatch", T0, "STOPWATCH JUST STARTED", "Google26"))
        self.assertEqual(self.clock.sent[-1], {"text": "STOPWATCH 0:00", "color": "Google26", "anim": "Wheel",
                                               "sound": "Rise", "priority": "critical",
                                               "quiet": stopwatch.SWITCH_S})  # the start sounds; the screens change soon
        self.assertTrue(self.clock.unread.path.exists())
        self.do("check", now=T0 + 5)
        self.assertEqual((self.clock.sent[-1]["sound"], self.clock.sent[-1]["quiet"]), ("NoneSound", stopwatch.SWITCH_S))  # asking doesn't

    def test_starts_on_the_sound(self):  # its 0:00 is when the clock took the notice and sounded, not when asked
        async def slow(**kw):
            self.clock.sent.append(kw)
            await asyncio.sleep(0.3)  # the link busy with another write
        self.clock.notify = slow
        asked = time.time()
        self.assertEqual(asyncio.run(stopwatch.command([self.clock], self.clock, "start", "off switch")),
                         "Started the off switch stopwatch.")
        item, = self.clock.unread.items
        self.assertGreaterEqual(item["start"], asked + 0.3)
        self.assertLess(item["start"], time.time() + 0.01)
        saved, = json.loads(self.clock.unread.path.read_text())
        self.assertEqual(saved["start"], item["start"])  # the moved start is the one kept

    def test_stopped_while_it_starts(self):  # a stop while the start notice goes keeps its time
        async def slow(**kw):
            self.clock.sent.append(kw)
            if kw["sound"] == "Rise":
                await asyncio.sleep(0.3)
        self.clock.notify = slow

        async def run():
            starting = asyncio.create_task(stopwatch.command([self.clock], self.clock, "start"))
            await asyncio.sleep(0.1)
            said = await stopwatch.command([self.clock], self.clock, "stop")
            self.assertTrue(said.startswith("Stopped the stopwatch at "), said)
            await starting
        asyncio.run(run())
        item, = self.clock.unread.items
        self.assertLess(item["start"], item["stopped"])  # not moved past its stop

    def test_starts_when_asked_with_the_clock_away(self):
        async def away(**kw):
            raise ConnectionError("clock not connected")
        self.clock.notify = away
        asked = time.time()
        asyncio.run(stopwatch.command([self.clock], self.clock, "start"))
        item, = self.clock.unread.items
        self.assertTrue(asked <= item["start"] <= asked + 0.2)
        self.assertTrue(stopwatch.running(item))

    def test_one_per_name(self):
        self.do("start")
        self.assertEqual(self.do("start", now=T0 + 300), "The stopwatch is already running: 5 minutes.")
        self.assertEqual(self.do("start", "the glue", now=T0 + 300), "Started the glue stopwatch.")
        self.assertEqual(self.do("start", "GLUE", now=T0 + 360), "The glue stopwatch is already running: 1 minute.")
        self.assertEqual(len(self.clock.unread.items), 2)

    def test_check_one_and_several(self):
        self.do("start", "glue")
        self.assertEqual(self.do("check", now=T0 + GLUE_S), "The glue stopwatch is at 23 minutes 41 seconds.")
        self.assertEqual(self.clock.sent[-1]["text"], "GLUE 23:41")
        self.do("start", now=T0 + 60)
        self.assertEqual(self.do("check", now=T0 + GLUE_S), "Stopwatch, 22 minutes 41 seconds. Glue, 23 minutes 41 seconds.")
        self.assertEqual(self.clock.sent[-1]["text"], "STOPWATCH 22:41  GLUE 23:41")
        self.assertEqual(self.do("check", "glue", now=T0 + GLUE_S), "The glue stopwatch is at 23 minutes 41 seconds.")

    def test_stop_keeps_the_time(self):
        self.do("start", "glue")
        self.assertEqual(self.do("stop", now=T0 + GLUE_S), "Stopped the glue stopwatch at 23 minutes 41 seconds.")
        item, = self.clock.unread.items
        self.assertEqual((item["stopped"], item["text"]), (T0 + GLUE_S, "GLUE 23:41"))
        self.assertEqual((self.clock.sent[-1]["text"], self.clock.sent[-1]["quiet"]), ("GLUE 23:41", stopwatch.SWITCH_S))
        self.assertEqual(self.do("stop", "glue", now=T0 + 9999), "The glue stopwatch already stopped at 23 minutes 41 seconds.")
        self.assertEqual(self.do("check", now=T0 + 9999), "The glue stopwatch stopped at 23 minutes 41 seconds.")

    def test_stop_picks_by_name_and_never_the_wrong_one(self):
        self.do("start", "glue")
        self.do("start", "bread", now=T0 + 60)
        self.assertEqual(self.do("stop", "glue", now=T0 + 120), "Stopped the glue stopwatch at 2 minutes.")
        # BREAD is meant and still running; a stopped GLUE isn't stopped again
        self.assertEqual(self.do("stop", "glue", now=T0 + 180), "The glue stopwatch already stopped at 2 minutes.")
        self.assertFalse(self.clock.unread.items[1].get("stopped"))
        self.assertEqual(self.do("stop", "clue", now=T0 + 180), "Stopped the bread stopwatch at 2 minutes.")  # the one running

    def test_no_guess_between_several(self):
        self.do("start", "glue")
        self.do("start", "bread", now=T0 + 60)
        self.assertEqual(self.do("stop", "clue", now=T0 + 120), "There's no clue stopwatch running.")
        self.assertEqual(self.do("stop", now=T0 + 120), "Stopped the bread stopwatch at 1 minute.")  # no name: the newest

    def test_nothing_there(self):
        self.assertEqual(self.do("stop"), "There's no stopwatch running.")
        self.assertEqual(self.do("check"), "There's no stopwatch running.")
        self.assertEqual(self.do("cancel", "glue"), "There's no glue stopwatch to cancel.")
        with self.assertRaises(ValueError):
            self.do("pause")

    def test_cancel_and_by_id(self):
        self.do("start", "glue")
        self.do("start", "bread", now=T0 + 60)
        glue, bread = self.clock.unread.items
        self.assertEqual(self.do("stop", item_id=glue["id"], now=T0 + 120), "Stopped the glue stopwatch at 2 minutes.")
        self.assertEqual(self.do("cancel", item_id=bread["id"], now=T0 + 120), "Cancelled the bread stopwatch.")
        self.assertEqual(self.do("cancel", now=T0 + 120), "Cancelled the glue stopwatch.")
        self.assertEqual(self.clock.unread.items, [])
        self.assertEqual(self.clock.woken_up, 2)  # no notice to wait out: the screens are woken at once

    def test_cancel_takes_the_running_one_first(self):
        self.do("start", "glue")
        self.do("start", "bread", now=T0 + 60)
        self.do("stop", "bread", now=T0 + 120)  # the newest, but stopped: it goes by itself
        self.assertEqual(self.do("cancel", now=T0 + 180), "Cancelled the glue stopwatch.")
        self.assertEqual([i["name"] for i in self.clock.unread.items], ["BREAD"])

    def test_offline_clock_still_answers(self):
        async def offline(**kw):
            raise ConnectionError("clock not connected")
        self.clock.notify = offline
        with self.assertLogs("glanced.stopwatch", "WARNING"):
            self.assertEqual(self.do("start"), "Started the stopwatch.")
        self.assertEqual(len(self.clock.unread.items), 1)


class Tick(unittest.TestCase):
    def test_minutes_kept_up_stops_after_a_day_and_clears(self):
        with tempfile.TemporaryDirectory() as folder:
            clock = StandInClock(folder)
            clock.unread.items = [sw("GLUE", id="run"), sw("DONE", start=T0, stopped=T0 + GLUE_S, id="done")]
            stopwatch.tick(clock, T0 + 59)
            self.assertEqual(clock.unread.items[0]["text"], "GLUE JUST STARTED")
            stopwatch.tick(clock, T0 + GLUE_S)
            self.assertEqual(clock.unread.items[0]["text"], "GLUE 23 MIN")
            self.assertIn("GLUE 23 MIN", clock.unread.path.read_text())
            self.assertEqual(clock.unread.items[1]["text"], "DONE 23:41")
            stopwatch.tick(clock, T0 + GLUE_S + stopwatch.CLEAR_MINUTES * 60 - 1)  # the stopped one: still listed
            self.assertEqual(len(clock.unread.items), 2)
            stopwatch.tick(clock, T0 + GLUE_S + stopwatch.CLEAR_MINUTES * 60)
            self.assertEqual([i["id"] for i in clock.unread.items], ["run"])
            day = T0 + stopwatch.MAX_HOURS * 3600
            stopwatch.tick(clock, day)
            self.assertEqual((clock.unread.items[0]["stopped"], clock.unread.items[0]["text"]), (day, "GLUE 24:00:00"))
            stopwatch.tick(clock, day + stopwatch.CLEAR_MINUTES * 60)
            self.assertEqual(clock.unread.items, [])

    def test_bridge_down_past_the_day(self):  # stopped at 24:00:00, not 48 hours, then gone
        with tempfile.TemporaryDirectory() as folder:
            clock = StandInClock(folder)
            clock.unread.items = [sw("GLUE", id="run")]
            stopwatch.tick(clock, T0 + 48 * 3600)
            self.assertEqual((clock.unread.items[0]["text"], clock.woken_up), ("GLUE 24:00:00", 1))  # the screens woken
            stopwatch.tick(clock, T0 + 48 * 3600 + 20)
            self.assertEqual(clock.unread.items, [])


class Voice(unittest.TestCase):
    def said(self, text):
        return clockvoice.parse(text, ["shop"])

    def test_commands(self):
        for text, action, name in [
                ("hey glance, start a stopwatch", "start", ""), ("clock, stopwatch", "start", ""),
                ("clock, stopwatch for the glue", "start", "GLUE"), ("clock, start a glue stopwatch", "start", "GLUE"),
                ("clock, Stopwatch, for the glue.", "start", "GLUE"), ("clock, start the stop watch", "start", ""),
                ("clock, start a stopwatch called bread", "start", "BREAD"),
                ("clock, stop the stopwatch", "stop", ""), ("clock, stop stopwatch", "stop", ""),
                ("clock, stop the stop watch", "stop", ""), ("clock, stopwatch stop", "stop", ""),
                ("clock, stop the glue stopwatch", "stop", "GLUE"), ("clock, stop the stopwatch for the bread", "stop", "BREAD"),
                ("clock, how long's the stopwatch", "check", ""), ("clock, how long has the stopwatch been going", "check", ""),
                ("clock, how long has the glue stopwatch been running", "check", "GLUE"),
                ("clock, what's the stopwatch at", "check", ""), ("clock, check the stopwatch", "check", ""),
                ("clock, show me the stopwatch", "check", ""), ("clock, how much time is on the stopwatch", "check", ""),
                ("clock, cancel the stopwatch", "cancel", ""), ("clock, clear the stopwatch", "cancel", ""),
                ("clock, never mind the stopwatch", "cancel", ""), ("clock, reset the glue stopwatch", "cancel", "GLUE")]:
            self.assertEqual(self.said(text), ("/stopwatch", {"action": action, "name": name}, None), text)

    def test_not_a_stopwatch_command(self):
        self.assertIsNone(self.said("clock, set a stopwatch for five minutes"))  # a timer: Haiku
        self.assertEqual(self.said("clock, make a note to buy a stopwatch")[0], "/note")
        self.assertEqual(self.said("clock, note stopwatch batteries")[0], "/note")
        self.assertEqual(self.said("clock, remind me in 20 minutes to buy a stopwatch")[1]["kind"], "timer")
        self.assertIsNone(self.said("clock, stop watching the glue"))
        self.assertIsNone(self.said("clock, stop the timer"))  # unchanged: Haiku's cancel
        self.assertEqual(self.said("clock, show back in 5")[0], "/notify")

    def test_haiku_tool(self):
        tool = next(t for t in brain.tools(["shop"]) if t["name"] == "stopwatch")
        self.assertTrue(tool["strict"])
        self.assertEqual(tool["input_schema"]["properties"]["action"]["enum"], ["start", "check", "stop", "cancel"])
        self.assertEqual(sorted(tool["input_schema"]["required"]), ["action", "clock", "label"])


class Bridge(unittest.TestCase):
    """/voice and /stopwatch through the bridge's own handlers, with a stand-in clock and Haiku stubbed."""

    def run_app(self, steps):
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            with tempfile.TemporaryDirectory() as folder:
                clock = StandInClock(folder)
                async with TestClient(TestServer(glanced.make_app({"shop": clock}))) as client:
                    async def post(path, body):
                        r = await client.post(path, json=body)
                        return r.status, await r.json()
                    await steps(clock, post)
        asyncio.run(run())

    def test_voice_and_panel(self):
        async def steps(clock, post):
            status, r = await post("/voice", {"text": "clock, start a stopwatch for the glue"})
            self.assertEqual((status, r["reply"], r["via"]), (200, "Started the glue stopwatch.", "pattern"))
            item, = clock.unread.items
            clock.unread.items.append({"id": "mail", "text": "ORDER", "source": "mail"})
            status, r = await post("/voice", {"text": "clock, clear notifications"})
            self.assertEqual(r["reply"], "Cleared. The stopwatch keeps running.")
            self.assertEqual([i["id"] for i in clock.unread.items], [item["id"]])
            status, r = await post("/stopwatch", {"action": "stop", "id": item["id"]})
            self.assertEqual(status, 200)
            self.assertTrue(r["say"].startswith("Stopped the glue stopwatch at "), r)
            self.assertTrue(clock.unread.items[0]["stopped"])
            status, r = await post("/stopwatch", {"action": "cancel", "id": item["id"]})
            self.assertEqual((status, r["say"]), (200, "Cancelled the glue stopwatch."))
            status, r = await post("/stopwatch", {"action": "check"})
            self.assertEqual((status, r["error"]), (404, "There's no stopwatch running."))
            status, r = await post("/stopwatch", {"action": "jump"})
            self.assertEqual(status, 400)
        self.run_app(steps)

    def test_haiku_stopwatch_and_cancel(self):
        async def steps(clock, post):
            await post("/stopwatch", {"action": "start", "name": "glue"})
            with mock.patch.object(brain, "understand", mock.AsyncMock(return_value=("tool", "stopwatch", {"action": "check", "label": "GLUE", "clock": ""}))) as haiku:
                status, r = await post("/voice", {"text": "clock, how's my glue doing"})
                self.assertEqual(r["via"], "haiku")
                self.assertTrue(r["reply"].startswith("The glue stopwatch is at "), r)
                self.assertIn("a stopwatch, started", haiku.call_args.args[3])  # listed under Set now
            with mock.patch.object(brain, "understand", mock.AsyncMock(return_value=("tool", "cancel", {"what": "the glue stopwatch", "clock": ""}))):
                status, r = await post("/voice", {"text": "clock, scrap that glue thing"})
                self.assertEqual(r["reply"], "Cancelled the glue stopwatch.")
            self.assertEqual(clock.unread.items, [])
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


def cut_sleeps(module, steps):
    """module's asyncio.sleep cut out (stepper)."""
    return mock.patch.object(module.asyncio, "sleep", stepper(steps))


def cut_naps(steps):
    """The screen loops' nap cut out (stepper): statusring.watch's and forecast.watch's."""
    return mock.patch.object(statusring, "nap", stepper(steps))


class ScreenClock:
    """What statusring.watch and forecast.watch use of glanced's Clock (every screen switched on), recording the
    writes."""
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
    return clock


class OnlyTheStopwatch(unittest.TestCase):
    """While one runs only the stopwatch shows (Greg, 2026-11-27): its arc and minutes, the alerts due now and
    texts; the other screens, the replay, countdowns and the rest wait for its stop."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def test_holding(self):
        clock = StandInClock(self.folder.name)
        self.assertFalse(stopwatch.holding(clock))
        clock.unread.items = [sw("GLUE", stopped=T0 + 60), {"id": "bad", "kind": "stopwatch", "text": "X"}]
        self.assertFalse(stopwatch.holding(clock))  # stopped, or damaged
        clock.unread.items.append(sw("BREAD", id="b"))
        self.assertTrue(stopwatch.holding(clock))

    def test_screen_words(self):
        seconds = (0, 59, 60, GLUE_S, 3599, 3600, 3900, 10 * 3600 - 1)
        words = [stopwatch.screen_words(s) for s in seconds]
        self.assertEqual(words, ["0 MIN", "0 MIN", "1 MIN", "23 MIN", "59 MIN", "1H 00M", "1H 05M", "9H 59M"])
        self.assertTrue(all(len(w) <= 6 for w in words))  # longer scrolls on the clock

    def test_screen_picture_and_bytes(self):
        clock = StandInClock(self.folder.name)
        self.assertEqual(stopwatch.screen(clock, T0), ())
        clock.unread.items = [sw("GLUE", id="a"), sw("BREAD", start=T0 + 600, id="b")]
        self.assertEqual(stopwatch.screen(clock, T0 + 600 + GLUE_S), ("23 MIN",))  # the newest one's
        data = stopwatch.screen_bytes(("23 MIN",))
        self.assertEqual(data[:4], bytes([7, 16, 16, 9]))  # ForecastScene, priority 16, text only, slot 9
        scene = pb.ForecastScene()
        scene.ParseFromString(data[4:])
        self.assertEqual((scene.template, len(scene.values)), (b"23 MIN", 48))

    def test_shows(self):
        clock = StandInClock(self.folder.name)
        clock.screens = type("S", (), {"on": staticmethod(lambda screen: screen != "forecast")})()
        everything = ("status", "schedule", "animation", "screensaver", "claude", "words")
        self.assertEqual([statusring.shows(clock, s) for s in everything + (None,)], [True] * 7)
        clock.unread.items = [sw("GLUE")]
        self.assertEqual([statusring.shows(clock, s) for s in everything + (None,)], [True] + [False] * 5 + [True])
        clock.screens = type("S", (), {"on": staticmethod(lambda screen: False)})()
        self.assertFalse(statusring.shows(clock, "status"))  # switched off stays off

    def test_screens_leave_and_come_back(self):
        clock = ScreenClock()

        def start():
            clock.unread.items.append(sw("GLUE", start=time.time()))

        def stop():
            clock.unread.items[-1]["stopped"] = time.time()

        async def run():
            with cut_naps([None, start, stop]), self.assertRaises(Done):
                await statusring.watch(clock, lambda c, now: ("face",), lambda want: b"FACE", 8, "claude face", "claude")
        asyncio.run(run())
        self.assertEqual(clock.writes, [b"FACE", bytes([33, 0, 0, 8]), b"FACE"])

    def test_minutes_screen(self):
        clock = ScreenClock()

        def start():
            clock.unread.items.append(sw("GLUE", start=time.time() - GLUE_S))

        def stop():
            clock.unread.items[-1]["stopped"] = time.time()

        async def run():
            with cut_naps([None, start, stop]), self.assertRaises(Done):
                await statusring.watch(clock, stopwatch.screen, stopwatch.screen_bytes, stopwatch.SCREEN_SLOT,
                                       "stopwatch screen", None)
        asyncio.run(run())
        delete = bytes([33, 0, 0, 9])
        self.assertEqual([clock.writes[0], clock.writes[2]], [delete, delete])  # a leftover cleared; gone at the stop
        scene = pb.ForecastScene()
        scene.ParseFromString(clock.writes[1][4:])
        self.assertEqual((clock.writes[1][:4], scene.template), (bytes([7, 16, 16, 9]), b"23 MIN"))
        self.assertEqual(len(clock.writes), 3)

    def test_forecast_steps_aside(self):
        clock = ScreenClock([sw("GLUE", start=time.time())])

        def stop():
            clock.unread.items[0]["stopped"] = time.time()

        async def run():
            with mock.patch.object(forecast, "nws_hours", mock.AsyncMock(return_value=[60] * 24)), \
                    cut_naps([None, stop]), self.assertRaises(Done):
                await forecast.watch(clock, {"every_minutes": 0})
        asyncio.run(run())
        self.assertEqual(clock.writes[0], bytes([33, 0, 0, forecast.SLOT]))
        self.assertEqual(clock.writes[1][:4], bytes([forecast.FORECAST, 16, forecast.RING_AND_TEXT, forecast.SLOT]))
        self.assertEqual(len(clock.writes), 2)

    def test_short_quiet_after_a_stopwatch_notice(self):  # the screens wait out its notice, not the usual 45 s
        clock = linked_clock(self.folder.name)

        async def run():
            woken = clock.woken
            await clock.notify(text="GLUE 0:00", quiet=3)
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
                glue = asyncio.create_task(clock.notify(text="GLUE 0:00", quiet=3))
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
                await clock.notify(text="GLUE 0:00", quiet=0.05)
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
        self.assertEqual(stopwatch.quiet_for("STOPWATCH 5:44"), stopwatch.SWITCH_S)  # 8.7 s on the clock
        self.assertAlmostEqual(stopwatch.quiet_for("SANDING THE KITCHEN TABLE 23:41"), 22.2)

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

    def test_screens_change_soon(self):  # a start or stop wakes the screen loops once its notice is done
        clock = linked_clock(self.folder.name)
        clock.screens = type("S", (), {"on": staticmethod(lambda screen: True)})()
        delete = bytes([33, 0, 0, 8])

        def face_writes():
            return [w for w in clock.client.writes if w in (delete, b"FACE")]

        async def written(n):
            for _ in range(200):
                if len(face_writes()) >= n:
                    return
                await asyncio.sleep(0.01)

        async def run():
            face = asyncio.create_task(statusring.watch(clock, lambda c, now: ("face",), lambda want: b"FACE", 8,
                                                        "claude face", "claude"))
            await asyncio.sleep(0.05)  # in its first 20 s nap
            with mock.patch.object(stopwatch, "quiet_for", lambda text: 0.05):
                await stopwatch.command([clock], clock, "start", "glue")
                await written(1)
                self.assertEqual(face_writes(), [delete])  # gone
                await stopwatch.command([clock], clock, "stop", "glue")
                await written(2)
            self.assertEqual(face_writes(), [delete, b"FACE"])  # back
            face.cancel()
        asyncio.run(run())

    def test_replay_waits(self):
        clock = StandInClock(self.folder.name)
        glue = sw("GLUE", start=time.time())
        clock.unread.items = [{"id": "m", "text": "ORDER", "source": "mail"}, glue]

        def stop():
            glue["stopped"] = time.time()

        async def run():  # a pass while it runs shows nothing; the one after the stop shows both
            with cut_sleeps(unread, [None, stop, None, None]), self.assertRaises(Done):
                await unread.replay(clock)
        asyncio.run(run())
        self.assertEqual([kw["text"] for kw in clock.sent], ["ORDER", glue["text"]])

    def test_what_waits(self):
        async def run():
            clock = real_clock(self.folder.name)
            self.assertTrue(await clock.notify(text="PICKUP 10 MIN SAM", waits=True))  # no stopwatch: shown
            clock.unread.items.append(sw("GLUE", start=time.time()))
            self.assertFalse(await clock.notify(text="PICKUP 10 MIN SAM", waits=True))  # a warning: held
            self.assertTrue(await clock.notify(text="PICKUP NOW SAM", waits=True, flash=True))  # due now
            self.assertTrue(await clock.notify(text="GLUE 3:12"))  # unmarked: the stopwatch's own, answers
            self.assertFalse(await clock.alert("mail", keep=True, waits=True, text="ORDER"))
            self.assertEqual(clock.unread.items[-1]["text"], "ORDER")  # listed for after the stop
            self.assertTrue(await clock.alert("text", keep=True, text="{heart} SAM"))  # texts get through
            with self.assertRaises(ValueError):  # bad names still fail, held or not
                await clock.notify(text="X", color="NoSuchColour", waits=True)
            self.assertEqual([(b"NOW" in data, flash) for data, flash in clock.shown],
                             [(False, False), (True, True), (False, False), (False, False)])
        asyncio.run(run())

    def test_countdowns_wait_but_a_staged_timer(self):
        async def run():
            clock = real_clock(self.folder.name)
            now = time.time()
            timer = {"id": "t", "kind": "timer", "text": "TIMER", "ring_due": now + 900, "ring_text": "GLUE SET"}
            clock.unread.items = [timer, sw("GLUE", start=now, id="sw")]
            clock.ring, clock.ring_unknown = (timer["ring_due"], "t"), False  # it was counting down
            await clock.refresh_ring()
            self.assertEqual((clock.writes, clock.ring), ([bytes([glanced.TIMER_STOP, 0, 0, 0])], None))
            staged = {"id": "st", "kind": "stages", "text": "CAPS", "start": now, "stages": [["50V", 600], ["75V", 600]],
                      "ring_due": now + 1200, "ring_text": "CAPS"}
            clock.unread.items.append(staged)
            await clock.refresh_ring()
            self.assertEqual(clock.ring, (staged["ring_due"], "st"))  # its stage changes ring on the clock's own timer
            clock.unread.items.remove(staged)
            clock.unread.items[1]["stopped"] = time.time()  # stopped: the timer comes back
            await clock.refresh_ring()
            self.assertEqual((clock.ring, clock.writes[-1][0]), ((timer["ring_due"], "t"), glanced.TIMER))
        asyncio.run(run())

    def test_pickup_warning_waits_and_now_flashes(self):
        clock = StandInClock(self.folder.name)
        now = time.time()
        pickup = {"id": "p", "kind": "pickup", "name": "SAM", "text": "PICKUP SAM", "due": now + 300, "fired": [],
                  "time": now}
        clock.unread.items = [pickup, sw("GLUE", start=now)]

        def due():
            pickup["due"] = time.time() - 1

        async def run():
            with cut_sleeps(pickups, [None, due]), self.assertRaises(Done):
                await pickups.watch(clock)
        asyncio.run(run())
        self.assertEqual([(kw["text"], kw["flash"], kw["waits"]) for kw in clock.sent],
                         [("PICKUP 10 MIN SAM", False, True), ("PICKUP NOW SAM", True, True)])

    def test_notify_api(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            clock = real_clock(self.folder.name)
            clock.unread.items = [sw("GLUE", start=time.time())]
            async with TestClient(TestServer(glanced.make_app({"shop": clock}))) as client:
                async def post(body):
                    r = await client.post("/notify", json=body)
                    return r.status, await r.json()
                self.assertEqual(await post({"text": "GLANCE-CLOCK", "color": "Darkorange", "priority": "critical"}),
                                 (200, {"ok": True, "held": "a stopwatch is running"}))  # a Claude session waiting
                self.assertEqual(await post({"text": "BACK IN 5", "source": "panel"}), (200, {"ok": True}))
                self.assertEqual(await post({"text": "FIRE", "flash": True}), (200, {"ok": True}))
            self.assertEqual([b"GLANCE" in data for data, _flash in clock.shown], [False, False])
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
