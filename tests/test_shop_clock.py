"""The shop clock by voice: a clock-out with no words says what the shop app's toggle says (where this session's
time went, or that it waits on the Today page), and so does a clock-in; an older shop app's toggle, without "say",
gets the old words. Through the bridge's own /voice, Haiku's tool call stubbed, against a stand-in shop app.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import brain  # noqa: E402
import glanced  # noqa: E402
import shopapp  # noqa: E402
import unread  # noqa: E402

LOGGED = "Clocked out. 1 hour on Pat's Roland Juno-106, on its work log; 15 minutes shop time."
WAITS = "Clocked out. Split the 40 minutes on the Today page."
CLOCK_OUT = ("clock_out", {"done": "", "clock": ""})
CLOCK_IN = ("clock_in", {"clock": ""})


class StandInClock:
    """What /voice uses of glanced's Clock for the shop clock, keeping the alerts' words."""
    def __init__(self):
        self.name = "shop"
        self.unread = unread.Unread("stand-in-test")
        self.unread.items = []
        self.alerts = []

    async def alert(self, source, keep=False, flash=False, **kw):
        self.alerts.append(kw["text"])

    async def refresh_ring(self):
        pass


class StandInShop:
    """The shop app's clock API as the bridge sees it. toggle: what the toggle adds to the clock's state (the shop app
    since 2026-11-30 adds "say" and "logged"), or an HTTP status it fails with. out: POST /api/clock/out's reply, or
    None for a shop app without it (404)."""
    def __init__(self, clocked_in, to_assign=1, toggle=None, out=None):
        self.clocked_in, self.to_assign, self.toggle_with, self.out = clocked_in, to_assign, toggle or {}, out
        self.calls = []

    def state(self):
        return {"ok": True, "clocked_in": self.clocked_in, "since": "9:15" if self.clocked_in else "",
                "minutes": 0, "to_assign": self.to_assign, "job": None}

    async def get_clock(self, request):
        self.calls.append("GET /api/clock")
        return web.json_response(self.state())

    async def toggle(self, request):
        self.calls.append("POST /api/clock/toggle")
        if isinstance(self.toggle_with, int):
            return web.json_response({"error": "broken"}, status=self.toggle_with)
        self.clocked_in = not self.clocked_in
        return web.json_response({**self.state(), **self.toggle_with})

    async def clock_out(self, request):
        self.calls.append(f"POST /api/clock/out {(await request.json())['text']}")
        self.clocked_in = False
        return web.json_response({**self.state(), **self.out})

    def app(self):
        app = web.Application()
        app.router.add_get("/api/clock", self.get_clock)
        app.router.add_post("/api/clock/toggle", self.toggle)
        if self.out is not None:
            app.router.add_post("/api/clock/out", self.clock_out)
        return app


def said(shop, haiku, words="clock, clocking out"):
    """POST /voice to the bridge with Haiku taking it as the tool call haiku: (the reply, the clock's alerts)."""
    async def run():
        clock = StandInClock()
        async with TestServer(shop.app()) as server:
            bridge = glanced.make_app({"shop": clock}, shop_url=str(server.make_url("/")))
            async with TestClient(TestServer(bridge)) as client:
                with mock.patch.object(brain, "understand", mock.AsyncMock(return_value=("tool", *haiku))):
                    r = await client.post("/voice", json={"text": words})
                    return (await r.json())["reply"], clock.alerts
    return asyncio.run(run())


class ShopApp(unittest.TestCase):
    """The shop app since 2026-11-30: the toggle's "say" is spoken."""

    def test_clock_out_says_where_the_time_went(self):  # an old session still waits (to_assign 1): not "Split"
        shop = StandInShop(clocked_in=True, to_assign=1, toggle={"say": LOGGED, "logged": {"parts": [
            {"item_id": 43, "kind": "instrument", "minutes": 60, "work_log_id": 7},
            {"item_id": None, "kind": "shop", "minutes": 15, "work_log_id": None}], "reword_error": None}})
        self.assertEqual(said(shop, CLOCK_OUT), (LOGGED, ["{clock} CLOCKED OUT"]))
        self.assertEqual(shop.calls, ["GET /api/clock", "POST /api/clock/toggle"])

    def test_the_toggle_gets_time_to_log(self):  # it logs the session now: the wait /api/clock/out gets, not 10 s
        shop = StandInShop(clocked_in=True, toggle={"say": LOGGED})
        with mock.patch.object(shopapp, "call", wraps=shopapp.call) as call:
            self.assertEqual(said(shop, CLOCK_OUT)[0], LOGGED)
        toggle, = [c for c in call.call_args_list if c.args[2] == "/api/clock/toggle"]
        self.assertEqual(toggle.kwargs.get("timeout"), 40)

    def test_clock_out_that_waits_on_today(self):
        shop = StandInShop(clocked_in=True, to_assign=2, toggle={"say": WAITS, "logged": None})
        self.assertEqual(said(shop, CLOCK_OUT), (WAITS, ["{clock} CLOCKED OUT"]))

    def test_under_a_minute(self):
        under = "Clocked out. That was under a minute, so nothing was counted."
        shop = StandInShop(clocked_in=True, to_assign=0, toggle={"say": under, "logged": None})
        self.assertEqual(said(shop, CLOCK_OUT), (under, ["{clock} CLOCKED OUT"]))

    def test_clock_in(self):
        shop = StandInShop(clocked_in=False, toggle={"say": "Clocked in.", "logged": None})
        self.assertEqual(said(shop, CLOCK_IN, "clock, clocking in"), ("Clocked in.", ["{clock} CLOCKED IN"]))

    def test_with_words_unchanged(self):  # what was done goes to POST /api/clock/out, whose say is spoken
        done = "Clocked out. 1 hour on Pat's Roland Juno-106, on its work log."
        shop = StandInShop(clocked_in=True, out={"say": done, "logged": None})
        self.assertEqual(said(shop, ("clock_out", {"done": "recapped the power supply", "clock": ""})),
                         (done, ["{clock} CLOCKED OUT"]))
        self.assertEqual(shop.calls, ["POST /api/clock/out recapped the power supply"])


class OlderShopApp(unittest.TestCase):
    """A toggle without "say", or one the bridge can't speak: the old words."""

    def test_clock_out(self):
        self.assertEqual(said(StandInShop(clocked_in=True, to_assign=1), CLOCK_OUT)[0],
                         "Clocked out. Split the time in the shop app.")
        self.assertEqual(said(StandInShop(clocked_in=True, to_assign=0), CLOCK_OUT),
                         ("Clocked out.", ["{clock} CLOCKED OUT"]))

    def test_clock_in(self):
        self.assertEqual(said(StandInShop(clocked_in=False), CLOCK_IN, "clock, clocking in"),
                         ("Clocked in at 9:15.", ["{clock} CLOCKED IN"]))

    def test_a_say_that_isnt_words(self):
        for say in ("", "   ", None, 5, ["Clocked out."], {"text": "Clocked out."}):
            shop = StandInShop(clocked_in=True, to_assign=0, toggle={"say": say})
            self.assertEqual(said(shop, CLOCK_OUT)[0], "Clocked out.", repr(say))

    def test_words_without_clock_out(self):  # no POST /api/clock/out (404): the toggle, without the words
        shop = StandInShop(clocked_in=True, to_assign=1)
        self.assertEqual(said(shop, ("clock_out", {"done": "recapped the power supply", "clock": ""}))[0],
                         "Clocked out. Split the time in the shop app.")
        self.assertEqual(shop.calls, ["GET /api/clock", "POST /api/clock/toggle"])


class NoChange(unittest.TestCase):
    """Nothing toggled, or the toggle failed: no clock alert."""

    def test_already_clocked_out(self):
        shop = StandInShop(clocked_in=False, toggle={"say": "Clocked in."})
        self.assertEqual(said(shop, CLOCK_OUT), ("You're already clocked out.", []))
        self.assertEqual(shop.calls, ["GET /api/clock"])

    def test_already_clocked_in(self):
        shop = StandInShop(clocked_in=True, toggle={"say": WAITS})
        self.assertEqual(said(shop, CLOCK_IN, "clock, clocking in"), ("You're already clocked in, since 9:15.", []))

    def test_toggle_fails(self):
        shop = StandInShop(clocked_in=True, toggle=500)
        self.assertEqual(said(shop, CLOCK_OUT), ("The shop app couldn't change the clock.", []))


if __name__ == "__main__":
    unittest.main()
