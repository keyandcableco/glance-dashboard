"""Laptop pop-ups (desktop.py): what each item's pop-up says and offers, one pop-up per item that closes when the
item leaves the clock, the buttons doing what the panel's do (glanced's act), the sources putting them up, texts
never coming back from them, and all of it on a private D-Bus with a stand-in notification server.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import contextlib
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dbus_fast import Message, MessageFlag, MessageType  # noqa: E402
from dbus_fast.aio import MessageBus  # noqa: E402

import calwatch  # noqa: E402
import checkins  # noqa: E402
import desktop  # noqa: E402
import glanced  # noqa: E402
import marker  # noqa: E402
import nudges  # noqa: E402
import pickups  # noqa: E402
import shopapp  # noqa: E402
import textwatch  # noqa: E402
import unread  # noqa: E402

T0 = datetime.datetime(2026, 11, 29, 15, 20, 0).timestamp()
OWNER = ":1.41"  # the notification server's unique bus name
RUN = f"this-boot|{OWNER}|123"  # its run: boot, bus name, pid (Desk.identify)


def own_log(folder):
    """A time log of the test's own in folder, never the bridge's (marker.py)."""
    return mock.patch.object(marker, "book", marker.TimeLog(Path(folder) / "timelog.json"))


class StandInClock:
    """What desktop.py, the sources and the bridge's act use of glanced's Clock, recording the notices."""
    def __init__(self, folder, name="shop"):
        self.name = name
        self.unread = unread.Unread("stand-in-test")
        self.unread.path = Path(folder) / f"unread-{name}.json"
        self.unread.items = []
        self.nudges = nudges.Settings("stand-in-test", None)
        self.nudges.path = Path(folder) / f"nudges-{name}.json"
        self.sent = []
        self.woken_up = self.rings = 0

    async def notify(self, **kw):
        self.sent.append(kw.get("text"))
        return True

    async def alert(self, source, keep=False, flash=False, **kw):
        if keep:
            self.unread.add({k: v for k, v in kw.items() if k != "strict"}, source, merge=True)
        self.sent.append(kw.get("text"))
        return True

    def wake(self):
        self.woken_up += 1

    async def refresh_ring(self):
        self.rings += 1

    async def countdown(self, due, owner, text):
        pass


class FakeBus:
    """What Desk uses of dbus_fast's MessageBus: method calls, answered as a notification server would."""
    def __init__(self):
        self.connected = True
        self.calls = []
        self.last_id = 100
        self.error = None
        self.hung = None  # an asyncio.Event: Notify isn't answered until it's set

    async def call(self, msg):
        self.calls.append(msg)
        if self.error:
            return types.SimpleNamespace(message_type=MessageType.ERROR, error_name=self.error, body=["refused"])
        body = []
        if msg.member == "Notify":
            if self.hung:
                await self.hung.wait()
            if not msg.body[1]:
                self.last_id += 1
            body = [msg.body[1] or self.last_id]
        elif msg.member == "GetConnectionUnixProcessID":
            body = [456]
        return types.SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=body)

    def sent(self, member):
        return [m.body for m in self.calls if m.member == member]

    def disconnect(self):
        self.connected = False


def ready_desk(clocks, folder):
    desk = desktop.Desk(clocks, path=Path(folder) / "desktop.json")
    desk.bus = FakeBus()
    desk.server_changed(OWNER, RUN)
    return desk


async def settle(desk):
    while desk.tasks:
        await asyncio.gather(*list(desk.tasks))


def signal(member, *body, sender=OWNER, interface=desktop.SERVER):
    return types.SimpleNamespace(message_type=MessageType.SIGNAL, member=member, sender=sender, interface=interface,
                                 body=list(body))


def mail(clock, text="{bell} ORDER"):
    return clock.unread.add({"text": text}, "mail")


def due_item(clock, kind, name, due, **more):
    item = clock.unread.add({"text": f"{kind.upper()} {name}"}, kind)
    item.update(kind=kind, name=name, due=due, **more)
    return item


class Words(unittest.TestCase):
    def test_pickup(self):
        p = {"kind": "pickup", "name": "Bob - Juno", "due": T0}
        self.assertEqual(desktop.describe(p, T0 - 600), ("Pickup: Bob - Juno", "At 3:20, in 10 min", []))
        p["done"] = True  # its time came: Picked up only now, since a clear before it cancels it in the shop app
        self.assertEqual(desktop.describe(p, T0 + 5), ("Pickup: Bob - Juno", "Now (3:20)", [("clear", "Picked up")]))
        self.assertEqual(desktop.describe(p, T0 + 20 * 60)[1], "Due at 3:20, 20 min ago")

    def test_dropoff_checkin_stop(self):
        d = {"kind": "dropoff", "name": "Sam - Rhodes", "due": T0}
        self.assertEqual(desktop.describe(d, T0 - 3600), ("Drop-off: Sam - Rhodes", "At 3:20, in 1 h", [("arrived", "Arrived")]))
        c = {"kind": "checkin", "name": "MEDS", "say": "TAKE YOUR MEDS", "due": T0, "done": True, "checkin": "MEDS|x"}
        self.assertEqual(desktop.describe(c, T0), ("TAKE YOUR MEDS", "Now (3:20)", [("took", "Took it"), ("skip", "Skip")]))
        self.assertEqual(desktop.describe({**c, "say": ""}, T0)[0], "MEDS")
        s = {"kind": "stop", "name": "", "due": T0}
        self.assertEqual(desktop.describe(s, T0 - 900), ("Hard stop", "At 3:20, in 15 min", [("cancel", "Cancel")]))
        self.assertEqual(desktop.describe({**s, "done": True}, T0)[2], [("clear", "Done")])

    def test_timers(self):
        t = {"kind": "timer", "name": "TEA", "due": T0}
        self.assertEqual(desktop.describe(t, T0 - 600), ("Timer: TEA", "Rings at 3:20, in 10 min", [("cancel", "Cancel")]))
        t["done"] = True
        self.assertEqual(desktop.describe(t, T0 + 180), ("Timer: TEA", "Rang at 3:20, 3 min ago", [("clear", "Done")]))
        staged = desktop.describe({"kind": "stages", "name": "CAPS", "due": T0, "done": True}, T0)
        self.assertEqual((staged[0], staged[2]), ("Staged timer: CAPS", [("clear", "Done")]))

    def test_marker(self):
        w = {"kind": "marker", "name": "JUNO BURN-IN", "start": T0}
        self.assertEqual(desktop.describe(w, T0 + 60), ("Started: JUNO BURN-IN", "Since 3:20", [("done", "Done")]))
        self.assertEqual(desktop.describe({**w, "name": ""}, T0 + 60)[0], "Started")
        self.assertIsNone(desktop.describe({**w, "start": None}, T0 + 100))  # a damaged one

    def test_calendar(self):
        e = {"source": "calendar", "text": "{clock} Dentist 3:20", "cal": f"abc|{int(T0)}", "title": "Dentist"}
        self.assertEqual(desktop.describe(e, T0 - 900), ("Dentist", "Starts at 3:20, in 15 min", [("clear", "Dismiss")]))
        self.assertEqual(desktop.describe(e, T0 + 10)[1], "Starting now (3:20)")
        self.assertEqual(desktop.describe(e, T0 + 600)[1], "Started at 3:20")
        del e["title"]  # one put up before titles were kept
        self.assertEqual(desktop.describe(e, T0)[0], "Dentist 3:20")

    def test_mail_and_followups(self):
        m = {"source": "mail", "text": "{bell} ORDER #12 BOB", "time": T0, "count": 3}
        self.assertEqual(desktop.describe(m, T0), ("ORDER #12 BOB (3)", "Shop mail, 3:20", [("clear", "Dismiss")]))
        f = {"source": shopapp.SOURCE, "text": "{phone} FOLLOW UP JUNO: SAM", "time": T0}
        self.assertEqual(desktop.describe(f, T0)[:2], ("FOLLOW UP JUNO: SAM", "Shop app follow-up, 3:20"))

    def test_not_here(self):  # texts pop up from the browser; answers to what was said or done don't pop up
        for item in ({"source": "text", "text": "{heart} PAT"}, {"source": "voice", "text": "{sun} NOTED"},
                     {"source": "api", "text": "CLAUDE"}, {"source": "checkin", "text": "{smiley} MEDS DONE"}):
            self.assertIsNone(desktop.describe(item, T0), item)

    def test_words(self):
        self.assertEqual(desktop.plain("{bell} ORDER  {heart}x"), "ORDER x")
        self.assertEqual([desktop.span(s) for s in (10, 600, 3600, 3900)], ["1 min", "10 min", "1 h", "1 h 5 min"])

    def test_snooze_until(self):
        now = datetime.datetime(2026, 11, 29, 9, 0)
        self.assertEqual(nudges.snooze_until(0, now), 0)
        self.assertEqual(nudges.snooze_until(60, now), now.timestamp() + 3600)
        self.assertEqual(nudges.snooze_until(-1, now), datetime.datetime(2026, 11, 29, 23, 59, 59).timestamp())


class PopUps(unittest.TestCase):
    def run_desk(self, steps, names=("shop",)):
        async def run():
            with tempfile.TemporaryDirectory() as folder:
                clocks = {n: StandInClock(folder, n) for n in names}
                desk = ready_desk(clocks, folder)
                with mock.patch.object(desktop, "desk", desk):
                    await steps(desk, clocks, folder)
        asyncio.run(run())

    def test_one_pop_up_per_item(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            p = due_item(clock, "pickup", "Bob", time.time() + 600)
            desk.show(clock, p)
            await settle(desk)
            p["done"] = True
            desk.show(clock, p, urgent=True)
            await settle(desk)
            first, second = desk.bus.sent("Notify")
            self.assertEqual(first[:4], [desktop.APP, 0, desktop.ICON, "Pickup: Bob"])
            self.assertEqual((first[5], first[7]), ([], 0))  # no button before it's due; up until it's clicked
            self.assertEqual((second[1], second[5]), (101, ["clear", "Picked up"]))  # in place of the first
            self.assertEqual((first[6]["urgency"].value, second[6]["urgency"].value), (1, 2))
            self.assertTrue(all(m.flags & MessageFlag.NO_AUTOSTART for m in desk.bus.calls))
            self.assertEqual(list(desk.shown), [f"item|shop|{p['id']}"])
            self.assertEqual(desk.shown[f"item|shop|{p['id']}"]["server"], RUN)
            self.assertTrue(desktop.ours(101))
            self.assertFalse(desktop.ours(55))
        self.run_desk(steps)

    def test_answers_are_escaped(self):
        async def steps(desk, clocks, folder):
            await desk.notify(desktop.APP, "Off the clock: KEY & CABLE <3.")
            self.assertEqual(desk.bus.sent("Notify")[0][4], "Off the clock: KEY &amp; CABLE &lt;3.")
        self.run_desk(steps)

    def test_a_check_in_is_one_pop_up_on_all_its_clocks(self):
        async def steps(desk, clocks, folder):
            for clock in clocks.values():
                due_item(clock, "checkin", "MEDS", T0, checkin="MEDS|2026-11-29 15:20", done=True)
                desk.show(clock, clock.unread.items[-1], urgent=True)
                await settle(desk)
            self.assertEqual(list(desk.shown), ["checkin|MEDS|2026-11-29 15:20"])
            self.assertEqual(desk.bus.sent("Notify")[1][1], 101)  # the second clock's nag: the same pop-up
            clocks["shop"].unread.items.clear()
            await desk.sync()
            self.assertEqual(desk.bus.sent("CloseNotification"), [])  # still open on the other clock
            clocks["family"].unread.items.clear()
            await desk.sync()
            self.assertEqual(desk.bus.sent("CloseNotification"), [[101]])
        self.run_desk(steps, ("shop", "family"))

    def test_closes_when_its_item_goes_or_changes(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m = mail(clock)
            p = due_item(clock, "pickup", "Bob", time.time() + 600)
            w = clock.unread.add({"text": "GLUE"}, "marker")
            w.update(kind="marker", name="GLUE", start=time.time(), lane=0)
            for item in (m, p, w):
                desk.show(clock, item)
            await settle(desk)
            ids = sorted(e["id"] for e in desk.shown.values())
            await desk.sync()
            self.assertEqual(desk.bus.sent("CloseNotification"), [])  # nothing changed
            clock.unread.clear(m["id"])  # cleared by voice or on the panel
            p["due"] += 600  # "push Bob back ten minutes": its next warning pops up again
            clock.unread.clear(w["id"])  # the marker said done
            await desk.sync()
            self.assertEqual(sorted(b[0] for b in desk.bus.sent("CloseNotification")), ids)
            self.assertEqual(desk.shown, {})
            self.assertEqual(json.loads((Path(folder) / "desktop.json").read_text()), {"shown": {}})
        self.run_desk(steps)

    def test_nudge(self):
        async def steps(desk, clocks, folder):
            desk.nudge(clocks["shop"], "{smiley} BREAK - 1:15 STRAIGHT. STAND, DRINK")
            await settle(desk)
            (sent,) = desk.bus.sent("Notify")
            self.assertEqual((sent[3], sent[5]), ("BREAK - 1:15 STRAIGHT. STAND, DRINK",
                                                  ["snooze", "Snooze 1 h", "today", "Off today"]))
            await desk.sync(time.time() + 60)
            self.assertIn("nudge|shop", desk.shown)
            await desk.sync(time.time() + desktop.NUDGE_MINUTES * 60 + 1)
            self.assertEqual(desk.shown, {})
        self.run_desk(steps)

    def test_missed_with_no_server_goes_up_when_one_comes(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m, gone = mail(clock), mail(clock, "{bell} PAID")
            desk.server_changed(None, None)  # a bridge started at boot: nobody logged in yet
            desk.show(clock, m)
            desk.show(clock, gone)
            desk.nudge(clock, "BREAK")  # stale by then: not kept
            await settle(desk)
            self.assertEqual(desk.bus.calls, [])
            clock.unread.clear(gone["id"])  # dealt with on the panel meanwhile
            desk.server_changed(OWNER, RUN)  # logged in
            await settle(desk)
            (sent,) = desk.bus.sent("Notify")
            self.assertEqual(sent[3], "ORDER")
            self.assertEqual(desk.missed, {})
        self.run_desk(steps)

    def test_no_harm_from_a_refusal_a_hang_or_a_damaged_item(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m = mail(clock)
            desk.bus.error = "org.freedesktop.DBus.Error.ServiceUnknown"
            with self.assertLogs("glanced.desktop", "WARNING"):
                desk.show(clock, m)
                await settle(desk)
            self.assertEqual(desk.shown, {})
            desk.bus.error, desk.bus.hung = None, asyncio.Event()  # a server that stopped answering
            with mock.patch.object(desktop, "CALL_S", 0.05), self.assertLogs("glanced.desktop", "WARNING"):
                desk.show(clock, m)
                await settle(desk)  # the call gave up, so the lock is free again
            desk.bus.hung.set()
            desk.show(clock, m)
            await settle(desk)
            self.assertIn(f"item|shop|{m['id']}", desk.shown)
            with self.assertLogs("glanced.desktop", "WARNING"):  # a damaged item: logged, never raised into its source
                desk.show(clock, {"id": "x", "cal": "no start here", "text": "?"})
        self.run_desk(steps)

    def test_an_item_gone_before_its_turn_doesnt_go_up(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m = mail(clock)
            desk.show(clock, m)
            clock.unread.clear(m["id"])  # cleared before the pop-up's turn came
            await settle(desk)
            self.assertEqual(desk.bus.sent("Notify"), [])
        self.run_desk(steps)

    def test_kept_across_a_bridge_restart_but_not_a_new_server_run(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m = mail(clock)
            desk.show(clock, m)
            await settle(desk)
            path = Path(folder) / "desktop.json"
            again = desktop.Desk(clocks, path=path)  # the bridge restarted
            again.bus = FakeBus()
            again.server_changed(OWNER, RUN)  # the same server run: the pop-up still up is ours, its button still works
            self.assertEqual((again.shown[f"item|shop|{m['id']}"]["id"], again.made), (101, {101}))
            self.assertEqual(again.bus.calls, [])
            other = desktop.Desk(clocks, path=path)
            other.bus = FakeBus()
            # the next boot: the bus names start over, so the same name is another server, and 101 may be another
            # program's pop-up by now; it goes up again as a new one
            other.server_changed(OWNER, f"next-boot|{OWNER}|123")
            self.assertEqual(other.shown, {})
            await settle(other)
            (sent,) = other.bus.sent("Notify")
            self.assertEqual((sent[1], sent[3]), (0, "ORDER"))  # never one in place of a stranger's
            self.assertEqual(other.bus.sent("CloseNotification"), [])
            path.write_text("not json")
            self.assertEqual(desktop.Desk(clocks, path=path).shown, {})
        self.run_desk(steps)

    def test_a_new_server_on_the_bus(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            desk.show(clock, mail(clock))
            await settle(desk)
            desk.on_message(signal("NameOwnerChanged", desktop.SERVER, OWNER, ":1.99", sender=":1.5",
                                   interface="org.freedesktop.DBus"))  # not from the bus itself: ignored
            self.assertEqual(desk.owner, OWNER)
            desk.on_message(signal("NameOwnerChanged", desktop.SERVER, OWNER, "", sender="org.freedesktop.DBus",
                                   interface="org.freedesktop.DBus"))
            self.assertEqual((desk.owner, desk.shown, desk.made), (None, {}, set()))
            desk.on_message(signal("NameOwnerChanged", desktop.SERVER, "", ":1.99", sender="org.freedesktop.DBus",
                                   interface="org.freedesktop.DBus"))
            await settle(desk)
            self.assertEqual((desk.owner, desk.server), (":1.99", f"{desktop.boot_id()}|:1.99|456"))
            self.assertEqual(desk.bus.sent("CloseNotification"), [])  # the old id is left alone
            self.assertEqual(desk.bus.sent("Notify")[-1][1], 0)  # and the pop-up is back, as a new one
        self.run_desk(steps)


class LinkWarning(unittest.TestCase):
    """A clock with no link for LINK_WARN_MINUTES: one pop-up, up until the link is back, then a short note."""
    def run_desk(self, steps, ready=True):
        async def run():
            with tempfile.TemporaryDirectory() as folder:
                clock = StandInClock(folder)
                clock.connected = False
                desk = ready_desk({"shop": clock}, folder) if ready else desktop.Desk({"shop": clock}, path=Path(folder) / "d.json")
                with mock.patch.object(desktop, "desk", desk):
                    await steps(desk, clock, desktop.LinkWatch(clock))
        asyncio.run(run())

    def test_warns_once_after_the_wait_and_closes_when_back(self):
        async def steps(desk, clock, link):
            warn = desktop.LINK_WARN_MINUTES * 60
            link.check(T0)
            link.check(T0 + warn - 1)
            await settle(desk)
            self.assertEqual(desk.bus.sent("Notify"), [])  # not before the wait
            link.check(T0 + warn)
            await settle(desk)
            link.check(T0 + warn + 30)
            await settle(desk)
            (sent,) = desk.bus.sent("Notify")  # once
            self.assertEqual(sent[3], "Shop clock not connected")
            self.assertIn("(15 min)", sent[4])
            self.assertEqual((sent[5], sent[6]["urgency"].value, sent[7]), ([], 2, 0))
            await desk.sync(T0 + warn + 40)
            self.assertEqual(desk.bus.sent("CloseNotification"), [])  # still down: stays up
            clock.connected = True
            await desk.sync(T0 + warn + 50)
            self.assertEqual(desk.bus.sent("CloseNotification"), [[101]])
            link.check(T0 + warn + 60)
            await settle(desk)
            back = desk.bus.sent("Notify")[-1]
            self.assertEqual((back[4], back[7]), ("Shop clock connected again after 16 min.", desktop.BACK_MS))
            link.check(T0 + warn + 90)  # nothing more while it's up
            clock.connected = False  # a new outage starts its own wait
            link.check(T0 + warn + 120)
            link.check(T0 + warn + 150)
            await settle(desk)
            self.assertEqual(len(desk.bus.sent("Notify")), 2)
        self.run_desk(steps)

    def test_a_failed_pop_up_is_tried_again(self):
        async def steps(desk, clock, link):
            warn = desktop.LINK_WARN_MINUTES * 60
            link.check(T0)
            desk.bus.error = "org.freedesktop.DBus.Error.Failed"
            link.check(T0 + warn)
            await settle(desk)
            self.assertEqual(desk.shown, {})
            desk.bus.error = None
            link.check(T0 + warn + 30)
            await settle(desk)
            self.assertEqual(list(desk.shown), ["link|shop"])
            clock.connected = True  # back: the note, since the warning was up
            link.check(T0 + warn + 60)
            await settle(desk)
            self.assertIn("connected again", desk.bus.sent("Notify")[-1][4])
        self.run_desk(steps)

    def test_no_back_note_when_no_warning_went_up(self):
        async def steps(desk, clock, link):
            warn = desktop.LINK_WARN_MINUTES * 60
            link.check(T0)
            desk.bus.error = "org.freedesktop.DBus.Error.Failed"
            link.check(T0 + warn)
            await settle(desk)
            desk.bus.error = None
            clock.connected = True
            link.check(T0 + warn + 30)
            await settle(desk)
            self.assertEqual([b for b in desk.bus.sent("Notify") if "connected again" in b[4]], [])
        self.run_desk(steps)

    def test_a_laptop_sleep_doesnt_count(self):
        async def steps(desk, clock, link):
            link.check(T0, 1000)
            link.check(T0 + 20 * 60, 1030)  # 20 min on the wall clock, 30 s awake
            await settle(desk)
            self.assertEqual(desk.bus.sent("Notify"), [])
            link.check(T0 + 35 * 60, 1000 + desktop.LINK_WARN_MINUTES * 60)
            await settle(desk)
            (sent,) = desk.bus.sent("Notify")
            self.assertIn("(15 min)", sent[4])
        self.run_desk(steps)

    def test_a_short_drop_says_nothing(self):
        async def steps(desk, clock, link):
            link.check(T0)
            clock.connected = True
            link.check(T0 + 60)
            await settle(desk)
            self.assertEqual(desk.bus.sent("Notify"), [])
        self.run_desk(steps)

    def test_closed_by_hand_stays_closed_but_a_new_server_gets_it_again(self):
        async def steps(desk, clock, link):
            warn = desktop.LINK_WARN_MINUTES * 60
            link.check(T0)
            link.check(T0 + warn)
            await settle(desk)
            desk.on_message(signal("NotificationClosed", 101, 2))  # Greg's x
            self.assertEqual(desk.shown, {})
            link.check(T0 + warn + 30)
            await settle(desk)
            self.assertEqual(len(desk.bus.sent("Notify")), 1)
            desk.server_changed(":1.99", "this-boot|:1.99|9")  # a new login: the old pop-ups are gone
            link.check(T0 + warn + 60)
            await settle(desk)
            self.assertEqual(len(desk.bus.sent("Notify")), 2)
            self.assertEqual(list(desk.shown), ["link|shop"])
        self.run_desk(steps)

    def test_no_server_yet_waits_for_one(self):
        async def steps(desk, clock, link):
            warn = desktop.LINK_WARN_MINUTES * 60
            link.check(T0)
            link.check(T0 + warn)  # no bus: nothing, and nothing raised
            desk.bus = FakeBus()
            desk.server_changed(OWNER, RUN)
            link.check(T0 + warn + 30)
            await settle(desk)
            (sent,) = desk.bus.sent("Notify")
            self.assertIn("(16 min)", sent[4])
        self.run_desk(steps, ready=False)

    def test_bridge_without_pop_ups(self):
        async def steps(desk, clock, link):
            with mock.patch.object(desktop, "desk", None):
                link.check(T0)
                link.check(T0 + desktop.LINK_WARN_MINUTES * 60)
                clock.connected = True
                link.check(T0 + desktop.LINK_WARN_MINUTES * 60 + 30)
        self.run_desk(steps)


class Buttons(unittest.TestCase):
    run_desk = PopUps.run_desk

    def test_a_button_does_its_thing_and_says_so(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m = mail(clock)
            desk.show(clock, m)
            await settle(desk)
            asked = []

            async def act(c, item, action):
                asked.append((c, item, action))
                return "Off the clock: ORDER & CO."
            desk.act = act
            desk.on_message(signal("ActionInvoked", 101, "clear", sender=":1.77"))  # not the server: ignored
            desk.on_message(signal("ActionInvoked", 999, "clear"))  # not one of ours
            await settle(desk)
            self.assertEqual(asked, [])
            desk.on_message(signal("ActionInvoked", 101, "clear"))
            await settle(desk)
            self.assertEqual(asked, [(clock, m, "clear")])
            self.assertEqual(desk.shown, {})
            answer = desk.bus.sent("Notify")[-1]
            self.assertEqual((answer[3], answer[4], answer[5], answer[7]),
                             (desktop.APP, "Off the clock: ORDER &amp; CO.", [], desktop.ANSWER_MS))
        self.run_desk(steps)

    def test_its_x_closes_it_on_the_laptop_only(self):
        async def steps(desk, clocks, folder):
            clock = clocks["shop"]
            m = mail(clock)
            desk.show(clock, m)
            await settle(desk)
            desk.on_message(signal("NotificationClosed", 101, 2))
            self.assertEqual(desk.shown, {})
            self.assertIn(m, clock.unread.items)
            desk.show(clock, m)
            await settle(desk)
            self.assertEqual(desk.bus.sent("Notify")[-1][1], 0)  # a new one
        self.run_desk(steps)

    def test_a_nudge_button_and_a_failing_one(self):
        async def steps(desk, clocks, folder):
            desk.nudge(clocks["shop"], "BREAK")
            await settle(desk)
            asked = []

            async def act(c, item, action):
                asked.append((item, action))
                raise RuntimeError("the clock isn't answering")
            desk.act = act
            with self.assertLogs("glanced.desktop", "ERROR"):
                desk.on_message(signal("ActionInvoked", 101, "snooze"))
                await settle(desk)
            self.assertEqual(asked, [(None, "snooze")])
            self.assertEqual(desk.bus.sent("Notify")[-1][4], "That didn't work: the clock isn't answering")
        self.run_desk(steps)


class Act(unittest.TestCase):
    """The bridge's answers to the buttons (glanced.make_app's act): what the panel's buttons do."""
    def run_act(self, steps):
        async def run():
            with tempfile.TemporaryDirectory() as folder, own_log(folder):
                clock = StandInClock(folder)
                desk = types.SimpleNamespace(act=None)
                checks = checkins.Checkins([{"name": "MEDS", "times": ["12:00"]}], {"shop": clock},
                                           path=Path(folder) / "checkins.json")
                glanced.make_app({"shop": clock}, None, checks, desk)
                await steps(clock, desk.act, checks)
        asyncio.run(run())

    def test_clear(self):
        async def steps(clock, act, checks):
            m = mail(clock, "{bell} ORDER #12")
            self.assertEqual(await act(clock, m, "clear"), "Off the clock: ORDER #12.")
            self.assertEqual((clock.unread.items, clock.woken_up, clock.rings), ([], 1, 1))
            self.assertEqual(await act(clock, None, "clear"), "That's already off the clock.")
            with self.assertRaises(ValueError):
                await act(clock, mail(clock), "explode")
        self.run_act(steps)

    def test_cancel(self):
        async def steps(clock, act, checks):
            t = due_item(clock, "timer", "TEA", time.time() + 600)
            t["text"] = "TIMER TEA 3:20"
            self.assertEqual(await act(clock, t, "cancel"), "Cancelled: TIMER TEA 3:20.")
            self.assertEqual((clock.unread.items, clock.rings), ([], 1))  # off the ring too
            p = due_item(clock, "pickup", "Bob", time.time() + 600)
            with self.assertRaises(ValueError):  # a pickup's clear before its time would cancel it in the shop app
                await act(clock, p, "cancel")
            self.assertEqual(clock.unread.items, [p])
        self.run_act(steps)

    def test_arrived(self):
        async def steps(clock, act, checks):
            d = due_item(clock, "dropoff", "Sam", time.time() + 600)
            self.assertEqual(await act(clock, d, "arrived"), "Got it, Sam is in.")
            self.assertEqual(clock.unread.items, [])
            self.assertIn("{in} IN: SAM", clock.sent)
        self.run_act(steps)

    def test_took_it_and_skip(self):
        async def steps(clock, act, checks):
            for action, said in (("took", "Logged the 12:00 meds."), ("skip", "Skipped the 12:00 meds.")):
                c = clock.unread.add({"text": ""}, "checkin")
                c.update(kind="checkin", name="MEDS", checkin=f"MEDS|{action}")
                pickups.schedule(c, datetime.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp())
                self.assertEqual(await act(clock, c, action), said)
                self.assertEqual(clock.unread.items, [])
                self.assertEqual(checks.log[-1]["taken"], action == "took")
        self.run_act(steps)

    def test_done(self):
        async def steps(clock, act, checks):
            w = await marker.start(clock, "GLUE", now=time.time() - 65)
            said = await act(clock, w, "done")
            self.assertTrue(said.startswith("The glue is done: 1 minute"), said)
            self.assertEqual(clock.unread.items, [])
            self.assertEqual(marker.logbook().entries[0]["end"], "done")
            old = await marker.start(clock, "STOPWATCH", now=time.time() - 30)  # a stopwatch's pop-up from before: Stop
            self.assertTrue((await act(clock, old, "stop")).startswith("The stopwatch is done: "))
        self.run_act(steps)

    def test_snooze(self):
        async def steps(clock, act, checks):
            self.assertEqual(await act(clock, None, "snooze"), "Nudges snoozed for an hour.")
            self.assertAlmostEqual(clock.nudges.values["snooze_until"], time.time() + 3600, delta=5)
            self.assertEqual(await act(clock, None, "today"), "Nudges are off for the rest of today.")
            self.assertEqual(datetime.datetime.fromtimestamp(clock.nudges.values["snooze_until"]).time(),
                             datetime.time(23, 59, 59))
        self.run_act(steps)


class Recorder:
    """A Desk standing in for the bridge's: what the sources asked to pop up."""
    def __init__(self):
        self.shown, self.nudges, self.made = [], [], set()

    def show(self, clock, item, urgent=False):
        self.shown.append((item["id"], item.get("kind") or item.get("source"), urgent))

    def nudge(self, clock, text):
        self.nudges.append(text)


class Sources(unittest.TestCase):
    """Each source puts up its pop-up, and only for what comes to Greg, not for what he just said or did."""
    def run_sources(self, steps):
        async def run():
            with tempfile.TemporaryDirectory() as folder:
                recorder = Recorder()
                with mock.patch.object(desktop, "desk", recorder):
                    await steps(StandInClock(folder), recorder, folder)
        asyncio.run(run())

    def test_pickups_warnings_and_due(self):
        async def steps(clock, recorder, folder):
            said = await pickups.add(clock, "Bob", None, "pickup", due=time.time() + 9 * 60)  # just said: no pop-up
            said["fired"] = []  # as if set an hour ago: its 10-minute warning is still to come
            timer = await pickups.add(clock, "TEA", None, "timer", due=time.time() + 1)
            self.assertEqual(recorder.shown, [])
            shop = await pickups.add(clock, "Ann", None, "dropoff", due=time.time() + 3600, news=True)  # the shop app's
            self.assertEqual(recorder.shown, [(shop["id"], "dropoff", False)])
            with mock.patch.object(pickups, "pause", lambda clock, now: 0.2):
                task = asyncio.create_task(pickups.watch(clock))
                try:
                    await asyncio.sleep(1.6)
                finally:
                    task.cancel()
            self.assertIn((said["id"], "pickup", False), recorder.shown)  # its 10-minute warning
            self.assertIn((timer["id"], "timer", True), recorder.shown)  # rang
        self.run_sources(steps)

    def test_marker_start(self):
        async def steps(clock, recorder, folder):
            with own_log(folder):
                said = await marker.command([clock], clock, "start", "glue", now=T0)
                self.assertEqual(said, "Started the glue.")
                self.assertEqual(recorder.shown, [(clock.unread.items[0]["id"], "marker", False)])
                await marker.command([clock], clock, "check", now=T0 + 60)  # an answer: no pop-up
            self.assertEqual(len(recorder.shown), 1)
        self.run_sources(steps)

    def test_nudge(self):
        async def steps(clock, recorder, folder):
            await nudges.say(clock, "{smiley} BREAK", "Steps")
            self.assertEqual(recorder.nudges, ["{smiley} BREAK"])
        self.run_sources(steps)

    def test_kept_alerts(self):
        async def steps(clock, recorder, folder):
            await clock.alert("mail", keep=True, text="{bell} ORDER")
            await clock.alert("mail", keep=True, text="{bell} PAID")
            desktop.show_kept(clock, "mail", "{bell} ORDER")
            desktop.show_kept(clock, "mail", "{bell} GONE")
            self.assertEqual(recorder.shown, [(clock.unread.items[0]["id"], "mail", False)])
        self.run_sources(steps)

    def test_calendar(self):
        async def steps(clock, recorder, folder):
            start = time.time() + 10 * 60
            clock.calendars = types.SimpleNamespace(changed=asyncio.Event(), entries=lambda: [], status={})
            with mock.patch.object(calwatch, "HERE", Path(folder)), \
                    mock.patch.object(calwatch, "read_all", mock.AsyncMock(return_value=[("uid1", start, "Dentist", start + 3600)])):
                task = asyncio.create_task(calwatch.watch(clock))
                try:
                    await asyncio.sleep(0.3)
                finally:
                    task.cancel()
            item, = clock.unread.items
            self.assertEqual(item["title"], "Dentist")
            self.assertEqual(recorder.shown, [(item["id"], "calendar", False)])  # the 15-minute warning
        self.run_sources(steps)


class Texts(unittest.TestCase):
    """The pop-ups can't come back as texts (textwatch.py)."""
    def test_our_app_is_never_a_text(self):
        self.assertIsNone(textwatch.name_for(desktop.APP, "Pat", ["Pat"]))

    def test_closing_our_pop_up_never_clears_a_text(self):
        lines = [
            "method call time=1.0 sender=:1.50 -> destination=org.freedesktop.Notifications serial=7 "
            "path=/org/freedesktop/Notifications; interface=org.freedesktop.Notifications; member=Notify",
            '   string "Google Chrome"', "   uint32 0", '   string ""', '   string "Pat"', '   string "hi"',
            "method return time=1.1 sender=:1.41 -> destination=:1.50 serial=99 reply_serial=7", "   uint32 55",
            "signal time=2.0 sender=:1.41 -> destination=(null destination) serial=100 "
            "path=/org/freedesktop/Notifications; interface=org.freedesktop.Notifications; member=NotificationClosed",
            "   uint32 55", "   uint32 2"]

        async def run(made):
            with tempfile.TemporaryDirectory() as folder:
                clock = StandInClock(folder)
                feed = iter([line.encode() + b"\n" for line in lines])

                async def readline():
                    return next(feed, b"")
                recorder = Recorder()
                recorder.made = made
                with mock.patch.object(desktop, "desk", recorder), mock.patch.object(textwatch, "CLEAR_AFTER", 0):
                    await textwatch.follow(clock, ["Pat"], readline)
                    await asyncio.sleep(0.05)
                return [i["text"] for i in clock.unread.items]
        self.assertEqual(asyncio.run(run(set())), [])  # Chrome's closed: read, off the clock
        self.assertEqual(asyncio.run(run({55})), ["{heart} PAT"])  # an id of ours (a server run ago Chrome's): left alone


CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={folder}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""  # no servicedir: nothing on this bus can start a real notification server on the desktop


class StandInServer:
    """A notification server on the private bus: remembers its pop-ups and what was closed, and can be clicked."""
    def __init__(self, bus):
        self.bus, self.notes, self.closed, self.last = bus, {}, [], 0
        bus.add_message_handler(self.handle)

    def handle(self, msg):
        if msg.message_type != MessageType.METHOD_CALL or msg.interface != desktop.SERVER:
            return None
        if msg.member == "Notify":
            nid = msg.body[1] if msg.body[1] in self.notes else self.last + 1
            self.last = max(self.last, nid)
            self.notes[nid] = msg.body
            return Message.new_method_return(msg, "u", [nid])
        if msg.member == "CloseNotification":
            self.closed.append(msg.body[0])
            self.notes.pop(msg.body[0], None)
            return Message.new_method_return(msg)
        return Message.new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod", msg.member)

    async def click(self, nid, action):
        await self.bus.send(Message.new_signal(desktop.PATH, desktop.SERVER, "ActionInvoked", "us", [nid, action]))


async def until(test, seconds=5):
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


@unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
class OnABus(unittest.TestCase):
    """The pop-ups through a real (private) bus to a stand-in server: no server yet, a server coming, a click, a
    click from someone else, a pop-up closing when its item goes, and a new server not getting the old ids."""
    def test_on_a_private_bus(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "bus.conf"
            config.write_text(CONFIG.format(folder=folder))
            env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
            daemon = subprocess.Popen(["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address=1"],
                                      stdout=subprocess.PIPE, env=env, text=True)
            try:
                address = daemon.stdout.readline().strip()
                asyncio.run(self.scenario(address, folder))
            finally:
                daemon.terminate()
                daemon.wait(5)
                daemon.stdout.close()

    async def scenario(self, address, folder):
        clock = StandInClock(folder)
        desk = desktop.Desk({"shop": clock}, path=Path(folder) / "desktop.json", address=address)
        with mock.patch.object(desktop, "SYNC_S", 0.05), mock.patch.object(desktop, "desk", desk):
            task = asyncio.create_task(desk.run())
            try:
                await until(lambda: desk.bus is not None and desk.bus.connected)
                self.assertIsNone(desk.owner)  # no notification server: nothing goes up yet ...
                desk.show(clock, mail(clock))
                server_bus = await MessageBus(bus_address=address).connect()
                server = StandInServer(server_bus)
                await server_bus.request_name(desktop.SERVER)
                await until(lambda: desk.owner == server_bus.unique_name)
                self.assertEqual(desk.server, f"{desktop.boot_id()}|{server_bus.unique_name}|{os.getpid()}")
                await until(lambda: server.notes)  # ... and once one comes, it does
                self.assertEqual([b[3] for b in server.notes.values()], ["ORDER"])

                d = due_item(clock, "dropoff", "Sam", time.time() + 600)
                desk.show(clock, d)
                await until(lambda: f"item|shop|{d['id']}" in desk.shown)
                nid = desk.shown[f"item|shop|{d['id']}"]["id"]
                body = server.notes[nid]
                self.assertEqual((body[0], body[3], body[5], body[7]), (desktop.APP, "Drop-off: Sam", ["arrived", "Arrived"], 0))
                self.assertTrue(desktop.ours(nid))
                asked = []

                async def act(c, item, action):
                    asked.append((item["id"], action))
                    return "Got it, Sam is in."
                desk.act = act
                rogue = await MessageBus(bus_address=address).connect()  # anyone else on the bus: never delivered
                await rogue.send(Message.new_signal(desktop.PATH, desktop.SERVER, "ActionInvoked", "us", [nid, "arrived"]))
                await asyncio.sleep(0.2)
                self.assertEqual(asked, [])
                await server.click(nid, "arrived")
                await until(lambda: asked)
                self.assertEqual(asked, [(d["id"], "arrived")])
                await until(lambda: any(b[4] == "Got it, Sam is in." and b[7] == desktop.ANSWER_MS for b in server.notes.values()))

                m = mail(clock, "{bell} PAID")
                desk.show(clock, m)
                await until(lambda: f"item|shop|{m['id']}" in desk.shown)
                paid = desk.shown[f"item|shop|{m['id']}"]["id"]
                clock.unread.clear(m["id"])  # cleared on the panel: its pop-up closes
                await until(lambda: paid in server.closed)

                desk.show(clock, mail(clock, "{bell} RESERVATION"))
                await until(lambda: len(desk.shown) == 2)  # ORDER and RESERVATION
                server_bus.disconnect()  # the desktop logged out ...
                await until(lambda: desk.owner is None)
                self.assertEqual(desk.shown, {})
                again_bus = await MessageBus(bus_address=address).connect()  # ... and in again: a new server
                again = StandInServer(again_bus)
                await again_bus.request_name(desktop.SERVER)
                await until(lambda: desk.owner == again_bus.unique_name)
                await until(lambda: len(again.notes) == 2)  # what was up goes up again there,
                self.assertEqual(sorted(b[3] for b in again.notes.values()), ["ORDER", "RESERVATION"])
                self.assertEqual(([b[1] for b in again.notes.values()], again.closed), ([0, 0], []))  # as new ones
                rogue.disconnect()
                again_bus.disconnect()
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


if __name__ == "__main__":
    unittest.main()
