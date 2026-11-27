"""Stopwatch: counts up, shows its minutes and an arc, survives a clear-all, stops and clears itself.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import brain  # noqa: E402
import clockvoice  # noqa: E402
import glanced  # noqa: E402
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

    async def notify(self, **kw):
        self.sent.append(kw)

    async def alert(self, source, keep=False, flash=False, **kw):
        self.sent.append(kw)

    async def refresh_ring(self):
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

    def test_on_the_status_ring(self):
        clock = type("C", (), {})()
        clock.unread = type("U", (), {"items": [sw("GLUE")]})()
        segs = statusring.picture(clock, T0 + 15 * 60)
        self.assertEqual(statusring.ring_of(segs[0]), 0)  # the item itself, still first: it pulses
        arc = [s for s in segs if statusring.ring_of(s) == 1]
        self.assertEqual(arc, [statusring.segment(8, 12, "Google26", 1)])
        self.assertEqual(arc[0] >> 16, pb.Color.Value("Google26"))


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
                                               "sound": "NoneSound", "priority": "critical"})
        self.assertTrue(self.clock.unread.path.exists())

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
        self.assertEqual(self.clock.sent[-1]["text"], "GLUE 23:41")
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
            self.assertEqual(clock.unread.items[0]["text"], "GLUE 24:00:00")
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


if __name__ == "__main__":
    unittest.main()
