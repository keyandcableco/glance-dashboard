"""The link dropped once after each glanced start so the clock keeps reading our time, and a clock that lost
its time caught by its State and fixed by a glanced restart.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import losttime  # noqa: E402
import statusring  # noqa: E402
from glance import pb  # noqa: E402

AT_6PM = datetime.datetime(2026, 11, 24, 18, 0)  # 2026-11-24: quiet hours held the shop clock from about 15:30 to 18:29


def settings(dnd=(True, 23, 4), permanent=False, silent=None):
    s = pb.Settings()
    s.dnd.recurring, s.dnd.fromHour, s.dnd.tillHour = dnd
    s.permanentDND = permanent
    if silent:
        s.silent.recurring, s.silent.fromHour, s.silent.tillHour = silent
    return s


class Quiet(unittest.TestCase):
    def test_hours_past_midnight(self):
        def q(h, m):
            return losttime.quiet(h * 60 + m, 23, 4)
        for h, m in ((23, 0), (2, 0), (3, 59)):
            self.assertTrue(q(h, m), (h, m))
        for h, m in ((4, 0), (22, 59), (18, 0)):
            self.assertFalse(q(h, m), (h, m))

    def test_margin_widens_both_ends(self):
        def q(h, m):
            return losttime.quiet(h * 60 + m, 23, 4, 15)
        self.assertTrue(q(22, 45))
        self.assertFalse(q(22, 44))
        self.assertTrue(q(4, 14))
        self.assertFalse(q(4, 15))

    def test_hours_within_a_day(self):
        def q(h, m):
            return losttime.quiet(h * 60 + m, 1, 6, 15)
        self.assertTrue(q(0, 45))
        self.assertFalse(q(0, 44))
        self.assertTrue(q(6, 14))
        self.assertFalse(q(6, 15))

    def test_same_hours_count_as_quiet_all_day(self):
        self.assertTrue(losttime.quiet(18 * 60, 5, 5, 15))


class Lost(unittest.TestCase):
    def test_flag_outside_the_quiet_hours(self):
        self.assertIn("18:00", losttime.lost(0x0010, settings(), AT_6PM))

    def test_no_flag(self):  # idle, as the shop clock reads after the fix
        self.assertIsNone(losttime.lost(0x6204, settings(), AT_6PM))

    def test_in_or_near_the_quiet_hours(self):  # up to the end of tillHour's hour, and 15 min either side
        for h, m in ((23, 30), (3, 0), (22, 50), (22, 45), (4, 10), (4, 59), (5, 14)):
            self.assertIsNone(losttime.lost(0x0010, settings(), AT_6PM.replace(hour=h, minute=m)), (h, m))
        for h, m in ((22, 44), (5, 15)):
            self.assertIsNotNone(losttime.lost(0x0010, settings(), AT_6PM.replace(hour=h, minute=m)), (h, m))

    def test_same_from_and_till_never_counts(self):  # what the clock makes of 5-5 isn't known
        self.assertIsNone(losttime.lost(0x0010, settings(dnd=(True, 5, 5)), AT_6PM))

    def test_permanent_dnd(self):
        self.assertIsNone(losttime.lost(0x0010, settings(permanent=True), AT_6PM))

    def test_no_quiet_hours_set(self):
        self.assertIsNone(losttime.lost(0x0010, settings(dnd=(False, 23, 4)), AT_6PM))

    def test_silent_hours_count_as_quiet(self):
        self.assertIsNone(losttime.lost(0x0010, settings(silent=(True, 17, 19)), AT_6PM))
        self.assertIsNotNone(losttime.lost(0x0010, settings(silent=(False, 17, 19)), AT_6PM))


class Link:
    """A stand-in BleakClient: linked until disconnect(), which calls on_drop (the clock reading on the reconnect)."""
    def __init__(self, on_drop=None):
        self.is_connected = True
        self.drops = 0
        self.on_drop = on_drop

    async def disconnect(self):
        self.drops += 1
        self.is_connected = False
        if self.on_drop:
            self.on_drop(self)


def reads_on_reconnect(link):
    losttime.time_read()


class StandIn:
    """What losttime and statusring.busy use of glanced's Clock."""
    def __init__(self, bits=0x0010, s=None, on_drop=None):
        self.name = "test"
        self.bits = bits
        self.s = s or settings()
        self.client = Link(on_drop)
        self.unread = types.SimpleNamespace(items=[])
        self.ring = None
        self.last_alert = 0.0
        self.reads = self.settings_reads = 0

    @property
    def connected(self):
        return bool(self.client and self.client.is_connected)

    async def read_state(self):
        self.reads += 1
        return self.bits

    async def read_settings(self):
        self.settings_reads += 1
        return self.s


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_file = Path(folder.name) / "losttime.json"
        for name, value in {"STATE": self.state_file, "CHECK_S": 0.01, "DROP_AFTER_S": 0.05, "READ_WAIT_S": 0.3,
                            "POLL_S": 0.01, "_state": None, "last_read": 0.0, "started": time.monotonic() - 1,
                            "watched": [], "settled": set(), "local_now": lambda: AT_6PM}.items():
            patcher = mock.patch.object(losttime, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.restarts, self.restart_ok, self.reads_at_restart = 0, True, []

    def watch(self, clock, *steps):
        """Run watch() with a stand-in restart; steps are (seconds, check) run in turn while it runs."""
        async def restart():
            self.restarts += 1
            self.reads_at_restart.append(clock.reads)
            return self.restart_ok

        async def go():
            task = asyncio.create_task(losttime.watch(clock, restart=restart))
            try:
                for seconds, check in steps:
                    await asyncio.sleep(seconds)
                    check()
            finally:
                task.cancel()
        asyncio.run(go())

    def after_start(self, clock, *steps, timeout=5):
        """Run after_start() to its end; steps are (seconds, check) run in turn while it runs."""
        async def go():
            task = asyncio.create_task(losttime.after_start(clock))
            try:
                for seconds, check in steps:
                    await asyncio.sleep(seconds)
                    check()
                await asyncio.wait_for(task, timeout)
            finally:
                task.cancel()
        asyncio.run(go())

    def saved(self):
        return json.loads(self.state_file.read_text())


class Watch(Base):
    def setUp(self):
        super().setUp()
        losttime.settled.add("test")  # the drop after this glanced's start is done

    def test_lost_on_two_checks_restarts_once(self):
        clock = StandIn()
        self.watch(clock, (0.3, lambda: None))
        self.assertEqual(self.restarts, 1)
        self.assertEqual(self.reads_at_restart, [2])  # the link's first check skipped, then two in a row
        saved = self.saved()
        self.assertEqual(len(saved["tries"]), 1)
        self.assertNotIn("pending", saved)  # the new glanced drops the link without a marker

    def test_not_lost(self):
        clock = StandIn(bits=0x6204)
        self.watch(clock, (0.2, lambda: None))
        self.assertEqual(self.restarts, 0)
        self.assertGreater(clock.reads, 3)
        self.assertEqual(clock.settings_reads, 0)  # Settings are read only with the flag on

    def test_a_new_link_starts_the_count_again(self):
        clock = StandIn()

        async def read_state():  # every check finds a new link
            clock.client = Link()
            return clock.bits
        clock.read_state = read_state
        self.watch(clock, (0.3, lambda: None))
        self.assertEqual(self.restarts, 0)

    def test_a_failed_read_starts_the_count_again(self):
        clock = StandIn()
        reads = []

        async def read_state():  # lost, then a BLE error, over and over
            reads.append(1)
            if len(reads) % 2 == 0:
                raise OSError("Not connected")
            return clock.bits
        clock.read_state = read_state
        self.watch(clock, (0.3, lambda: None))
        self.assertGreater(len(reads), 6)
        self.assertEqual(self.restarts, 0)

    def test_waits_out_an_alert(self):
        clock = StandIn()
        clock.last_alert = time.time()
        with mock.patch.object(statusring, "QUIET_AFTER_S", 0.3):
            self.watch(clock, (0.2, lambda: self.assertEqual(self.restarts, 0)),
                       (0.3, lambda: self.assertEqual(self.restarts, 1)))

    def test_waits_out_an_alert_on_another_clock(self):  # the restart cuts off every clock
        other = StandIn(bits=0x6204)
        other.last_alert = time.time()
        losttime.watched.append(other)
        with mock.patch.object(statusring, "QUIET_AFTER_S", 0.3):
            self.watch(StandIn(), (0.2, lambda: self.assertEqual(self.restarts, 0)),
                       (0.3, lambda: self.assertEqual(self.restarts, 1)))

    def test_waits_for_the_drop_after_the_start(self):  # a restart before it would bring no drop either
        losttime.settled.discard("test")
        with self.assertLogs("glanced.losttime", "WARNING") as logs:
            self.watch(StandIn(), (0.3, lambda: None))
        self.assertEqual(self.restarts, 0)
        self.assertEqual(sum("still to come" in line for line in logs.output), 1)

    def test_holds_off_an_hour_after_a_fix_and_says_so_once(self):
        self.state_file.write_text(json.dumps({"tries": [time.time() - 3600]}))
        clock = StandIn()
        with self.assertLogs("glanced.losttime", "WARNING") as logs:
            self.watch(clock, (0.3, lambda: None))
        self.assertEqual(self.restarts, 0)
        self.assertEqual(sum("not fixing" in line for line in logs.output), 1)

    def test_three_a_day_at_most(self):
        now = time.time()
        self.state_file.write_text(json.dumps({"tries": [now - 3 * 3600, now - 6 * 3600, now - 9 * 3600]}))
        self.watch(StandIn(), (0.2, lambda: None))
        self.assertEqual(self.restarts, 0)

    def test_a_try_older_than_a_day_no_longer_counts(self):
        now = time.time()
        self.state_file.write_text(json.dumps({"tries": [now - 3 * 3600, now - 6 * 3600, now - 25 * 3600]}))
        self.watch(StandIn(), (0.2, lambda: None))
        self.assertEqual(self.restarts, 1)
        self.assertEqual(len(self.saved()["tries"]), 3)

    def test_a_failed_restart_still_counts(self):
        self.restart_ok = False
        self.watch(StandIn(), (0.3, lambda: None))
        self.assertEqual(self.restarts, 1)
        self.assertEqual(len(self.saved()["tries"]), 1)

    def test_no_restart_when_the_try_cant_be_saved(self):  # else it could restart every few minutes
        with mock.patch.object(losttime, "STATE", self.state_file.parent / "missing" / "losttime.json"):
            self.watch(StandIn(), (0.3, lambda: None))
        self.assertEqual(self.restarts, 0)


class AfterStart(Base):
    def test_drops_once_and_the_clock_reads_the_time(self):
        saved_first = []

        def on_drop(link):
            saved_first.append(len(self.saved()["drops"]["test"]))
            losttime.time_read()  # the clock reads our time on the reconnect
        clock = StandIn(bits=0x6204, on_drop=on_drop)
        with self.assertLogs("glanced.losttime", "INFO") as logs:
            self.after_start(clock)
        self.assertEqual(clock.client.drops, 1)
        self.assertEqual(saved_first, [1])  # saved before the drop
        self.assertIn("test", losttime.settled)
        self.assertTrue(any("read the time again" in line for line in logs.output), logs.output)

    def test_no_drop_when_the_clock_reads_the_time(self):
        clock = StandIn(bits=0x6204)
        self.after_start(clock, (0.02, losttime.time_read))  # inside DROP_AFTER_S of the link
        self.assertEqual(clock.client.drops, 0)
        self.assertIn("test", losttime.settled)
        self.assertFalse(self.state_file.exists())

    def test_waits_for_the_link(self):
        clock = StandIn(bits=0x6204)
        clock.client = None

        def link():
            self.assertFalse(self.state_file.exists())
            clock.client = Link(reads_on_reconnect)
        self.after_start(clock, (0.1, link))
        self.assertEqual(clock.client.drops, 1)

    def test_a_new_link_gets_the_full_wait(self):
        clock = StandIn(bits=0x6204)
        first = clock.client

        def relink():
            first.is_connected = False
            clock.client = Link(reads_on_reconnect)
        with mock.patch.object(losttime, "DROP_AFTER_S", 0.2):
            self.after_start(clock, (0.15, relink), (0.12, lambda: self.assertEqual(clock.client.drops, 0)))
        self.assertEqual((first.drops, clock.client.drops), (0, 1))

    def test_waits_out_an_alert(self):
        clock = StandIn(bits=0x6204, on_drop=reads_on_reconnect)
        clock.last_alert = time.time()
        with mock.patch.object(statusring, "QUIET_AFTER_S", 0.3):
            self.after_start(clock, (0.2, lambda: self.assertEqual(clock.client.drops, 0)))
        self.assertEqual(clock.client.drops, 1)

    def test_waits_out_a_countdown(self):
        clock = StandIn(bits=0x6204, on_drop=reads_on_reconnect)
        clock.ring = [time.time() + 0.3]
        with mock.patch.object(statusring, "QUIET_AROUND_ALARM_S", (0, 0)):
            self.after_start(clock, (0.2, lambda: self.assertEqual(clock.client.drops, 0)))
        self.assertEqual(clock.client.drops, 1)

    def test_three_drops_an_hour_at_most_then_it_waits_its_turn(self):
        self.state_file.write_text(json.dumps({"drops": {"test": [time.time() - 0.1] * 3}}))
        clock = StandIn(bits=0x6204, on_drop=reads_on_reconnect)
        with mock.patch.object(losttime, "HOUR_S", 0.4), self.assertLogs("glanced.losttime", "INFO") as logs:
            self.after_start(clock, (0.2, lambda: self.assertEqual(clock.client.drops, 0)))
        self.assertEqual(clock.client.drops, 1)
        self.assertEqual(sum("waits" in line for line in logs.output), 1)
        self.assertEqual(len(self.saved()["drops"]["test"]), 4)

    def test_eight_a_day_at_most(self):
        now = time.time()
        self.state_file.write_text(json.dumps({"drops": {"test": [now - h * 3600 for h in range(2, 10)]}}))
        clock = StandIn(bits=0x6204)
        with self.assertRaises(asyncio.TimeoutError):
            self.after_start(clock, timeout=0.3)
        self.assertEqual(clock.client.drops, 0)

    def test_a_drop_older_than_a_day_no_longer_counts(self):
        now = time.time()
        old = [now - h * 3600 for h in range(2, 9)] + [now - 25 * 3600]
        self.state_file.write_text(json.dumps({"drops": {"test": old}}))
        clock = StandIn(bits=0x6204, on_drop=reads_on_reconnect)
        self.after_start(clock)
        self.assertEqual(clock.client.drops, 1)
        self.assertEqual(len(self.saved()["drops"]["test"]), 8)

    def test_drops_count_per_clock(self):
        self.state_file.write_text(json.dumps({"drops": {"family": [time.time() - 0.1] * 3}}))
        clock = StandIn(bits=0x6204, on_drop=reads_on_reconnect)
        self.after_start(clock)
        self.assertEqual(clock.client.drops, 1)

    def test_no_drop_when_it_cant_be_saved(self):  # else a glanced that keeps starting again could drop every time
        clock = StandIn(bits=0x6204)
        with mock.patch.object(losttime, "STATE", self.state_file.parent / "missing" / "losttime.json"), \
                self.assertLogs("glanced.losttime", "WARNING") as logs:
            self.after_start(clock)
        self.assertEqual(clock.client.drops, 0)
        self.assertTrue(any("not dropping" in line for line in logs.output), logs.output)

    def test_once_a_start(self):  # supervised() starts a crashed watcher again: no second drop
        clock = StandIn(bits=0x6204)  # never reads the time
        self.after_start(clock)
        self.after_start(clock, timeout=0.5)
        self.assertEqual(clock.client.drops, 1)

    def test_no_read_after_the_drop_is_logged(self):
        clock = StandIn(bits=0x6204)
        with self.assertLogs("glanced.losttime", "WARNING") as logs:
            self.after_start(clock)
        self.assertEqual(clock.client.drops, 1)
        self.assertTrue(any("no time read" in line for line in logs.output), logs.output)

    def test_a_file_from_before_still_loads(self):  # 02a1182's losttime.json had a pending marker, now unused
        now = time.time()
        self.state_file.write_text(json.dumps({"tries": [now - 60], "pending": {"shop": {"at": now, "dropped": False}}}))
        self.assertEqual(losttime.state(), {"tries": [now - 60], "drops": {}})


class Glanced(unittest.TestCase):
    def test_a_time_read_is_noted(self):
        import glanced
        with mock.patch.object(losttime, "last_read", 0.0):
            glanced.on_read(types.SimpleNamespace(uuid=glanced.CTS_CURRENT_TIME))
            self.assertGreater(losttime.last_read, 0)

    def test_read_state(self):
        import glanced

        class Client:
            is_connected = True

            async def read_gatt_char(self, uuid):
                self.uuid = uuid
                return bytearray([4, 98])  # the shop clock idle, 2026-11-25

        async def go():
            clock = glanced.Clock("stand-in-test", "AA:BB:CC:DD:EE:FF")
            clock.client = Client()
            return await clock.read_state(), clock.client.uuid
        self.assertEqual(asyncio.run(go()), (0x6204, losttime.STATE_CHAR))


if __name__ == "__main__":
    unittest.main()
