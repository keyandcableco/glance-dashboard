"""Finished timers leave the unread list by themselves; pickups, drop-offs, stops and check-ins stay.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pickups  # noqa: E402
import unread  # noqa: E402

CLEAR_S = pickups.TIMER_CLEAR_MINUTES * 60


def item(kind, due, **extra):
    return {"id": "x", "kind": kind, "due": due, "text": kind.upper(), **extra}


class Finished(unittest.TestCase):
    def test_timer_stays_its_while_then_goes(self):
        rang = 1000.0
        t = item("timer", rang, done=True, done_at=rang)
        self.assertFalse(pickups.finished(t, rang))
        self.assertFalse(pickups.finished(t, rang + CLEAR_S - 1))
        self.assertTrue(pickups.finished(t, rang + CLEAR_S))

    def test_not_before_it_rang(self):  # due a while back but never rang yet (watch hasn't seen it): not done
        self.assertFalse(pickups.finished(item("timer", 1000.0), 1000.0 + 2 * CLEAR_S))

    def test_late_ring_counts_from_the_ring(self):  # the bridge was down at its due time
        t = item("timer", 1000.0, done=True, done_at=5000.0)
        self.assertFalse(pickups.finished(t, 5000.0 + CLEAR_S - 1))
        self.assertTrue(pickups.finished(t, 5000.0 + CLEAR_S))

    def test_rang_before_done_at_was_kept(self):  # 2026-11-06: rang at 8:27, still replayed at 10:53
        self.assertTrue(pickups.finished(item("timer", 1000.0, done=True), 1000.0 + CLEAR_S))

    def test_staged_timer_too(self):
        self.assertTrue(pickups.finished(item("stages", 1000.0, done=True, done_at=1000.0), 1000.0 + CLEAR_S))

    def test_others_stay(self):
        for kind in ("pickup", "dropoff", "stop", "checkin"):
            self.assertFalse(pickups.finished(item(kind, 1000.0, done=True, done_at=1000.0), 1e9), kind)

    def test_ring_sets_done_at_and_reschedule_drops_it(self):
        t = item("timer", 1000.0, fired=[10])
        self.assertEqual(pickups.next_stage(t, pickups.KINDS["timer"], 1003.0)[0], "NOW")
        self.assertEqual(t["done_at"], 1003.0)
        pickups.schedule(t, time.time() + 600)
        self.assertNotIn("done_at", t)
        self.assertNotIn("done", t)


class StandInClock:
    """What pickups.add and pickups.watch use of glanced's Clock, recording the alerts."""
    def __init__(self, folder):
        self.unread = unread.Unread("stand-in-test")
        self.unread.path = Path(folder) / "unread.json"
        self.unread.items = []
        self.sent = []

    async def notify(self, **kw):
        self.sent.append(kw["text"])

    async def countdown(self, due, owner, text):
        pass

    async def refresh_ring(self):
        pass


class Watch(unittest.TestCase):
    def test_short_timer_clears_itself_and_a_pickup_stays(self):
        async def run():
            with tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(pickups, "TIMER_CLEAR_MINUTES", 2 / 60), \
                    mock.patch.object(pickups, "pause", lambda clock, now: 0.2):
                clock = StandInClock(folder)
                timer = await pickups.add(clock, "TEST", None, "timer", due=time.time() + 1)
                pickup = await pickups.add(clock, "BOB", None, "pickup", due=time.time() + 1)
                task = asyncio.create_task(pickups.watch(clock))
                try:
                    await asyncio.sleep(2)  # rung, inside its 2 s while: still listed
                    ids = [i["id"] for i in clock.unread.items]
                    self.assertIn(timer["id"], ids)
                    self.assertTrue(any(s.startswith("TIMER NOW") for s in clock.sent), clock.sent)
                    await asyncio.sleep(2)  # past it: gone, and the pickup stays
                    ids = [i["id"] for i in clock.unread.items]
                    self.assertNotIn(timer["id"], ids)
                    self.assertIn(pickup["id"], ids)
                    self.assertEqual(sum(s.startswith("TIMER NOW") for s in clock.sent), 1)
                finally:
                    task.cancel()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
