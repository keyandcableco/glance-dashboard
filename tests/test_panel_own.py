"""The panel on a clock on our firmware: /status gives what that clock really shows (its messages, countdown, quiet
hours, and what the rings play or why they rest), and the panel marks stock's parts so they hide there.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ringwords  # noqa: E402
import zclock  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402

PANEL = Path(__file__).resolve().parent.parent / "panel.html"


class Switches:
    def __init__(self, **state):
        self.state = {"screensaver": True, "words": True, **state}

    def on(self, screen):
        return self.state.get(screen, False)


class PanelJson(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)

    def test_messages_as_on_the_clock(self):
        c = self.clock
        c.shown = {4: ("gtd", zclock.message_bytes(4, (132, 112, 255), 0xFF, "TO DO: CALL DEAN")),
                   7: (None, zclock.message_bytes(7, (255, 69, 0), 0xFF, "CHIEF: LESSONS?")),
                   9: ("x", zclock.message_bytes(9, (0, 255, 0), 0xFF, "NOT LOOKED AT YET"))}
        c.order = [7, 4]
        got = c.panel_json(1000.0)
        self.assertEqual(got["messages"], [{"text": "CHIEF: LESSONS?", "rgb": [255, 69, 0]},
                                           {"text": "TO DO: CALL DEAN", "rgb": [132, 112, 255]}])
        self.assertEqual(got["quiet_hours"], list(zclock.QUIET_HOURS))
        self.assertIsNone(got["ring"])
        self.assertIsNone(got["rings"])

    def test_countdown_and_rings(self):
        c = self.clock
        c.ring = (2000.0, "t1")
        c.rings_playing, c.rings_paused = ("fire", 1020.0), None
        got = c.panel_json(1000.0)
        self.assertEqual(got["ring"], {"due": 2000.0, "id": "t1"})
        self.assertEqual(got["rings"], {"playing": "fire", "until": 1020.0})
        rang = c.panel_json(2500.0)  # the timer ended: it rings on the clock up to 10 minutes
        self.assertEqual(rang["ring"], {"due": 2000.0, "id": "t1"})
        self.assertIsNone(rang["rings"])
        self.assertIsNone(c.panel_json(2000.0 + zclock.RANG_KEPT_S + 1)["ring"])
        c.client.is_connected = False
        self.assertEqual(c.panel_json(1000.0)["rings_paused"], "not linked")
        self.assertIsNone(c.panel_json(1000.0)["rings"])

    def test_status_carries_it(self):
        import glanced
        from aiohttp.test_utils import TestClient, TestServer
        self.clock.shown = {3: ("gtd", zclock.message_bytes(3, (1, 2, 3), 0xFF, "HI"))}
        self.clock.order = [3]

        async def run():
            async with TestClient(TestServer(glanced.make_app({"ztest": self.clock}))) as client:
                return await (await client.get("/status")).json()
        status = asyncio.run(run())
        self.assertEqual(status["kind"], "zephyr")
        self.assertEqual(status["messages"], [{"text": "HI", "rgb": [1, 2, 3]}])
        self.assertIn("rings_paused", status)


class RingsForThePanel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready, self.clock.ring_unknown = True, False
        self.clock.screens = Switches()
        self.clock.message = ringwords.Message("ztest-none")

    def step(self, rings, now):
        with mock.patch("time.monotonic", return_value=now):
            return asyncio.run(rings.step(now))

    def test_playing_and_paused(self):
        rings = zshows.Rings(self.clock)
        noon = time.mktime((2026, 12, 16, 12, 4, 30, 0, 0, -1))  # an even minute: a show's turn
        what = self.step(rings, noon)
        self.assertEqual(what[0], "show")
        self.assertEqual(self.clock.rings_playing, (what[1], noon + zshows.SHOW_S))
        self.assertIsNone(self.clock.rings_paused)
        self.clock.shown[2] = ("c1", b"")
        self.step(rings, noon + 5)
        self.assertEqual(self.clock.rings_paused, "a message")

    def test_switched_off(self):
        self.clock.screens = Switches(screensaver=False, words=False)
        self.step(zshows.Rings(self.clock), time.mktime((2026, 12, 16, 12, 5, 30, 0, 0, -1)))
        self.assertEqual(self.clock.rings_paused, "switched off")


class PanelMarkup(unittest.TestCase):
    def test_stock_only_parts_are_marked(self):
        html = PANEL.read_text()
        for element_id in ("brightness", "night", "dnd", "quietDial", "saveSettings", "anim", "priority", "flash"):
            m = re.search(rf'<[^>]*class="[^"]*\bstockonly\b[^"]*"[^>]*>(?:(?!</section>).)*?id="{element_id}"', html, re.S)
            self.assertIsNotNone(m, element_id)
        self.assertIn("body.own .stockonly, body:not(.own) .ownonly, [hidden] { display: none !important; }", html)
        for key in ("screensaver", "words", "animation", "forecast"):
            self.assertRegex(html, rf"\n  {key}: {{ name: ")


if __name__ == "__main__":
    unittest.main()
