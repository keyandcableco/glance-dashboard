"""glance_dfu.py's Secure DFU exchange against a stand-in bootloader (no Bluetooth). The real package's two parts
go through it too when GLANCE_DFU_PACKAGE names a downloaded 1.6.7 zip.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import os
import struct
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import glance_dfu as g  # noqa: E402

PACKAGE = Path(os.environ.get("GLANCE_DFU_PACKAGE", "/nonexistent"))


class StandIn:
    """A Secure DFU bootloader as far as the control point and packet characteristic go."""
    CMD_MAX, DATA_MAX = 256, 4096

    def __init__(self, good_init, refuse_signature=False, corrupt_at=None, silent_last_execute=False):
        self.good_init = good_init
        self.refuse_signature = refuse_signature
        self.corrupt_at = corrupt_at  # a packet number to flip a byte in, once
        self.silent_last_execute = silent_last_execute
        self.cmd, self.init_ok = b"", False
        self.data, self.executed, self.obj_end = b"", 0, 0
        self.current = None
        self.packets = 0
        self.image_len = None
        self.dfu = None

    def answer(self, op, result=g.SUCCESS, payload=b""):
        self.dfu.on_notify(bytes([g.RESPONSE, op, result]) + payload)

    async def control(self, d):
        op = d[0]
        if op == g.OP_PRN:
            self.answer(op)
        elif op == g.OP_SELECT:
            if d[1] == g.COMMAND:
                self.answer(op, payload=struct.pack("<III", self.CMD_MAX, len(self.cmd), g.crc32(self.cmd)))
            else:
                self.answer(op, payload=struct.pack("<III", self.DATA_MAX, len(self.data), g.crc32(self.data)))
        elif op == g.OP_CREATE:
            size = struct.unpack("<I", d[2:6])[0]
            if d[1] == g.COMMAND:
                self.cmd, self.current, self.init_ok = b"", "cmd", False
            else:
                if not self.init_ok:
                    return self.answer(op, 0x08)
                self.data = self.data[:self.executed]
                self.current, self.obj_end = "data", self.executed + size
            self.answer(op)
        elif op == g.OP_CRC:
            buf = self.cmd if self.current == "cmd" else self.data
            self.answer(op, payload=struct.pack("<II", len(buf), g.crc32(buf)))
        elif op == g.OP_EXECUTE:
            if self.current == "cmd":
                if self.cmd != self.good_init:
                    return self.answer(op, 0x0B, b"\x04")
                if self.refuse_signature:
                    return self.answer(op, 0x0B, b"\x0C")
                self.init_ok = True
                return self.answer(op)
            if len(self.data) != self.obj_end:
                return self.answer(op, 0x08)
            self.executed = len(self.data)
            if self.silent_last_execute and self.executed == self.image_len:
                raise ConnectionError("disconnected")  # restarted before answering
            self.answer(op)

    async def packet(self, d):
        self.packets += 1
        if self.packets == self.corrupt_at:
            d = bytes([d[0] ^ 0xFF]) + d[1:]
        if self.current == "cmd":
            self.cmd += d
        else:
            self.data += d


def run(standin, init, image, packet_size=20):
    standin.image_len = len(image)
    dfu = g.Dfu(standin.control, standin.packet, packet_size, say=lambda *_: None)
    standin.dfu = dfu
    asyncio.run(dfu.send_part(init, image, "test"))
    return standin


IMAGE = bytes(range(256)) * 50 + b"tail"  # 12804 B: three whole objects and a bit
INIT = b"signed init packet" * 5


class Flash(unittest.TestCase):
    def test_a_whole_part(self):
        s = run(StandIn(INIT), INIT, IMAGE)
        self.assertEqual((s.data, s.executed, s.init_ok), (IMAGE, len(IMAGE), True))

    def test_a_bad_packet_is_sent_again(self):
        s = run(StandIn(INIT, corrupt_at=150), INIT, IMAGE)
        self.assertEqual(s.data, IMAGE)

    def test_picks_up_after_a_stop(self):
        s = StandIn(INIT)
        s.cmd, s.init_ok = INIT, True
        s.data, s.executed = IMAGE[:4096 + 1000], 4096  # one object done, the next part way
        s.current = "data"
        run(s, INIT, IMAGE)
        self.assertEqual(s.data, IMAGE)

    def test_picks_up_after_a_whole_object_not_yet_executed(self):
        s = StandIn(INIT)
        s.cmd, s.init_ok = INIT, True
        s.data, s.executed, s.obj_end, s.current = IMAGE[:8192], 4096, 8192, "data"
        run(s, INIT, IMAGE)
        self.assertEqual((s.data, s.executed), (IMAGE, len(IMAGE)))

    def test_a_foreign_image_in_the_bootloader_stops_it(self):
        s = StandIn(INIT)
        s.cmd, s.init_ok = INIT, True
        s.data, s.executed = b"x" * 4096, 4096
        with self.assertRaisesRegex(g.DfuError, "don't match"):
            run(s, INIT, IMAGE)

    def test_a_refused_signature(self):
        with self.assertRaisesRegex(g.DfuError, "signature check failed"):
            run(StandIn(INIT, refuse_signature=True), INIT, IMAGE)

    def test_no_answer_to_the_last_execute_is_a_restart(self):
        s = run(StandIn(INIT, silent_last_execute=True), INIT, IMAGE)
        self.assertEqual(s.executed, len(IMAGE))

    def test_no_answer_at_all_to_the_last_execute_is_a_restart(self):
        s = StandIn(INIT)
        orig = s.control

        async def control(d):
            if d[0] == g.OP_EXECUTE and s.current == "data" and len(s.data) == len(IMAGE):
                s.executed = len(s.data)
                return  # restarting: never answers
            await orig(d)
        s.image_len = len(IMAGE)
        dfu = g.Dfu(control, s.packet, 20, say=lambda *_: None)
        s.dfu = dfu
        with unittest.mock.patch.object(g, "EXECUTE_TIMEOUT_S", 0.2):
            asyncio.run(dfu.send_part(INIT, IMAGE, "test"))
        self.assertEqual(s.executed, len(IMAGE))

    def test_a_whole_image_already_there_is_only_executed(self):
        s = StandIn(INIT)
        s.cmd, s.init_ok = INIT, True
        s.data, s.executed, s.current = IMAGE, len(IMAGE), "data"  # executed before: refused 0x05 by some SDKs
        orig = s.control
        sent = []

        async def control(d):
            sent.append(d[0])
            if d[0] == g.OP_EXECUTE:
                return s.answer(d[0], 0x05)
            await orig(d)
        dfu = g.Dfu(control, s.packet, 20, say=lambda *_: None)
        s.dfu = dfu
        asyncio.run(dfu.send_part(INIT, IMAGE, "test"))
        self.assertNotIn(g.OP_CREATE, sent)
        self.assertEqual(s.packets, 0)

    def test_a_dropped_link_before_the_end_fails(self):
        s = StandIn(INIT)
        s.image_len = len(IMAGE)
        orig = s.control

        async def control(d):
            if d[0] == g.OP_EXECUTE and s.current == "data" and len(s.data) == 4096:
                raise ConnectionError("disconnected")
            await orig(d)
        dfu = g.Dfu(control, s.packet, 20, say=lambda *_: None)
        s.dfu = dfu
        with self.assertRaises(ConnectionError):
            asyncio.run(dfu.send_part(INIT, IMAGE, "test"))

    @unittest.skipUnless(PACKAGE.exists(), "GLANCE_DFU_PACKAGE doesn't name the downloaded 1.6.7 zip")
    def test_the_real_package(self):
        parts = g.parts(PACKAGE)
        self.assertEqual([p[0] for p in parts], ["softdevice_bootloader", "application"])
        self.assertEqual([len(p[2]) for p in parts], [144324, 73092])
        for kind, init, image in parts:
            s = run(StandIn(init), init, image, packet_size=20)
            self.assertEqual(s.data, image, kind)

    def test_plus_one(self):
        self.assertEqual(g.plus_one("AA:BB:CC:DD:EE:0F"), "AA:BB:CC:DD:EE:10")
        self.assertEqual(g.plus_one("AA:BB:CC:DD:EE:FF"), "AA:BB:CC:DD:EF:00")


if __name__ == "__main__":
    unittest.main()
