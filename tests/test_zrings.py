"""Firmware 0.14's rings fed from glanced (zrings.py): the agenda, Claude's sessions, how long, the weather, and a
0.9.1 clock left as it was.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import desktop  # noqa: E402
import shopapp  # noqa: E402
import zclock  # noqa: E402
import zrings  # noqa: E402
from test_zclock import FakeFirmware, make_clock  # noqa: E402

NOW = datetime.datetime(2026, 12, 16, 9, 20).timestamp()


class Services:
    def __init__(self, uuids, mtu=247):
        self.uuids, self.mtu = set(uuids), mtu

    def get_characteristic(self, uuid):  # bleak's, with BlueZ's MTU
        return SimpleNamespace(max_write_without_response_size=self.mtu - 3) if uuid in self.uuids else None


class Firmware14(FakeFirmware):
    """FakeFirmware with 0.14's services listed (its writes are recorded like any other)."""

    def __init__(self):
        super().__init__()
        self.services = Services([zrings.AGENDA_CHR, zrings.SESSIONS_CHR, zrings.RINGS_CHR])

    def sent(self, char):
        return [d for c, d in self.writes if c == char]


class FakeCheckins:
    def __init__(self, entries, asked=()):
        self.entries, self.asked = entries, list(asked)


class Gating(unittest.TestCase):
    def test_rings_service_means_014(self):
        self.assertTrue(zrings.has_rings(Firmware14()))
        self.assertFalse(zrings.has_rings(SimpleNamespace(services=Services([zrings.AGENDA_CHR]))))
        self.assertFalse(zrings.has_rings(FakeFirmware()))  # no services at all

    def test_claude_tags_only_before_014(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = make_clock(tmp)
            clock.claude_items = [{"id": "claude:x", "kind": "claude", "text": "ERNIE ?", "time": 0}]
            self.assertEqual([i["id"] for i in clock.listed(NOW)], ["claude:x"])
            clock.own_rings = True
            self.assertEqual(clock.listed(NOW), [])


class Labels(unittest.TestCase):
    def test_label_and_first_word(self):
        self.assertEqual(zrings.label("Médication!"), "MEDICA")
        self.assertEqual(zrings.first_word("  - Jones - upright piano"), "JONES")
        self.assertEqual(zrings.first_word("☎"), "")

    def test_session_names(self):
        self.assertEqual(zrings.name_of("Ernie: Glance SWD probe"), "ERNIE")
        self.assertEqual(zrings.name_of("★ Chief: Tuesday Dec 15"), "CHIEF")
        self.assertEqual(zrings.name_of("", "/home/me/glance-clock"), "GLANCE-C")
        self.assertEqual(zrings.name_of("", ""), "CLAUDE")


class AgendaEntries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)

    def entries(self):
        return zrings.agenda_entries(self.clock, NOW)

    def test_kinds_order_and_labels(self):
        self.clock.unread.items = [
            {"id": "p1", "kind": "pickup", "due": NOW + 1800, "name": "SAM"},
            {"id": "p2", "kind": "pickup", "due": NOW - 60, "done": True},       # rang already
            {"id": "t1", "kind": "timer", "due": NOW + 600},                     # on the firmware's countdown
            {"id": "t2", "kind": "timer", "due": NOW + 900},
            {"id": "s1", "kind": "stop", "due": NOW + 7200},
            {"id": "d1", "kind": "dropoff", "due": NOW + 13 * 3600},             # past the 12 hours
            {"id": "m1", "kind": "mail", "text": "MAIL"},                         # not a time
        ]
        self.clock.ring = (NOW + 600, "t1")
        self.clock.events = [("u1", NOW + 3600, "Jones - upright", NOW + 5400),
                             ("u2", NOW - 7200, "Gone", NOW - 3600),            # ended
                             ("u3", NOW - 600, "lunch call", NOW + 1200)]       # on now: still shown
        got = [(k, int(s - NOW), m, kind, text) for k, s, m, kind, text in self.entries()]
        self.assertEqual(got, [
            ("cal:u3|%d" % int(NOW - 600), -600, 30, "calendar", "LUNCH"),
            ("item:t2", 900, 0, "timer", "TIMER"),
            ("item:p1", 1800, 0, "pickup", "PICKUP"),
            ("cal:u1|%d" % int(NOW + 3600), 3600, 30, "calendar", "JONES"),
            ("item:s1", 7200, 0, "stop", "STOP"),
        ])

    def test_checkins_today_and_tomorrow_not_asked(self):
        meds = {"name": "MEDS", "times": [(9, 0), (13, 0)], "clocks": ["ztest"]}
        other = {"name": "WATER", "times": [(10, 0)], "clocks": ["house"]}
        self.clock.checkins = FakeCheckins([meds, other], asked=["2026-12-16 13:00 MEDS"])
        got = [(k, datetime.datetime.fromtimestamp(s).strftime("%d %H:%M"), kind, text)
               for k, s, _m, kind, text in self.entries()]
        # 9:00 today has passed, 13:00 was already asked (it's on the unread list), 9:00 tomorrow is past the 12 hours
        self.assertEqual(got, [])
        self.clock.checkins = FakeCheckins([{**meds, "times": [(13, 0), (20, 30)]}])
        got = [(k, datetime.datetime.fromtimestamp(s).strftime("%d %H:%M"), kind, text)
               for k, s, _m, kind, text in self.entries()]
        self.assertEqual(got, [("checkin:2026-12-16 13:00 MEDS", "16 13:00", "checkin", "MEDS"),
                               ("checkin:2026-12-16 20:30 MEDS", "16 20:30", "checkin", "MEDS")])

    def test_at_most_sixteen(self):
        self.clock.unread.items = [{"id": f"t{i}", "kind": "timer", "due": NOW + 60 * (i + 1)} for i in range(20)]
        got = self.entries()
        self.assertEqual(len(got), zrings.MAX_ENTRIES)
        self.assertEqual(got[0][0], "item:t0")


class AgendaWrites(unittest.TestCase):
    def test_bytes(self):
        data = zrings.agenda_bytes(7, NOW, 30, "pickup", "PICKUP")
        self.assertEqual(data[:2], bytes([1, 7]))
        self.assertEqual(struct.unpack_from("<IH", data, 2), (int(NOW), 30))
        self.assertEqual(tuple(data[8:11]), zrings.KINDS["pickup"][0])
        self.assertEqual(tuple(data[11:14]), (0xFF, 10, 0xFF))  # a silent label at 10 minutes; glanced rings it
        self.assertEqual(zrings.agenda_bytes(7, NOW, 0, "timer", "TIMER")[12], 0)  # the countdown's own pulse only
        self.assertEqual(data[14:], b"PICKUP")

    def test_changes_only_and_stable_ids(self):
        writes = []

        async def write(char, data):
            writes.append(data)

        agenda = zrings.Agenda()
        a = ("item:a", NOW + 60, 0, "timer", "TIMER")
        b = ("item:b", NOW + 120, 0, "pickup", "PICKUP")
        asyncio.run(agenda.sync(write, agenda.wanted([a, b])))
        self.assertEqual([(w[0], w[1]) for w in writes], [(1, 1), (1, 2)])
        writes.clear()
        asyncio.run(agenda.sync(write, agenda.wanted([a, b])))
        self.assertEqual(writes, [])  # nothing changed: nothing sent
        c = ("item:c", NOW + 90, 0, "stop", "STOP")
        asyncio.run(agenda.sync(write, agenda.wanted([a, c])))
        self.assertEqual(writes, [bytes([2, 2]), zrings.agenda_bytes(3, *c[1:])])  # b's id isn't reused at once
        writes.clear()
        asyncio.run(agenda.sync(write, agenda.wanted([("item:a", NOW + 300, 0, "timer", "TIMER"), c])))
        self.assertEqual([(w[0], w[1]) for w in writes], [(1, 1)])  # a moved: rewritten under its own id
        writes.clear()
        agenda.reset()  # a new link: all of it again
        asyncio.run(agenda.sync(write, agenda.wanted([a, c])))
        self.assertEqual(sorted(w[1] for w in writes), [1, 3])

    def test_one_refused_doesnt_hold_up_the_rest(self):
        writes = []

        async def write(char, data):
            if data[1] == 1:
                raise RuntimeError("refused")
            writes.append(data[1])
        agenda = zrings.Agenda()
        entries = [("item:a", NOW + 60, 0, "timer", "TIMER"), ("item:b", NOW + 120, 0, "pickup", "PICKUP")]
        with self.assertRaises(RuntimeError):
            asyncio.run(agenda.sync(write, agenda.wanted(entries)))
        self.assertEqual((writes, sorted(agenda.sent)), ([2], [2]))  # a is tried again next time

        async def gone(char, data):
            raise ConnectionError("clock not connected")
        with self.assertRaises(ConnectionError):
            asyncio.run(agenda.sync(gone, agenda.wanted(entries)))

    def test_whats_on_now_never_pushes_out_whats_coming(self):
        clock = make_clock(tempfile.mkdtemp())
        clock.events = [(f"long{i}", NOW - 3600 * (i + 2), "Long", NOW + 3600 * 5) for i in range(3)]
        clock.unread.items = [{"id": "p1", "kind": "pickup", "due": NOW + 600}]
        got = [k for k, *_ in zrings.agenda_entries(clock, NOW)]
        self.assertEqual(got[-1], "item:p1")  # soonest first, as sent
        with mock.patch.object(zrings, "MAX_ENTRIES", 2):
            got = [k for k, *_ in zrings.agenda_entries(clock, NOW)]
        self.assertEqual(got, [f"cal:long0|{int(NOW - 7200)}", "item:p1"])  # the latest begun fills the room left


class SessionLights(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in sorted(self.tmp.rglob("*"), reverse=True) if p.is_file()])
        (self.tmp / "app" / "a" / "b").mkdir(parents=True)
        (self.tmp / "hooks").mkdir()
        self.now = time.time()
        self.sessions = zrings.Sessions(str(self.tmp / "app" / "*" / "*" / "local_*.json"), self.tmp / "hooks")

    def app(self, sid, cli, title, status=None, stopped=0, focused=0, archived=False, spawned=False):
        d = {"sessionId": sid, "cliSessionId": cli, "title": title, "isArchived": archived,
             "lastTurnEdgeAt": int(stopped * 1000), "lastFocusedAt": int(focused * 1000)}
        if status:
            d.update(postTurnSummary={"status_category": status}, postTurnSummaryFor="u1", lastAssistantUuid="u1")
        if spawned:
            d["spawnedFrom"] = {"sessionId": "local_parent"}
        (self.tmp / "app" / "a" / "b" / f"{sid}.json").write_text(json.dumps(d))

    def hook(self, cli, state, since, transcript_age=None, cwd="/home/me/x"):
        transcript = ""
        if transcript_age is not None:
            t = self.tmp / f"{cli}.jsonl"
            t.write_text("{}")
            os.utime(t, (self.now - transcript_age, self.now - transcript_age))
            transcript = str(t)
        (self.tmp / "hooks" / cli).write_text(f"{int(since)} {state}\n{cwd}\n{transcript}\n\n")

    def test_the_keypad_rules(self):
        self.app("local_1", "c1", "Ernie: build", status="blocked", stopped=self.now - 60)          # waiting
        self.app("local_2", "c2", "Chief: day", status="blocked", stopped=self.now - 600,
                 focused=self.now - 30)                                                          # looked at
        self.app("local_3", "c3", "Poindexter: look", status="done", stopped=self.now - 300)        # done, unseen
        self.app("local_4", "c4", "Old: one", status="done", stopped=self.now - 3 * 3600)          # done too long ago
        self.app("local_5", "c5", "Helper: x", status="done", stopped=self.now - 60, spawned=True)  # reports to its parent
        self.app("local_6", "c6", "Gone: x", status="blocked", stopped=self.now - 60, archived=True)
        self.app("local_7", "c7", "Busy: x")
        self.hook("c7", "running", self.now - 900, transcript_age=20)                              # working
        self.hook("c8", "error", self.now - 100, transcript_age=100, cwd="/home/me/minichord")  # died, no app file
        self.hook("c6", "waiting", self.now - 50, transcript_age=50)                               # archived: left off
        self.assertEqual(self.sessions.lights(self.now), [
            (zrings.ERROR, "MINICHOR"), (zrings.WAITING, "ERNIE"), (zrings.WAITING_SEEN, "CHIEF"),
            (zrings.RUNNING, "BUSY"), (zrings.DONE, "POINDEXT")])

    def test_prompt_answered_and_quiet_running(self):
        self.app("local_1", "c1", "Ernie: build")
        self.hook("c1", "waiting", self.now - 60, transcript_age=10)  # answered: the transcript moved on
        self.assertEqual(self.sessions.lights(self.now), [(zrings.RUNNING, "ERNIE")])
        self.hook("c1", "running", self.now - 3600, transcript_age=zrings.QUIET_RUNNING + 5)
        self.assertEqual(self.sessions.lights(self.now), [])  # stopped without its Stop hook

    def test_bytes(self):
        self.assertEqual(zrings.lights_bytes([(2, "ERNIE"), (1, "A LONGER NAME")]),
                         b"\x01\x02\x02\x05ERNIE\x01\x08A LONGER")
        self.assertEqual(zrings.lights_bytes([]), b"\x01\x00")


class Weather(unittest.TestCase):
    def test_hours_under_the_hour_hand(self):
        now = datetime.datetime(2026, 12, 16, 14, 40).timestamp()
        base = datetime.datetime(2026, 12, 16, 14, 0).timestamp()
        hours = [(base - 3600, 50, 0), (base, 10, 0), (base + 3600, 95, 0), (base + 2 * 3600, 60, 80),
                 (base + 11 * 3600, 60, 0), (base + 12 * 3600, 30, 0), (base + 3 * 3600, None, 0)]
        leds = zrings.weather_ring(hours, now)
        dim = lambda c: tuple(round(x * zrings.LEVEL) for x in c)  # noqa: E731
        self.assertEqual(leds[8:12], [dim((0, 40, 255))] * 4)       # 2 o'clock: 10 F, cold blue
        self.assertEqual(leds[12:16], [dim((255, 30, 0))] * 4)      # 3 o'clock: hot
        self.assertEqual(leds[16:20], [dim((0, 255, 60)), (0, 0, 0)] * 2)  # 4 o'clock: 60 F and rain, dotted
        self.assertEqual(leds[4:8], [dim((0, 255, 60))] * 4)        # 1 o'clock (11 hours on): 60 F
        self.assertEqual(leds[20:24], [(0, 0, 0)] * 4)              # 5 o'clock: no temperature
        self.assertEqual(sum(1 for c in leds if c != (0, 0, 0)), 14)  # 1 PM before and 2 AM after left out

    def test_temp_color(self):
        self.assertEqual(zrings.temp_color(-20), (0, 40, 255))
        self.assertEqual(zrings.temp_color(120), (255, 30, 0))
        self.assertEqual(zrings.temp_color(50), (0, 228, 158))  # half way from 40's to 60's
        self.assertEqual(zrings.temp_color(75), (255, 130, 0))  # warm stops at amber: yellow shows green here

    def test_paint_bytes(self):
        data = zrings.paint_bytes(2, [(1, 2, 3)] * 48)
        self.assertEqual((len(data), data[:3], data[3:6]), (147, bytes([1, 2, 1]), bytes([1, 2, 3])))

    def test_nws_hours(self):
        periods = [{"startTime": "2026-12-16T14:00:00-05:00", "temperature": 40, "temperatureUnit": "F",
                    "probabilityOfPrecipitation": {"value": 20}},
                   {"startTime": "2026-12-16T15:00:00-05:00", "temperature": 10, "temperatureUnit": "C",
                    "probabilityOfPrecipitation": {"value": None}},
                   {"startTime": "bad"}]

        async def nws_periods(http, cfg):
            return periods
        with mock.patch.object(zrings.forecast, "nws_periods", nws_periods):
            got = asyncio.run(zrings.fetch_hours(None, {"source": "nws"}))
        start = datetime.datetime.fromisoformat("2026-12-16T14:00:00-05:00").timestamp()
        self.assertEqual(got, [(start, 40, 20), (start + 3600, 50.0, None)])


class FeedSteps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.fw = self.clock.client = Firmware14()
        self.clock.own_rings = self.clock.ready = True
        self.lights = [(zrings.WAITING, "ERNIE")]
        self.feed = zrings.Feed(self.clock, sessions=SimpleNamespace(lights=lambda now: list(self.lights)))

    def test_first_link_sends_everything_then_changes_only(self):
        self.clock.unread.items = [{"id": "p1", "kind": "pickup", "due": time.time() + 1800}]  # on_link reads the real clock
        asyncio.run(self.feed.on_link())
        self.assertEqual(self.fw.sent(zrings.AGENDA_CHR)[0], bytes([2, 0]))  # what a bridge restart left is cleared
        self.assertEqual(len(self.fw.sent(zrings.AGENDA_CHR)), 2)
        self.assertEqual(self.fw.sent(zrings.SESSIONS_CHR), [b"\x01\x01\x02\x05ERNIE"])
        self.assertEqual(self.fw.sent(zrings.RINGS_CHR), [struct.pack("<BI", 2, 0)])  # how long: none
        self.fw.writes.clear()
        now = time.time()
        asyncio.run(self.feed.step(now))
        self.assertEqual(self.fw.writes, [])
        self.lights.append((zrings.RUNNING, "CHIEF"))
        asyncio.run(self.feed.step(now + 5))
        self.assertEqual(len(self.fw.sent(zrings.SESSIONS_CHR)), 1)
        asyncio.run(self.feed.step(now + 5 + zrings.LIGHTS_RESEND_S))  # the same, again before the clock lets them go
        self.assertEqual(len(self.fw.sent(zrings.SESSIONS_CHR)), 2)
        self.assertEqual(self.feed.json()["lights"], [[2, "ERNIE"], [1, "CHIEF"]])

    def test_clock_in_start(self):
        at = lambda h, m, day=16: int(datetime.datetime(2026, 12, day, h, m).timestamp())  # noqa: E731
        now = at(9, 20) + 40
        start = zrings.clock_in_start
        self.assertEqual(start({"clocked_in": True, "since": "8:50 am", "minutes": 31}, now), at(8, 50))
        self.assertEqual(start({"clocked_in": True, "since": "12:05 pm", "minutes": 0}, at(12, 5) + 50), at(12, 5))
        self.assertEqual(start({"clocked_in": True, "since": "11:30 pm", "minutes": 590}, now), at(23, 30, 15))
        self.assertEqual(start({"clocked_in": True, "since": "", "minutes": 30}, now), at(8, 50))  # rough
        self.assertEqual(start({"clocked_in": True, "since": "13:70 pm", "minutes": 30}, now), at(8, 50))
        self.assertEqual(start({"clocked_in": True, "since": "9:50 am", "minutes": 30}, now), at(8, 50))  # zone off
        self.assertEqual(start({"clocked_in": False, "since": "", "minutes": 0}, now), 0)
        self.assertEqual(start({"ok": True}, now), 0)

    def test_how_long_from_a_marker_else_the_clock_in(self):
        now = time.time()
        clocked = datetime.datetime.fromtimestamp(now - 1800).replace(second=0, microsecond=0)
        since = f"{clocked.hour % 12 or 12}:{clocked.minute:02d} {'am' if clocked.hour < 12 else 'pm'}"
        replies = [(200, {"clocked_in": True, "since": since, "minutes": 30})]

        async def call(url, method, path, body=None, timeout=10):
            return replies[-1]
        self.clock.shop_url = "http://shop"
        with mock.patch.object(shopapp, "call", call):
            asyncio.run(self.feed.how_long(now))
            self.assertEqual(self.fw.sent(zrings.RINGS_CHR), [struct.pack("<BI", 2, int(clocked.timestamp()))])
            replies.append((200, {"clocked_in": True, "since": since, "minutes": 33}))  # later: the same start
            asyncio.run(self.feed.how_long(now + zrings.CLOCK_IN_EVERY_S + 30))
            replies.append((502, {}))  # the shop app restarting: kept
            asyncio.run(self.feed.how_long(now + 2 * zrings.CLOCK_IN_EVERY_S))
            self.assertEqual(len(self.fw.sent(zrings.RINGS_CHR)), 1)
            self.clock.unread.items = [{"id": "m1", "kind": "marker", "start": now - 60}]
            asyncio.run(self.feed.how_long(now + 2 * zrings.CLOCK_IN_EVERY_S + 5))
            self.assertEqual(self.fw.sent(zrings.RINGS_CHR)[-1], struct.pack("<BI", 2, int(now - 60)))
            self.clock.unread.items = []
            replies.append((200, {"clocked_in": False, "since": "", "minutes": 0}))
            asyncio.run(self.feed.how_long(now + 3 * zrings.CLOCK_IN_EVERY_S))
            self.assertEqual(self.fw.sent(zrings.RINGS_CHR)[-1], struct.pack("<BI", 2, 0))

    def test_weather_painted_fetched_and_repainted(self):
        base = forecast_hour = zrings.forecast.hour_start(time.time())
        fetched = []

        async def fetch_hours(http, cfg):
            fetched.append(cfg)
            return [(forecast_hour + 3600 * i, 50 + i, 0) for i in range(24)]
        self.clock.forecast_cfg = {"latitude": 1, "longitude": 2}
        now = base + 60
        with mock.patch.object(zrings, "fetch_hours", fetch_hours):
            asyncio.run(self.feed.weather(now, http=object()))
            asyncio.run(self.feed.weather(now + 60, http=object()))
            self.assertEqual((len(fetched), len(self.fw.sent(zrings.RINGS_CHR))), (1, 1))
            asyncio.run(self.feed.weather(now + zrings.PAINT_EVERY_S + 1, http=object()))  # before the clock drops it
            self.assertEqual(len(self.fw.sent(zrings.RINGS_CHR)), 2)
            asyncio.run(self.feed.weather(now + zrings.forecast.REFRESH_S + 1, http=object()))
            self.assertEqual(len(fetched), 2)
        self.assertEqual(self.fw.sent(zrings.RINGS_CHR)[0][:3], bytes([1, 2, 1]))

    def weather_ready(self):
        self.feed.hours = [(zrings.forecast.hour_start(time.time()), 50, 0)]
        self.feed.hours_at = time.time()
        self.clock.forecast_cfg = {"latitude": 1, "longitude": 2}

    def test_a_paint_that_fails_is_tried_again_later(self):
        self.weather_ready()
        writes = []

        async def refuse(char, data, response=True):
            writes.append(data)
            raise RuntimeError("write failed")
        self.fw.write_gatt_char = refuse
        now = time.time()
        with self.assertLogs("glanced.zrings", "WARNING") as logs:
            asyncio.run(self.feed.weather(now))
            asyncio.run(self.feed.weather(now + 5))
            asyncio.run(self.feed.weather(now + zrings.PAINT_RETRY_S + 1))
        self.assertEqual((len(writes), len(logs.output)), (2, 1))  # retried after a minute, logged once

    def test_no_paint_on_a_small_mtu(self):
        self.weather_ready()
        self.fw.services.mtu = 23
        with self.assertLogs("glanced.zrings", "WARNING") as logs:
            asyncio.run(self.feed.weather(time.time()))
            asyncio.run(self.feed.weather(time.time() + 5))
        self.assertEqual((self.fw.writes, len(logs.output)), ([], 1))
        self.assertIn("MTU is 23", logs.output[0])
        self.fw.services.mtu = 247  # BlueZ had it late
        asyncio.run(self.feed.weather(time.time() + 10))
        self.assertEqual(len(self.fw.sent(zrings.RINGS_CHR)), 1)
        self.assertEqual(self.feed.json()["failing"], [])

    def test_a_failed_fetch_is_tried_again_soon(self):
        self.clock.forecast_cfg = {"latitude": 1, "longitude": 2}
        tries = []

        async def fetch_hours(http, cfg):
            tries.append(1)
            raise OSError("no network")
        now = time.time()
        with mock.patch.object(zrings, "fetch_hours", fetch_hours), self.assertLogs("glanced.zrings", "WARNING"):
            asyncio.run(self.feed.weather(now, http=object()))
            asyncio.run(self.feed.weather(now + 60, http=object()))
            asyncio.run(self.feed.weather(now + zrings.FORECAST_RETRY_S + 1, http=object()))
        self.assertEqual(len(tries), 2)

    def test_odd_data_in_one_part_leaves_the_others(self):
        self.feed.hours = [(zrings.forecast.hour_start(time.time()), "warm", 0)]
        self.feed.hours_at = time.time()
        self.clock.forecast_cfg = {"latitude": 1, "longitude": 2}
        with self.assertLogs("glanced.zrings", "WARNING"):
            asyncio.run(self.feed.step(time.time()))
        self.assertEqual(len(self.fw.sent(zrings.SESSIONS_CHR)), 1)
        self.assertEqual(self.feed.json()["failing"], ["weather ring"])

    def test_no_forecast_section_paints_nothing(self):
        asyncio.run(self.feed.weather(time.time()))
        self.assertEqual(self.fw.writes, [])


class Watcher(unittest.TestCase):
    """ZClock.rings_loop on a stand-in clock: 0.14 gets the feeds, sent again after a new link; 0.9.1 nothing."""

    def run_loop(self, clock, steps):
        async def go():
            task = asyncio.create_task(clock.rings_loop())
            for _ in range(steps):
                await asyncio.sleep(0.03)
            task.cancel()
        with mock.patch.object(zrings, "STEP_S", 0.01), \
                mock.patch.object(zrings.Sessions, "lights", lambda self, now=None: [(zrings.RUNNING, "ERNIE")]):
            asyncio.run(go())

    def test_014_and_a_new_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = make_clock(tmp)
            clock.client = fw = Firmware14()
            clock.ready = clock.own_rings = True
            self.run_loop(clock, 2)
            self.assertEqual(fw.sent(zrings.AGENDA_CHR), [bytes([2, 0])])
            self.assertEqual(fw.sent(zrings.SESSIONS_CHR), [b"\x01\x01\x01\x05ERNIE"])
            clock.client = fw2 = Firmware14()  # the link dropped and came back
            self.run_loop(clock, 2)
            self.assertEqual(fw2.sent(zrings.SESSIONS_CHR), [b"\x01\x01\x01\x05ERNIE"])
            self.assertEqual(clock.panel_json()["feeds"]["lights"], [[1, "ERNIE"]])

    def test_091_gets_none_of_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = make_clock(tmp)
            clock.ready = True
            self.run_loop(clock, 2)
            self.assertEqual(clock.client.writes, [])
            self.assertIsNone(clock.panel_json()["feeds"])


class Brightness(unittest.TestCase):
    def test_config_values(self):
        b = zclock.brightness_byte
        self.assertEqual([b("x", v) for v in ("max", "auto", 0, 128, 254, None)], [254, 255, 0, 128, 254, None])
        with self.assertLogs("glanced.zclock", "WARNING"):
            self.assertEqual([b("x", v) for v in (255, -1, True, "bright", 1.5)], [None] * 5)

    def test_sent_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = make_clock(tmp)
            asyncio.run(clock.send_brightness())
            self.assertEqual(clock.client.writes, [])  # left to the clock
            clock.brightness = 254
            asyncio.run(clock.send_brightness())
            self.assertEqual(clock.client.writes, [(zclock.MSG_CHR, bytes([5, 254]))])


class Battery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready = self.clock.own_rings = True
        self.notes = []
        p = mock.patch.object(desktop, "note", self.notes.append)
        p.start()
        self.addCleanup(p.stop)

    def test_no_alert_of_ours_on_014(self):
        asyncio.run(self.clock.power_changed("battery"))
        self.assertEqual((self.clock.unread.items, self.clock.client.texts()), ([], []))
        self.assertEqual(self.clock.power, "battery")
        asyncio.run(self.clock.power_changed("usb"))
        self.assertEqual(len(self.notes), 2)
        self.assertEqual(self.clock.client.texts(), [])

    def test_one_kept_from_before_the_flash_goes(self):
        self.clock.unread.items = [{"id": "x", "source": zclock.POWER_SOURCE, "text": zclock.POWER_TEXT, "time": 0}]
        asyncio.run(self.clock.power_changed("charging"))
        self.assertEqual(self.clock.unread.items, [])


if __name__ == "__main__":
    unittest.main()
