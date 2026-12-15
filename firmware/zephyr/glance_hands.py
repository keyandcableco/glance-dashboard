#!/usr/bin/env python3
"""Tell a Glance Clock running our Zephyr app (0.4.0+) where its hands point, over Bluetooth.

usage: ~/.venvs/smp/bin/python glance_hands.py [H:MM] [--address ADDRESS]
With H:MM (as the hands show now, e.g. 12:00 or 3:45), the clock takes that as the hands'
position and steps them on to the time (set the time with glance_settime.py). Without it, prints
where the clock thinks the hands are and where they're heading. ADDRESS defaults to the family
clock, F6:E0:EB:4A:DC:85.
"""
import argparse
import asyncio
import struct
import sys

from bleak import BleakClient, BleakScanner

HANDS_CHR = "3c0a1f11-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"
STEPS_PER_MIN = 18


def hands_minutes(text):
    """'H:MM' as the hands show it -> minutes past 12:00 (0..719)."""
    try:
        h, m = (int(x) for x in text.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r}: give the time the hands show as H:MM")
    if not (1 <= h <= 12 and 0 <= m < 60):
        raise argparse.ArgumentTypeError(f"{text!r}: H:MM from 1:00 to 12:59")
    return (h % 12) * 60 + m


def shown(steps):
    if steps == 0xFFFF:
        return "unknown"
    m = steps // STEPS_PER_MIN
    return f"{m // 60 or 12}:{m % 60:02d}"


async def main(args):
    dev = await BleakScanner.find_device_by_address(args.address, timeout=15)
    if dev is None:
        sys.exit(f"{args.address} not found: is the clock on and advertising as 'Glance Z'?")
    async with BleakClient(dev) as client:
        if args.time is not None:
            try:
                await client.write_gatt_char(HANDS_CHR, struct.pack("<H", args.time),
                                             response=True)
            except Exception as e:
                sys.exit(f"write failed ({e}). After an update BlueZ may cache the old services: "
                         f"'bluetoothctl remove {args.address}' and try again")
        pos, target = struct.unpack("<HH", await client.read_gatt_char(HANDS_CHR))
        print(f"hands at {shown(pos)}, heading for {shown(target)}"
              + ("" if target != 0xFFFF else " (time not set: run glance_settime.py)"))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("time", nargs="?", type=hands_minutes, help="where the hands point now, H:MM")
    p.add_argument("--address", default=FAMILY_CLOCK)
    asyncio.run(main(p.parse_args()))
