"""todo.py: the GTD item on the matrix, tied to the message colour, the 20 s light show and the to-do ring (0.20).

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ringwords  # noqa: E402
import todo  # noqa: E402
import zclock  # noqa: E402
import zrings  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402
from test_zrings import Firmware14  # noqa: E402
from test_zshows import Switches  # noqa: E402

NOON = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1)) + 30
TODAY = datetime.date(2026, 12, 16)
CFG = {"colors": {"Repairs": "DarkOrange", "Business": "Indigo", "Home": "Aqua", "Odd": "NoSuchColour"},
       "shows": {"Repairs": "fire", "Business": "ripple", "Home": "aurora", "Odd": "snow"},
       "keywords": {"comets": ["ship", "pickup"], "party": ["sale"]}}


def item(title="Do it", what=(), when="", day="", note=""):
    return todo.entry({"title": title, "what": list(what), "when_tag": when, "on_day": day, "note": note})


class Pieces(unittest.TestCase):
    def test_entry_keeps_what_the_clock_needs(self):
        got = todo.entry({"title": "A", "what": ["Repairs"], "when_tag": "1-Now", "on_day": "2026-12-16", "where": ["Home"],
                          "note": "step 2 of 7: x", "body": "long", "details": "longer", "id": "abc"})
        self.assertEqual(sorted(got), sorted(todo.KEEP))
        self.assertEqual(got["what"], ["Repairs"])
        bare = todo.entry({"title": "A", "what": None, "when_tag": None, "on_day": None, "note": None})
        self.assertEqual((bare["what"], bare["where"], bare["on_day"], bare["note"]), ([], [], "", ""))

    def test_urgency(self):
        u = lambda **kw: todo.urgency(item(**kw), TODAY)  # noqa: E731
        self.assertEqual(u(day="2026-12-15", note="step 1 of 3: a"), "overdue")
        self.assertEqual(u(day="2026-12-16"), "now")
        self.assertEqual(u(when="1-Now", day="2026-12-20"), "now")
        self.assertEqual(u(note="step 2 of 7: a", day="2026-12-17"), "going")
        self.assertEqual(u(when="2-Next"), "calm")
        self.assertEqual(u(), "calm")

    def test_project_colour_from_config_only(self):
        self.assertEqual(todo.color_name(item(what=["Repairs"]), CFG, "LightSlateBlue"), "DarkOrange")
        self.assertEqual(todo.color_name(item(what=["x", "business"]), CFG, "LightSlateBlue"), "Indigo")  # any tag, any case
        self.assertEqual(todo.color_name(item(what=["Nothing"]), CFG, "LightSlateBlue"), "LightSlateBlue")
        self.assertEqual(todo.color_name(item(), CFG, "LightSlateBlue"), "LightSlateBlue")
        self.assertEqual(todo.color_name(item(what=["Odd"]), CFG, "LightSlateBlue"), "LightSlateBlue")  # not a stock name
        self.assertEqual(todo.color_name(item(what=["Repairs"]), None, "LightSlateBlue"), "LightSlateBlue")  # no table

    def test_show_choice(self):
        show = lambda cfg=CFG, **kw: todo.show_for(item(**kw), TODAY, cfg)  # noqa: E731
        self.assertEqual(show(what=["Repairs"], when="3-Soon"), "fire")
        self.assertEqual(show(what=["Business"]), "ripple")
        self.assertEqual(show(cfg={"shows": {"Repairs": "Fire"}, "urgent_show": "Fire"}, what=["Repairs"]), "fire")
        self.assertEqual(show(cfg={"urgent_show": "Fire"}, day="2026-12-01"), "fire")
        self.assertEqual(show(what=["Home"]), "aurora")
        self.assertEqual(show(title="Ship the Kurzweil", what=["Repairs"]), "comets")   # a keyword beats the project
        self.assertEqual(show(title="Pickup at 11", what=["Business"]), "comets")
        self.assertEqual(show(what=["Business"], day="2026-12-01"), "fire")             # overdue: fire
        self.assertEqual(show(what=["Business"], when="1-Now"), "fire")                 # 1-Now: fire
        self.assertEqual(show(what=["Business"], day="2026-12-16"), "ripple")           # due today alone isn't urgent
        self.assertIsNone(show(what=["Nothing"]))
        self.assertIsNone(show(cfg=None, what=["Repairs"], when="2-Next"))
        self.assertEqual(show(cfg=None, what=["Repairs"], day="2026-12-01"), "fire")    # the urgent show needs no table
        self.assertIsNone(show(cfg={"urgent_show": ""}, day="2026-12-01"))
        self.assertEqual(show(cfg={**CFG, "urgent_when": ["overdue"]}, what=["Business"], when="1-Now"), "ripple")
        self.assertEqual(show(cfg={**CFG, "urgent_when": ["overdue"]}, what=["Business"], day="2026-12-01"), "fire")
        errands = todo.entry({"title": "Drop off the box", "what": ["Business"], "where": ["Errands"]})
        self.assertEqual(todo.show_for(errands, TODAY, {"keywords": {"comets": ["errand"]}}), "comets")

    def test_ring_look(self):
        look = lambda **kw: todo.ring_look(item(**kw), TODAY, CFG)  # noqa: E731
        self.assertEqual(look(what=["Repairs"], when="2-Next"), (todo.BREATHING, zclock.rgb("DarkOrange")))
        self.assertEqual(look(what=["Repairs"], day="2026-12-16"), (todo.PULSING, zclock.rgb("DarkOrange")))
        self.assertEqual(look(what=["Repairs"], when="1-Now")[0], todo.PULSING)
        self.assertEqual(look(what=["Repairs"], note="step 1 of 3: a"), (todo.MOVING, zclock.rgb("DarkOrange")))
        mode, rgb = look(what=["Repairs"], day="2026-12-01")                             # overdue: a warning, not red
        self.assertEqual((mode, rgb), (todo.PULSING, zclock.rgb(todo.OVERDUE_COLOR)))
        self.assertLess(rgb[1] + rgb[2], 400)
        self.assertNotEqual(rgb, (255, 0, 0))
        self.assertEqual(look(what=["Nothing"])[1], zclock.rgb(zclock.GTD_COLOR))        # no project: the message's colour

    def test_ring_leds_are_dim_and_whole(self):
        mode, leds = todo.ring_paint(item(what=["Repairs"]), TODAY, CFG)
        self.assertEqual((mode, len(leds)), (todo.BREATHING, 48))
        full = zclock.rgb("DarkOrange")
        self.assertEqual(leds[0], tuple(round(c * todo.DIM) for c in full))
        self.assertEqual(len(set(leds)), 1)
        _, leds = todo.ring_paint(item(what=["Repairs"]), TODAY, {**CFG, "dim": 0.5})
        self.assertEqual(leds[0], tuple(round(c * 0.5) for c in full))
        _, leds = todo.ring_paint(item(what=["Repairs"]), TODAY, {**CFG, "dim": 7})      # nonsense: the default
        self.assertEqual(leds[0], tuple(round(c * todo.DIM) for c in full))
        mode, leds = todo.ring_paint(item(what=["Repairs"], note="step 1 of 3: a"), TODAY, CFG)
        self.assertEqual(mode, todo.MOVING)                                              # a head with a tail, so it can turn
        self.assertEqual(max(leds[0]), max(todo.ring_leds(todo.MOVING, full)[0]))
        self.assertGreater(sum(leds[47]), sum(leds[48 - todo.TAIL // 2]))         # the tail trails the head, which turns up
        self.assertGreater(sum(leds[48 - todo.TAIL // 2]), sum(leds[30]))
        self.assertEqual(leds[30], leds[1])                                      # nothing ahead of it


class TheList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)

    def test_gtd_today_items_and_titles(self):
        day = {"day": time.strftime("%Y-%m-%d"), "sections": [
            {"key": "attention", "items": [{"title": "A", "what": ["Repairs"], "on_day": "2026-12-01", "note": "n",
                                            "body": "x", "done_at": None, "when_tag": "1-Now", "where": ["Home"]},
                                           {"title": "B", "done_at": "x"}]},
            {"key": "cleanup", "items": [{"title": "C"}]}, {"key": "quick", "items": [{"title": "D", "what": []}]}]}
        script = Path(self.tmp.name) / "gtd"
        script.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(day) + "\nEOF\n")
        script.chmod(0o755)
        with mock.patch.object(zclock, "GTD", script):
            items = asyncio.run(zclock.gtd_today_items())
            self.assertEqual(asyncio.run(zclock.gtd_today()), ["A", "D"])
        self.assertEqual([i["title"] for i in items], ["A", "D"])
        self.assertEqual((items[0]["what"], items[0]["when_tag"], items[0]["on_day"], items[0]["note"], items[0]["where"]),
                         (["Repairs"], "1-Now", "2026-12-01", "n", ["Home"]))
        self.assertNotIn("body", items[0])

    def test_titles_alone_still_work(self):
        self.clock.gtd_titles = ["One", "Two"]
        self.assertEqual(self.clock.gtd_titles, ["One", "Two"])
        self.assertEqual(self.clock.gtd_items[1]["what"], [])
        self.assertEqual(self.clock.gtd_item(0)["color"], zclock.GTD_COLOR)

    def test_message_colour_follows_the_item_on_the_matrix(self):
        self.clock.todo_cfg = CFG
        self.clock.gtd_items = [item("A", what=["Repairs"]), item("B", what=["Home"]), item("C")]
        for k, (text, color) in enumerate([("TO DO: A", "DarkOrange"), ("TO DO: B", "Aqua"), ("TO DO: C", zclock.GTD_COLOR)]):
            got = self.clock.gtd_item((999 + k) * zclock.GTD_TURN_S)
            self.assertEqual((got["text"], got["color"]), (text, color))
        self.assertEqual(self.clock.gtd_current(1000 * zclock.GTD_TURN_S)["title"], self.clock.gtd_item(1000 * zclock.GTD_TURN_S)["text"][7:])
        self.clock.gtd_items = []
        self.assertIsNone(self.clock.gtd_current(NOON))
        self.assertIsNone(self.clock.gtd_item(NOON))


def even_turn_at(start):
    """A time near `start` in an even TURN_S, where the show slot is."""
    turn = int(start // zshows.TURN_S)
    return (turn + turn % 2) * zshows.TURN_S + 30


class TheShow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.clock.ready, self.clock.ring_unknown, self.clock.quiet_hours = True, False, (23, 4)
        self.clock.screens = Switches()
        self.clock.message = ringwords.Message("ztest-none")
        self.clock.gtd, self.clock.todo_cfg = True, CFG
        self.rings = zshows.Rings(self.clock)
        self.at = even_turn_at(NOON)
        self.clock.gtd_items = [item("Fix it", what=["Repairs"], when="2-Next")]  # fire

    def play(self, now, wet=None):
        with mock.patch("time.monotonic", return_value=now), mock.patch.object(self.rings, "wet", return_value=wet):
            return asyncio.run(self.rings.step(now))

    def shows(self):
        return [d for c, d in self.clock.client.writes if c == zclock.MSG_CHR and d[0] == 6]

    def test_the_show_slot_takes_the_items_show(self):
        self.assertEqual(self.play(self.at), ("show", "fire"))
        self.assertEqual(self.shows(), [zshows.show_bytes("fire")])

    def test_no_to_do_no_change(self):
        self.clock.gtd_items = []
        turn = int(self.at // zshows.TURN_S)
        self.assertEqual(self.play(self.at), zshows.pick(turn, True, None))

    def test_the_items_turn_decides(self):
        self.clock.gtd_items = [item("A", what=["Repairs"]), item("B", what=["Home"])]
        t = (int(self.at // zclock.GTD_TURN_S)) * zclock.GTD_TURN_S
        want = {0: "fire", 1: "aurora"}
        for k in (0, 1):
            self.assertEqual(self.rings.todo_show(t + k * zclock.GTD_TURN_S), want[(int(t // zclock.GTD_TURN_S) + k) % 2])

    def test_items_without_a_show_leave_the_round_alone(self):
        self.clock.gtd_items = [item("Whatever", what=["Nothing"], when="3-Soon")]
        turn = int(self.at // zshows.TURN_S)
        self.assertEqual(self.play(self.at), zshows.pick(turn, True, None))

    def test_not_in_the_weather_slot_nor_on_a_holiday(self):
        # while it's wet every other show is the weather's, the rest the round's (and so the item's)
        slots = [zshows.pick(t, True, None, "rain") for t in range(0, 8, 2)]
        self.assertEqual(slots.count(("show", "rain")), 2)
        shows = []
        for k in range(4):
            self.rings = zshows.Rings(self.clock)
            at = even_turn_at(NOON) + k * 2 * zshows.TURN_S
            shows.append(self.play(at, wet="rain")[1])
        self.assertEqual(shows.count("rain"), 2)
        self.assertEqual(shows.count("fire"), 2)
        self.rings = zshows.Rings(self.clock)
        self.clock.screens = Switches(animation=True)
        with mock.patch("zshows.holiday", return_value=("party", "MERRY XMAS", "Red")):
            self.assertEqual(self.play(self.at + 8 * zshows.TURN_S), ("show", "party"))  # a holiday's show stays

    def test_a_pressed_item_is_not_on_the_matrix(self):
        self.clock.hidden["gtd"] = self.clock.gtd_item(self.at)
        turn = int(self.at // zshows.TURN_S)
        self.assertEqual(self.play(self.at), zshows.pick(turn, True, None))

    def test_a_show_the_round_lacks_is_ignored(self):
        self.clock.gtd_items = [item("x", what=["Odd"])]  # CFG says snow, which only the weather plays
        self.assertIsNone(self.rings.todo_show(self.at))


class TheRing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)
        self.fw = self.clock.client = Firmware14()
        self.clock.own_rings = self.clock.ready = True
        self.clock.version = (0, 20, 0)
        self.clock.gtd, self.clock.todo_cfg = True, CFG
        self.clock.gtd_items = [item("Fix it", what=["Repairs"], when="2-Next", day="2026-12-20")]
        self.feed = zrings.Feed(self.clock, sessions=mock.Mock(lights=lambda now: []))

    def paints(self):
        return [d for c, d in self.fw.writes if c == zrings.RINGS_CHR and d[0] == 1 and d[1] == 0]

    def ring(self, now):
        asyncio.run(self.feed.todo_ring(now))

    def test_nothing_before_020(self):
        for version in ((0, 19, 1), ()):
            self.clock.version = version
            self.ring(NOON)
            asyncio.run(self.feed.step(NOON + 1))
        self.assertEqual(self.paints(), [])
        self.assertFalse(self.feed.json()["todo"])

    def test_paints_under_the_agenda_in_the_projects_colour(self):
        self.ring(NOON)
        (data,) = self.paints()
        self.assertEqual(len(data), 3 + 48 * 3)
        self.assertEqual(data[:3], bytes([1, 0, 0x80 | todo.BREATHING]))        # never the plain mode: it would cover the agenda
        self.assertEqual(data[3:6], bytes(round(c * todo.DIM) for c in zclock.rgb("DarkOrange")))
        self.assertTrue(self.feed.json()["todo"])
        self.ring(NOON + 5)                                                      # as it is: nothing again
        self.assertEqual(len(self.paints()), 1)

    def test_painted_again_before_the_firmware_lets_go(self):
        self.ring(NOON)
        self.ring(NOON + zrings.PAINT_EVERY_S - 1)
        self.assertEqual(len(self.paints()), 1)
        self.ring(NOON + zrings.PAINT_EVERY_S)
        self.assertEqual(len(self.paints()), 2)
        self.assertLess(zrings.PAINT_EVERY_S, 30 * 60)                           # rings.c's STALE_MS

    def test_and_when_the_item_on_the_matrix_changes(self):
        self.clock.gtd_items = [item("A", what=["Repairs"], day="2026-12-20"), item("B", what=["Home"], day="2026-12-20")]
        t = 1000 * zclock.GTD_TURN_S + 30
        self.ring(t)
        self.ring(t + zclock.GTD_TURN_S)
        first, second = self.paints()
        self.assertNotEqual(first[3:6], second[3:6])
        self.ring(t + 2 * zclock.GTD_TURN_S)
        self.assertEqual(len(self.paints()), 3)                                  # back to the first one's

    def test_modes_by_urgency(self):
        cases = [(item(what=["Repairs"], day="2026-12-20"), todo.BREATHING),
                 (item(what=["Repairs"], day="2026-12-16"), todo.PULSING),
                 (item(what=["Repairs"], when="1-Now", day="2026-12-20"), todo.PULSING),
                 (item(what=["Repairs"], day="2026-12-20", note="step 3 of 5: a"), todo.MOVING),
                 (item(what=["Repairs"], day="2026-12-01"), todo.PULSING)]
        for k, (entry, mode) in enumerate(cases):
            self.clock.gtd_items = [entry]
            self.ring(NOON + k * zrings.PAINT_EVERY_S)
            self.assertEqual(self.paints()[-1][2], 0x80 | mode, k)
        self.assertEqual(self.paints()[-1][3:6], bytes(round(c * todo.DIM) for c in zclock.rgb(todo.OVERDUE_COLOR)))

    def test_given_back_in_quiet_hours_and_on_battery_and_with_no_item(self):
        for why in ("quiet", "battery", "none"):
            self.fw.writes.clear()
            self.feed.reset()
            self.clock.power, self.clock.gtd_items = None, [item("A", what=["Repairs"])]
            self.ring(NOON)
            self.assertEqual(len(self.paints()), 1)
            now = NOON + 20
            if why == "quiet":
                now = NOON + 11.5 * 3600                                         # 23:30
            elif why == "battery":
                self.clock.power = "battery"
            else:
                self.clock.gtd_items = []
            self.ring(now)
            self.assertEqual(self.paints()[-1], bytes([1, 0, 0]), why)
            self.assertFalse(self.feed.json()["todo"])
            self.ring(now + 5)                                                   # said once
            self.assertEqual(len(self.paints()), 2, why)

    def test_a_short_mtu_waits_and_a_failed_write_retries(self):
        self.fw.services.mtu = 100
        self.ring(NOON)
        self.assertEqual(self.paints(), [])
        self.assertIn("to-do ring", self.feed.failed)
        self.fw.services.mtu = 247
        self.ring(NOON + 5)
        self.assertEqual(len(self.paints()), 1)
        self.assertNotIn("to-do ring", self.feed.failed)
        self.clock.gtd_items = [item("B", what=["Home"])]
        with mock.patch.object(self.clock, "_write", side_effect=RuntimeError("busy")):
            self.ring(NOON + 10)
        self.assertIn("to-do ring", self.feed.failed)
        self.ring(NOON + 20)                                                     # inside the retry wait
        self.assertEqual(len(self.paints()), 1)
        self.ring(NOON + 10 + zrings.PAINT_RETRY_S)
        self.assertEqual(len(self.paints()), 2)

    def test_the_feed_step_paints_it_beside_the_rest(self):
        asyncio.run(self.feed.step(NOON))
        self.assertEqual(len(self.paints()), 1)

    def test_a_new_link_paints_again(self):
        self.ring(NOON)
        self.feed.reset()
        self.ring(NOON + 5)
        self.assertEqual(len(self.paints()), 2)

    def test_a_new_link_in_quiet_hours_gives_back_what_was_left_painted(self):
        self.ring(NOON)
        self.feed.reset()                                                        # the link dropped; the firmware kept the paint
        self.fw.services.mtu = 23                                                # giving back needs no long write
        self.ring(NOON + 11.5 * 3600)
        self.assertEqual(self.paints()[-1], bytes([1, 0, 0]))
        self.clock.version = (0, 19, 1)
        self.feed.reset()
        self.fw.writes.clear()
        self.ring(NOON + 11.5 * 3600 + 5)
        self.assertEqual(self.paints(), [])                                      # an old firmware is never written to

    def test_a_pressed_item_leaves_the_ring_too(self):
        self.ring(NOON)
        self.clock.hidden["gtd"] = self.clock.gtd_item(NOON)
        self.ring(NOON + 5)
        self.assertEqual(self.paints()[-1], bytes([1, 0, 0]))


if __name__ == "__main__":
    unittest.main()
