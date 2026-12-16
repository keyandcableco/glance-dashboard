"""Mute: alerts go out without sound (GET/POST /mute, the /sound-switch page). The bridge does it, since the
clock's own permanentMute doesn't silence it (bench, 2026-12-01).

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import glanced  # noqa: E402


def clock_in(folder, name="stand-in-test"):
    """glanced's own Clock, its mute kept in folder and its notices recorded instead of sent."""
    clock = glanced.Clock(name, "00:00:00:00:00:00")
    clock.mute_path = Path(folder) / f"mute-{name}.json"
    clock.muted = clock.load_muted()
    clock.unread.path, clock.unread.items = Path(folder) / "unread.json", []
    clock.sent = []

    async def show(data, flash=False, quiet=None):
        clock.sent.append(bytes(data))
    clock.show = show
    return clock


class Mute(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def run_app(self, clock, steps, framers=()):
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            async with TestClient(TestServer(glanced.make_app({clock.name: clock}, framers=framers))) as client:
                await steps(client)
        asyncio.run(run())

    def test_notice_without_sound_when_muted(self):
        clock = clock_in(self.folder.name)
        loud = clock.notice(text="ORDER", sound="Bells")
        silent = clock.notice(text="ORDER", sound="NoneSound")
        self.assertNotEqual(loud, silent)
        clock.set_muted(True)
        self.assertEqual(clock.notice(text="ORDER", sound="Bells"), silent)
        self.assertEqual(clock.notice(text="ORDER"), silent)  # the default sound too
        with self.assertRaises(ValueError):  # a bad name still fails, muted or not
            clock.notice(text="ORDER", sound="Kazoo")
        clock.set_muted(False)
        self.assertEqual(clock.notice(text="ORDER", sound="Bells"), loud)

    def test_kept_across_restarts(self):
        clock = clock_in(self.folder.name)
        self.assertFalse(clock.muted)
        clock.set_muted(True)
        self.assertTrue(clock_in(self.folder.name).muted)
        clock.set_muted(False)
        self.assertFalse(clock_in(self.folder.name).muted)
        Path(clock.mute_path).write_text("not json")
        self.assertFalse(clock_in(self.folder.name).muted)  # a damaged file: sound on

    def test_api(self):
        clock = clock_in(self.folder.name)  # never connected: mute doesn't need the clock

        async def steps(client):
            r = await client.get("/mute")
            self.assertEqual((r.status, await r.json()), (200, {"mute": False}))
            r = await client.post("/mute", json={"mute": True})
            self.assertEqual((r.status, await r.json()), (200, {"mute": True}))
            for bad in ("false", 1, None, "yes"):
                r = await client.post("/mute", json={"mute": bad})
                self.assertEqual(r.status, 400, bad)
            self.assertTrue(clock.muted)
            r = await client.post("/notify", json={"text": "ORDER", "sound": "Bells"})
            self.assertEqual(r.status, 200)
            self.assertEqual(clock.sent[-1], clock.notice(text="ORDER", sound="NoneSound"))
            r = await client.post("/mute", json={"mute": False})
            self.assertEqual((await r.json())["mute"], False)
        self.run_app(clock, steps)

    def test_unsaveable(self):
        clock = clock_in(self.folder.name)
        clock.mute_path = Path(self.folder.name) / "gone" / "mute.json"

        async def steps(client):
            r = await client.post("/mute", json={"mute": True})
            self.assertEqual(r.status, 500)
            self.assertFalse(clock.muted)  # not saved, not changed
        self.run_app(clock, steps)

    def test_sound_switch_page(self):
        async def steps(client):
            r = await client.get("/sound-switch")
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers["Content-Security-Policy"], "frame-ancestors 'self'")   # none set: its own page only
            text = await r.text()
            self.assertIn('path = "/mute"', text)
            self.assertIn("mute: !now", text)
            self.assertIn('"/volume"', text)  # our firmware's clock: a volume slider beside it
        self.run_app(clock_in(self.folder.name), steps)

    def test_sound_switch_framed_by_config(self):
        async def steps(client):
            r = await client.get("/sound-switch")
            self.assertEqual(r.headers["Content-Security-Policy"],
                             "frame-ancestors 'self' https://dashboard.example.net:8450 http://10.0.0.5")
        with self.assertLogs("glanced", "WARNING") as said:
            self.run_app(clock_in(self.folder.name), steps,
                         ["https://dashboard.example.net:8450", "http://10.0.0.5", "https://x.net; script-src *", "*", 5])
        self.assertEqual(len(said.output), 3)   # the three that aren't origins, left out

    def test_framed_by_shapes(self):
        self.assertEqual(glanced.framed_by("https://dash.example.net:8450"), "'self' https://dash.example.net:8450")
        self.assertEqual(glanced.framed_by([]), "'self'")
        self.assertEqual(glanced.framed_by(None), "'self'")
        with self.assertLogs("glanced", "WARNING"):
            self.assertEqual(glanced.framed_by(5), "'self'")
        with self.assertLogs("glanced", "WARNING"):
            self.assertEqual(glanced.framed_by(True), "'self'")


if __name__ == "__main__":
    unittest.main()
