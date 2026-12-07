#!/usr/bin/env python3
"""Change one Settings field on the clock: set_setting.py nightModeEnabled false | displayBrightness 0x1EDCC8

Works while glanced is running, but when this exits the bridge's link drops for a few seconds and reconnects.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "glance"))
import glance_pb2 as pb  # noqa: E402
from bleak import BleakClient  # noqa: E402

from glance import CHAR, DEFAULT_ADDR  # noqa: E402

SETTINGS = bytes([5, 0, 0, 0])


def parse(field, raw):
    kind = pb.Settings.DESCRIPTOR.fields_by_name[field].type
    if kind == pb.Settings.DESCRIPTOR.fields_by_name["nightModeEnabled"].type:  # bool
        return raw.lower() in ("1", "true", "on", "yes")
    return int(raw, 0)


def fill_missing(s):
    """Settings that lack required fields (written on other firmware, e.g. 1.4.47 after a factory reset) get
    those fields' defaults, so the whole message can be written again; each one filled is named."""
    for name in s.FindInitializationErrors():
        if "." not in name:
            setattr(s, name, pb.Settings.DESCRIPTOR.fields_by_name[name].default_value)
            print(f"(filled the missing {name} with its default)")


async def main(field, raw):
    async with BleakClient(DEFAULT_ADDR) as client:
        s = pb.Settings()
        s.MergeFromString(await client.read_gatt_char(CHAR))  # no check for required fields: filled below
        print(f"{field}: {getattr(s, field)!r} -> ", end="")
        setattr(s, field, parse(field, raw))
        fill_missing(s)
        await client.write_gatt_char(CHAR, SETTINGS + s.SerializeToString(), response=True)
        s = pb.Settings()
        s.MergeFromString(await client.read_gatt_char(CHAR))
        print(repr(getattr(s, field)))


asyncio.run(main(sys.argv[1], sys.argv[2]))
