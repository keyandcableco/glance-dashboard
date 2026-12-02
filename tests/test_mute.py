"""The clock's sound on/off (permanentMute, its only sound control): GET/POST /settings and the /sound-switch page.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import glanced  # noqa: E402
from glance import pb  # noqa: E402

# Fields 15-18 aren't in our proto (PROTOCOL.md); a Settings write must carry them back unchanged.
UNKNOWN = bytes([15 << 3, 1, 0x90, 0x01, 0])  # field 15 = 1, field 18 = 0 (its tag is two bytes)


class SettingsLink:
    """A stand-in Bluetooth link whose Settings read back what was last written."""
    is_connected = True

    def __init__(self, settings):
        self.data = settings.SerializeToString() + UNKNOWN
        self.writes = []

    async def read_gatt_char(self, _char):
        return bytearray(self.data)

    async def write_gatt_char(self, _char, data, response=True):
        data = bytes(data)
        self.writes.append(data)
        self.data = data[len(glanced.SETTINGS_CMD):]


def clock_with(**fields):
    s = pb.Settings(nightModeEnabled=True, dateFormat=0, pointsAlwaysEnabled=False, displayBrightness=40,
                    timeModeEnable=True, timeFormat12=False, **fields)
    s.dnd.recurring, s.dnd.fromHour, s.dnd.tillHour = True, 23, 7
    clock = glanced.Clock("stand-in-test", "00:00:00:00:00:00")
    clock.client = SettingsLink(s)
    return clock


class Mute(unittest.TestCase):
    def run_app(self, clock, steps):
        from aiohttp.test_utils import TestClient, TestServer

        async def run():
            async with TestClient(TestServer(glanced.make_app({"shop": clock}))) as client:
                await steps(client)
        asyncio.run(run())

    def test_get_and_set(self):
        clock = clock_with()

        async def steps(client):
            r = await client.get("/settings")
            self.assertEqual((r.status, (await r.json())["mute"]), (200, False))
            r = await client.post("/settings", json={"mute": True})
            body = await r.json()
            self.assertEqual((r.status, body["mute"]), (200, True))
            self.assertEqual((body["brightness"], body["dnd"], body["dnd_from"], body["dnd_till"]), (40, True, 23, 7))
            s = pb.Settings()
            s.ParseFromString(clock.client.data)
            self.assertTrue(s.permanentMute)
            self.assertTrue(clock.client.data.endswith(UNKNOWN))  # fields 15-18 kept
            r = await client.post("/settings", json={"mute": False})
            self.assertEqual((await r.json())["mute"], False)
            self.assertEqual(len(clock.client.writes), 2)
        self.run_app(clock, steps)

    def test_other_settings_leave_mute_alone(self):
        clock = clock_with(permanentMute=True)

        async def steps(client):
            r = await client.post("/settings", json={"brightness": 90})
            body = await r.json()
            self.assertEqual((body["brightness"], body["mute"]), (90, True))
        self.run_app(clock, steps)

    def test_mute_must_be_true_or_false(self):
        clock = clock_with()

        async def steps(client):
            for bad in ("false", 1, None, "yes"):
                r = await client.post("/settings", json={"mute": bad})
                if bad is None:  # left out, as if not sent
                    self.assertEqual(r.status, 200)
                    continue
                self.assertEqual(r.status, 400, bad)
            self.assertEqual(len(clock.client.writes), 1)  # only the null one wrote, and it changed nothing
            s = pb.Settings()
            s.ParseFromString(clock.client.data)
            self.assertFalse(s.permanentMute)
        self.run_app(clock, steps)

    def test_not_connected(self):
        clock = glanced.Clock("stand-in-test", "00:00:00:00:00:00")

        async def steps(client):
            r = await client.post("/settings", json={"mute": True})
            self.assertEqual(r.status, 503)
            self.assertIn("not connected", (await r.json())["error"])
        self.run_app(clock, steps)

    def test_sound_switch_page(self):
        async def steps(client):
            r = await client.get("/sound-switch")
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers["Content-Security-Policy"],
                             "frame-ancestors 'self' https://keyandcable-pi.tailaeddec.ts.net:8450")
            text = await r.text()
            self.assertIn('fetch("/settings"', text)
            self.assertIn("mute: !now", text)
        self.run_app(clock_with(), steps)


if __name__ == "__main__":
    unittest.main()
