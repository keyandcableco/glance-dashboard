"""Our firmware's clock: the volume (saved with mute, sent on every link, by panel and voice) and the power watch
(the "ON BATTERY" alert when the plug is pulled, gone when power is back).

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import clockvoice  # noqa: E402
import desktop  # noqa: E402
import zclock  # noqa: E402
import zshows  # noqa: E402
from test_zclock import FakeFirmware, make_clock  # noqa: E402


def sensors(power_good_low=True, charging_low=False, ain1=2973):
    """A sensors read (sensors.c): AIN0, AIN1, AIN2, VDD in mV, the inputs (1 = high), a count."""
    inputs = (0 if power_good_low else 1) | (0 if charging_low else 2)
    return struct.pack("<4HBH", 0, ain1, 100, 3300, inputs, 7)


class Firmware(FakeFirmware):
    def __init__(self):
        super().__init__()
        self.sense = sensors()
        self.sound = bytes([12, 0xFF, 128])

    async def read_gatt_char(self, char):
        if char == zclock.SENSORS_CHR:
            return self.sense
        if char == zclock.SOUND_CHR:
            return self.sound
        return await super().read_gatt_char(char)


class Helpers(unittest.TestCase):
    def test_volume_byte(self):
        self.assertEqual([zclock.volume_byte(v) for v in (0, 50, 100)], [0, 128, 255])

    def test_power_of(self):
        self.assertEqual(zclock.power_of(sensors(power_good_low=False)), "battery")
        self.assertEqual(zclock.power_of(sensors(charging_low=True)), "charging")
        self.assertEqual(zclock.power_of(sensors()), "usb")
        with self.assertRaises(ValueError):
            zclock.power_of(b"\x00" * 8)


class Volume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = make_clock(self.tmp.name)
        self.clock.client = Firmware()
        self.clock.volume = None

    def tearDown(self):
        self.tmp.cleanup()

    def test_set_saves_and_sends(self):
        self.assertEqual(asyncio.run(self.clock.set_volume(60.4)), 60)
        self.assertEqual(self.clock.client.writes[-1], (zclock.SOUND_CHR, bytes([2, 153])))
        self.assertEqual(json.loads(self.clock.mute_path.read_text()), {"muted": False, "volume": 60})
        self.assertEqual(self.clock.load_volume(), 60)

    def test_mute_keeps_the_volume(self):
        asyncio.run(self.clock.set_volume(30))
        self.clock.set_muted(True)
        self.assertEqual(json.loads(self.clock.mute_path.read_text()), {"muted": True, "volume": 30})
        self.assertTrue(self.clock.load_muted())

    def test_bad_values(self):
        for bad in (-1, 101, "50", True, None):
            with self.assertRaises(ValueError):
                asyncio.run(self.clock.set_volume(bad))
        self.assertFalse(self.clock.mute_path.exists())

    def test_offline_saves_for_the_next_link(self):
        self.clock.client.is_connected = False
        self.assertEqual(asyncio.run(self.clock.set_volume(40)), 40)
        self.assertEqual(self.clock.client.writes, [])
        self.clock.client.is_connected = True
        asyncio.run(self.clock.send_volume())
        self.assertEqual(self.clock.client.writes[-1], (zclock.SOUND_CHR, bytes([2, 102])))

    def test_none_saved_reads_the_clocks_own(self):
        asyncio.run(self.clock.send_volume())
        self.assertEqual(self.clock.volume, 50)
        self.assertEqual(self.clock.client.writes, [])
        self.assertFalse(self.clock.mute_path.exists())

    def test_a_send_that_fails_keeps_it_saved(self):
        async def broken(*_a, **_k):
            raise OSError("link went")
        self.clock.client.write_gatt_char = broken
        self.assertEqual(asyncio.run(self.clock.set_volume(70)), 70)
        self.assertEqual(self.clock.load_volume(), 70)

    def test_bad_file(self):
        self.clock.mute_path.write_text("[1, 2]")
        self.assertIsNone(self.clock.load_volume())
        self.assertFalse(self.clock.load_muted())
        self.clock.mute_path.write_text(json.dumps({"volume": 300}))
        self.assertIsNone(self.clock.load_volume())


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_app(self, clock, steps):
        import glanced
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            async with TestClient(TestServer(glanced.make_app({clock.name: clock}))) as client:
                await steps(client)
        asyncio.run(run())

    def test_volume_and_status(self):
        clock = make_clock(self.tmp.name)
        clock.client = Firmware()
        clock.volume, clock.power = None, "charging"

        async def steps(client):
            self.assertEqual(await (await client.get("/volume")).json(), {"volume": None})
            r = await client.post("/volume", json={"step": 10})  # from the firmware's own 50
            self.assertEqual(await r.json(), {"volume": 60, "sent": True})
            r = await client.post("/volume", json={"volume": 100})
            self.assertEqual((await r.json())["volume"], 100)
            r = await client.post("/volume", json={"step": 10})
            self.assertEqual((await r.json())["volume"], 100)  # held at the top
            for bad in ({"volume": 101}, {"volume": "60"}, {"step": 2.5}, {}):
                self.assertEqual((await client.post("/volume", json=bad)).status, 400, bad)
            status = await (await client.get("/status")).json()
            self.assertEqual((status["kind"], status["power"], status["volume"]), ("zephyr", "charging", 100))
            r = await client.post("/voice", json={"text": "clock, softer"})
            self.assertEqual((await r.json())["reply"], "Volume 90 percent.")
        self.run_app(clock, steps)
        self.assertEqual(clock.client.writes[-1], (zclock.SOUND_CHR, bytes([2, 230])))

    def test_a_stock_clock_has_none(self):
        from test_mute import clock_in
        clock = clock_in(self.tmp.name)

        async def steps(client):
            self.assertEqual((await client.get("/volume")).status, 400)
            self.assertEqual((await client.post("/volume", json={"volume": 50})).status, 400)
            r = await client.post("/voice", json={"text": "clock, louder"})
            self.assertIn("no volume level", (await r.json())["reply"])
            status = await (await client.get("/status")).json()
            self.assertEqual((status["kind"], status["power"], status["volume"]), ("glance", None, None))
        self.run_app(clock, steps)


class Voice(unittest.TestCase):
    def said(self, text):
        return clockvoice.parse(text)

    def test_steps(self):
        for text in ("clock, louder", "turn it up", "a bit louder please", "volume up", "turn the sound up"):
            self.assertEqual(self.said(text), ("/volume", {"step": 10}, None), text)
        for text in ("softer", "quieter", "turn it down", "volume down a bit", "a little quieter"):
            self.assertEqual(self.said(text), ("/volume", {"step": -10}, None), text)

    def test_levels(self):
        cases = {"volume 5": 50, "volume five": 50, "set the volume to 7": 70, "volume 60 percent": 60,
                 "volume sixty percent": 60, "volume twenty five percent": 25, "volume ten": 100, "volume max": 100,
                 "volume off": 0, "volume 0": 0, "volume a hundred percent": 100, "volume 35": 35}
        for text, level in cases.items():
            self.assertEqual(self.said(text), ("/volume", {"volume": level}, None), text)

    def test_not_volume(self):
        for text in ("volume", "volume blah", "volume 150", "volume one two three", "volume max percent"):
            self.assertNotEqual((self.said(text) or ("",))[0], "/volume", text)
        self.assertEqual(self.said("timer 5 minutes")[0], "/pickup")


class Power(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = make_clock(self.tmp.name)
        self.clock.client = Firmware()
        self.clock.ready = True
        self.shown, self.notes = [], []
        patches = [mock.patch.object(desktop, "show_kept", lambda clock, source, text: self.shown.append(text)),
                   mock.patch.object(desktop, "note", self.notes.append)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def kept(self):
        return [i for i in self.clock.unread.items if i.get("source") == zclock.POWER_SOURCE]

    def test_unplugged_then_back(self):
        asyncio.run(self.clock.power_changed("usb"))
        self.assertEqual((self.kept(), self.notes), ([], []))
        asyncio.run(self.clock.power_changed("battery"))
        self.assertEqual([i["text"] for i in self.kept()], [zclock.POWER_TEXT])
        self.assertIn(zclock.POWER_TEXT, self.clock.client.texts())
        self.assertEqual(self.shown, [zclock.POWER_TEXT])
        asyncio.run(self.clock.power_changed("charging"))
        self.assertEqual(self.kept(), [])
        self.assertEqual(len(self.notes), 1)
        self.assertIn("POWER BACK", self.clock.client.texts())

    def test_a_kept_one_from_before_a_restart_isnt_counted_again(self):
        self.clock.unread.add({"text": zclock.POWER_TEXT, "color": "Red"}, zclock.POWER_SOURCE, merge=True)
        asyncio.run(self.clock.power_changed("battery"))
        self.assertEqual(len(self.kept()), 1)
        self.assertEqual(self.kept()[0].get("count", 1), 1)
        self.assertEqual(self.shown, [zclock.POWER_TEXT])

    def test_first_read_on_usb_clears_a_stale_one_quietly(self):
        self.clock.unread.add({"text": zclock.POWER_TEXT, "color": "Red"}, zclock.POWER_SOURCE, merge=True)
        asyncio.run(self.clock.power_changed("usb"))
        self.assertEqual((self.kept(), self.notes), ([], []))

    def test_a_failed_alert_is_tried_again(self):
        calls = []

        async def alert(*a, **k):
            calls.append(k.get("text"))
            if len(calls) == 1:
                raise ConnectionError("clock not connected")
        self.clock.alert = alert
        with self.assertRaises(ConnectionError):
            asyncio.run(self.clock.power_changed("battery"))
        self.assertIsNone(self.clock.power)                       # not taken as said: the next read tries again
        asyncio.run(self.clock.power_changed("battery"))
        self.assertEqual((calls, self.clock.power), ([zclock.POWER_TEXT] * 2, "battery"))

    def test_unknown_while_unlinked(self):
        self.clock.power, self.clock.ready = "usb", False

        naps = []

        async def nap(_):
            naps.append(1)
            if len(naps) > 1:  # one look, then stop
                raise asyncio.CancelledError
        with mock.patch("asyncio.sleep", nap):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(self.clock.power_loop())
        self.assertIsNone(self.clock.power)

    def test_loop_needs_two_reads_that_agree(self):
        reads = iter([sensors(), sensors(), sensors(power_good_low=False), sensors(),
                      sensors(power_good_low=False), sensors(power_good_low=False)])
        seen = []

        async def read(char):
            try:
                return next(reads)
            except StopIteration:
                raise asyncio.CancelledError

        async def changed(power):
            seen.append(power)
            self.clock.power = power

        self.clock._read = read
        self.clock.power_changed = changed
        with mock.patch.object(zclock, "SENSE_EVERY_S", 0):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(self.clock.power_loop())
        self.assertEqual(seen, ["usb", "battery"])

    def test_no_shows_on_battery(self):
        self.clock.power = "battery"
        self.clock.ring_unknown = False
        with mock.patch.object(self.clock, "in_quiet_hours", return_value=False):
            self.assertEqual(zshows.why_not(self.clock, 1_800_000_000 + 1800), "on battery")


if __name__ == "__main__":
    unittest.main()
