"""zclock.py, glanced's driver for a clock on our own firmware: what goes on the clock from the unread list,
what a press of its button does, passing alerts, mute, and the countdown, against a stand-in for the
firmware's Bluetooth services.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import os
import struct
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import zclock  # noqa: E402


class FakeFirmware:
    """The firmware's messages and timers services as app 0.8.2 has them (messages.c, timers.c)."""

    def __init__(self):
        self.msgs = []            # [(id, rgb, sound, text)], oldest first, at most 4
        self.last, self.answered_at = 0, None
        self.timer = None         # seconds asked for, or None
        self.writes = []
        self.is_connected = True

    async def write_gatt_char(self, char, data, response=True):
        data = bytes(data)
        self.writes.append((char, data))
        if char == zclock.MSG_CHR:
            if data[0] == 1:
                self.msgs = [m for m in self.msgs if m[0] != data[1]]
                if len(self.msgs) == 4:
                    self.msgs.pop(0)
                self.msgs.append((data[1], tuple(data[2:5]), data[5], data[6:].decode()))
            elif data[0] == 2:
                self.msgs = [] if data[1] == 0 else [m for m in self.msgs if m[0] != data[1]]
        elif char == zclock.TIMERS_CHR:
            self.timer = struct.unpack("<I", data[1:5])[0] if data[0] == 1 else None

    async def read_gatt_char(self, char):
        assert char == zclock.MSG_CHR
        ids = [m[0] for m in self.msgs] + [0] * 4
        ago = 0xFFFFFFFF if not self.last else int(time.time() - self.answered_at)
        return bytes([len(self.msgs), *ids[:4], self.last]) + struct.pack("<I", ago)

    def press(self, index=0):
        """The side button on message `index` (0 = oldest)."""
        mid = self.msgs.pop(index)[0]
        self.last, self.answered_at = mid, time.time() - 1
        return mid

    def texts(self):
        return [m[3] for m in self.msgs]


def make_clock(tmp):
    clock = zclock.ZClock("ztest", "00:00:00:00:00:00")
    clock.unread.path = Path(tmp) / "unread-ztest.json"
    clock.unread.items = []
    clock.mute_path = Path(tmp) / "mute-ztest.json"
    clock.muted = False
    clock.client = FakeFirmware()
    return clock


class Helpers(unittest.TestCase):
    def test_colours_at_full_strength(self):
        self.assertEqual(zclock.rgb("Lime"), (0, 255, 0))
        self.assertEqual(zclock.rgb("Maroon"), (255, 0, 0))
        self.assertEqual(zclock.rgb("Google7"), (255, 255, 255))

    def test_sounds(self):
        self.assertEqual(zclock.sound_number("NoneSound"), zclock.NO_SOUND)
        self.assertEqual(zclock.sound_number("Waves"), 0)
        self.assertEqual(zclock.sound_number("radar"), 4)
        with self.assertRaises(ValueError):
            zclock.sound_number("Kazoo")

    def test_plain_text(self):
        self.assertEqual(zclock.plain_text("{heart} SAM  é {bell}"), "<3 SAM e")
        self.assertEqual(len(zclock.plain_text("x" * 300)), 120)

    def test_held_by_a_running_script_only(self):
        addr = "F6:E0:EB:4A:DC:85"
        with tempfile.TemporaryDirectory() as run, mock.patch.dict("os.environ", {"XDG_RUNTIME_DIR": run}):
            self.assertFalse(zclock.held(addr))
            (Path(run) / "glance-hold-F6E0EB4ADC85.999999999").touch()   # a script that's gone
            (Path(run) / "glance-hold-F6E0EB4ADC85.1").touch()           # not a script's pid
            (Path(run) / ("glance-hold-AABBCCDDEEFF.%d" % os.getpid())).touch()   # another clock
            self.assertFalse(zclock.held(addr))
            mine = Path(run) / ("glance-hold-F6E0EB4ADC85.%d" % os.getpid())
            mine.touch()
            self.assertTrue(zclock.held(addr))
            self.assertFalse(zclock.held(addr, now=time.time() + zclock.HOLD_FRESH_S + 1))  # not kept fresh

    def test_wanted(self):
        now = time.time()
        items = [{"id": "a", "text": "MAIL", "time": now - 50},
                 {"id": "b", "text": "PICKUP", "kind": "pickup", "due": now + 600, "time": now - 40},
                 {"id": "c", "text": "MEDS", "kind": "checkin", "time": now - 100},
                 {"id": "d", "text": "TEXT", "time": now - 10},
                 {"id": "e", "text": "OLD", "time": now - 900},
                 {"id": "f", "text": "", "time": now}]
        self.assertEqual([i["id"] for i in zclock.wanted(items, now)], ["c", "d", "a"])
        items[1]["due"] = now - 1
        self.assertIn("b", [i["id"] for i in zclock.wanted(items, now)])


class Driver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = make_clock(self.tmp.name)
        self.fw = self.clock.client
        self.acts = []

        async def act(clock, item, action):
            self.acts.append((item["id"], action))
            clock.unread.clear(item["id"])
            return "ok"
        self.clock.act = act

    def tearDown(self):
        self.tmp.cleanup()

    def run_(self, coro):
        return asyncio.run(coro)

    def test_items_go_on_and_come_off(self):
        now = time.time()
        self.clock.unread.items = [{"id": "m1", "text": "{bell} ORDER", "color": "Red", "time": now}]
        self.run_(self.clock.sync())
        self.assertEqual(self.fw.texts(), ["ORDER"])
        self.assertEqual(self.fw.msgs[0][1], (255, 0, 0))
        self.assertEqual(self.fw.msgs[0][2], zclock.NO_SOUND)  # quietly: the source's alert brings the sound
        self.clock.unread.items = []
        self.run_(self.clock.sync())
        self.assertEqual(self.fw.texts(), [])

    def test_repeat_brings_the_item_to_the_front(self):
        now = time.time()
        self.clock.quiet_hours = (0, 0)
        checkin = {"id": "c1", "text": "{bell} MEDS", "kind": "checkin", "checkin": "meds|8", "due": now,
                   "name": "MEDS", "time": now, "color": "SkyBlue"}
        self.clock.unread.items = [checkin, {"id": "t1", "text": "TEXT", "time": now - 5}]
        self.run_(self.clock.sync())
        self.run_(self.clock.notify(text="MEDS NOW", color="SkyBlue", sound="Shine"))
        self.assertEqual(self.fw.texts(), ["TEXT", "MEDS"])       # no second copy; the check-in is newest
        self.assertEqual(self.fw.msgs[-1][2], zclock.sound_number("Shine"))
        self.fw.press(1)
        self.run_(self.clock.sync())
        self.assertEqual(self.acts, [("c1", "took")])
        pickup = {"id": "p1", "text": "PICKUP SAM", "kind": "pickup", "name": "SAM", "due": now - 1, "done": True,
                  "time": now - 999}
        self.clock.unread.items.append(pickup)                  # due, not yet synced: put up by its repeat
        self.run_(self.clock.notify(text="PICKUP NOW SAM", sound="Radar"))
        self.assertEqual(self.fw.texts(), ["TEXT", "PICKUP SAM"])
        self.run_(self.clock.notify(text="PICKUP NOW JO", sound="Radar"))  # someone else's: a passing alert
        self.assertEqual(self.fw.texts()[-1], "PICKUP NOW JO")

    def test_quiet_hours(self):
        self.clock.quiet_hours = (23, 4)
        at = time.mktime((2026, 12, 15, 23, 30, 0, 0, 0, -1))
        self.assertTrue(self.clock.hushed(at))
        self.assertTrue(self.clock.hushed(at + 4 * 3600))      # 3:30
        self.assertFalse(self.clock.hushed(at + 5 * 3600))     # 4:30
        self.clock.quiet_hours = (13, 15)
        self.assertTrue(self.clock.hushed(at - 9.5 * 3600))    # 14:00
        self.assertFalse(self.clock.hushed(at - 8 * 3600))     # 15:30

    def test_press_on_a_checkin_takes_it(self):
        now = time.time()
        self.clock.unread.items = [{"id": "c1", "text": "MEDS", "kind": "checkin", "checkin": "meds|8", "due": now,
                                    "name": "Meds", "time": now}]
        self.run_(self.clock.sync())
        self.fw.press()
        self.run_(self.clock.sync())
        self.assertEqual(self.acts, [("c1", "took")])
        self.assertEqual(self.fw.texts(), [])

    def test_press_on_a_text_clears_it(self):
        now = time.time()
        self.clock.unread.items = [{"id": "t1", "text": "{heart} SAM", "source": "text", "time": now}]
        self.run_(self.clock.sync())
        self.fw.press()
        self.run_(self.clock.sync())
        self.assertEqual(self.acts, [("t1", "clear")])

    def test_press_with_no_button_hides_until_it_changes(self):
        now = time.time()
        item = {"id": "p1", "text": "PICKUP SAM", "kind": "pickup", "due": now - 5, "time": now}
        self.clock.unread.items = [item]
        self.run_(self.clock.sync())
        self.fw.press()
        self.run_(self.clock.sync())
        self.assertEqual(self.acts, [])                 # a pickup not yet rung: Picked up isn't offered
        self.assertEqual(self.fw.texts(), [])
        self.run_(self.clock.sync())
        self.assertEqual(self.fw.texts(), [])           # stays hidden
        item["done"] = True                             # it rang: back, and now a press picks it up
        self.run_(self.clock.sync())
        self.assertEqual(self.fw.texts(), ["PICKUP SAM"])
        self.fw.press()
        self.run_(self.clock.sync())
        self.assertEqual(self.acts, [("p1", "clear")])

    def test_old_answer_at_link_is_not_acted_on(self):
        self.fw.last, self.fw.answered_at = 7, time.time() - 30
        self.run_(self.clock.start_fresh())
        now = time.time()
        self.clock.unread.items = [{"id": "x", "text": "HELLO", "time": now}]
        self.run_(self.clock.sync())
        self.assertEqual(self.acts, [])
        self.assertEqual(self.fw.texts(), ["HELLO"])

    def test_kept_alert_with_sound_and_muted(self):
        self.clock.quiet_hours = (0, 0)
        self.run_(self.clock.alert("mail", keep=True, text="ORDER {bell}", color="Lime", sound="Radar"))
        self.assertEqual(self.fw.msgs[0][2], 4)
        self.run_(self.clock.sync())
        self.assertEqual(self.fw.texts(), ["ORDER"])     # not sent twice
        self.assertEqual(len([w for w in self.fw.writes if w[1][0] == 1]), 1)
        self.clock.set_muted(True)
        self.run_(self.clock.alert("mail", keep=True, text="PAID", sound="Radar"))
        self.assertEqual(self.fw.msgs[-1][2], zclock.NO_SOUND)
        with self.assertRaises(ValueError):
            self.run_(self.clock.alert("api", keep=True, text="X", color="Plaid"))
        self.assertEqual(len(self.clock.unread.items), 2)  # a bad name stores nothing

    def test_passing_alert_goes_by_itself(self):
        async def go():
            await self.clock.notify(text="{smiley} MEDS DONE", color="Lime", sound="NoneSound")
            self.assertEqual(self.fw.texts(), ["MEDS DONE"])
            await self.clock.sync()
            self.assertEqual(self.fw.texts(), ["MEDS DONE"])
            with mock.patch("time.monotonic", return_value=time.monotonic() + zclock.TRANSIENT_S + 1):
                await self.clock.sync()
            self.assertEqual(self.fw.texts(), [])
        self.run_(go())

    def test_press_on_a_passing_alert_does_nothing(self):
        async def go():
            await self.clock.notify(text="NOTED", sound="NoneSound")
            self.fw.press()
            await self.clock.sync()
        self.run_(go())
        self.assertEqual(self.acts, [])

    def test_press_while_the_link_was_down(self):
        now = time.time()
        self.clock.unread.items = [{"id": "t1", "text": "TEXT", "source": "text", "time": now}]
        self.run_(self.clock.sync())
        self.fw.press()                                  # pressed, then the link dropped before the next look
        self.run_(self.clock.start_fresh())
        self.assertEqual(self.acts, [("t1", "clear")])

    def test_answers_seen_once_without_drift(self):
        now = time.time()
        self.clock.unread.items = [{"id": "t1", "text": "ONE", "time": now}, {"id": "t2", "text": "TWO", "time": now}]
        self.run_(self.clock.sync())
        mid = self.fw.press()
        self.run_(self.clock.sync())
        self.assertEqual(len(self.acts), 1)
        later = time.monotonic() + 7200                 # two hours on: the same answer, its seconds grown alike
        self.fw.answered_at -= 7200
        with mock.patch("time.monotonic", return_value=later):
            self.run_(self.clock.sync())
        self.assertEqual(len(self.acts), 1)
        self.assertEqual(self.clock.answer_seen[0], mid)

    def test_new_answer(self):
        def data(last, ago):
            return bytes([0, 0, 0, 0, 0, last]) + struct.pack("<I", ago)
        c = self.clock
        for mono, last, ago, new in ((100.0, 5, 30, None),          # the first look of a run only takes note
                                     (7300.0, 5, 7231, None),       # the same answer, its seconds grown alike (1 s drift)
                                     (7302.0, 5, 1, 5),             # the same id again: its seconds started over
                                     (7303.0, 6, 0, 6),             # another id
                                     (7304.0, 0, 0xFFFFFFFF, None),  # the clock restarted: no answer
                                     (7305.0, 7, 0, 7)):            # the first press after that
            with mock.patch("time.monotonic", return_value=mono):
                self.assertEqual(c.new_answer(data(last, ago)), new, (mono, last, ago))

    def test_empty_text_writes_nothing(self):
        self.run_(self.clock.alert("api", keep=True, text="{bell}"))
        self.assertEqual([w for w in self.fw.writes if w[1][0] == 1], [])

    def test_countdown(self):
        now = time.time()
        self.clock.unread.items = [{"id": "tm", "text": "TEA", "kind": "timer", "due": now + 300, "time": now}]
        self.run_(self.clock.countdown(now + 300, "tm", "TEA"))
        self.assertTrue(295 <= self.fw.timer <= 300)
        self.clock.unread.items = []
        self.run_(self.clock.refresh_ring())
        self.assertIsNone(self.fw.timer)


class Mirror(unittest.TestCase):
    """A clock that shows a stock clock's list and alerts, and the GTD list."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        owner_list = zclock.unread.Unread("owner")
        owner_list.path = Path(self.tmp.name) / "unread-owner.json"
        owner_list.items = []
        self.owner = types.SimpleNamespace(name="shop", unread=owner_list, muted=False)
        self.clock = zclock.ZClock("mirror", "00:00:00:00:00:00", quiet_hours=(0, 0), owner=self.owner, gtd=True)
        self.clock.mute_path = Path(self.tmp.name) / "mute-mirror.json"
        self.clock.muted = False
        self.clock.client = self.fw = FakeFirmware()
        self.clock.ready = True
        self.acts = []

        async def act(clock, item, action):
            self.acts.append((clock.name, item["id"], action))
            clock.unread.clear(item["id"])
            return "ok"
        self.clock.act = act

    def tearDown(self):
        self.tmp.cleanup()

    def test_owner_list_alerts_and_press(self):
        async def go():
            item = self.owner.unread.add({"text": "{bell} ORDER SAM", "color": "Lime"}, "mail", merge=True)
            self.clock.echo({"text": unread_shown(item), "sound": "Bells", "strict": True})
            await asyncio.sleep(0)
            await asyncio.gather(*self.clock.tasks)
            self.assertEqual(self.fw.texts(), ["ORDER SAM"])
            self.assertEqual(self.fw.msgs[0][2], zclock.sound_number("Bells"))
            self.owner.muted = True
            self.clock.echo({"text": "BREAK TIME", "sound": "Radar"})
            await asyncio.sleep(0)
            await asyncio.gather(*self.clock.tasks)
            self.assertEqual(self.fw.msgs[-1][2:], (zclock.NO_SOUND, "BREAK TIME"))
            await self.clock.sync()
            self.fw.press(0)
            await self.clock.sync()
        asyncio.run(go())
        self.assertEqual([(clock, action) for clock, _, action in self.acts], [("shop", "clear")])  # acted on the owner's list
        self.assertEqual(self.owner.unread.items, [])

    def test_gtd_item_in_turn_and_hidden_on_press(self):
        self.clock.gtd_titles = ["File the sales tax", "Order the marker"]
        t = 1000 * zclock.GTD_TURN_S
        with mock.patch("time.time", return_value=t):
            asyncio.run(self.clock.sync())
            self.assertEqual(self.fw.texts(), ["TO DO: File the sales tax"])
            self.fw.press()
            asyncio.run(self.clock.sync())
            self.assertEqual(self.acts, [])
            asyncio.run(self.clock.sync())
            self.assertEqual(self.fw.texts(), [])            # hidden while its turn lasts
        with mock.patch("time.time", return_value=t + zclock.GTD_TURN_S):
            asyncio.run(self.clock.sync())
            self.assertEqual(self.fw.texts(), ["TO DO: Order the marker"])

    def test_gtd_today(self):
        day = {"day": time.strftime("%Y-%m-%d"), "sections": [
            {"key": "attention", "items": [{"title": "A", "done_at": None}, {"title": "B", "done_at": "x"}]},
            {"key": "cleanup", "items": [{"title": "C"}]}, {"key": "quick", "items": [{"title": "D"}]}]}
        script = Path(self.tmp.name) / "gtd"
        script.write_text("#!/bin/sh\ncat <<'EOF'\n" + __import__("json").dumps(day) + "\nEOF\n")
        script.chmod(0o755)
        with mock.patch.object(zclock, "GTD", script):
            self.assertEqual(asyncio.run(zclock.gtd_today()), ["A", "D"])


def unread_shown(item):
    return zclock.unread.shown(item)


if __name__ == "__main__":
    unittest.main()
