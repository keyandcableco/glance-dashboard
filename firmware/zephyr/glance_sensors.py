#!/usr/bin/env python3
"""Read what a Glance Clock with our Zephyr app (0.7.0+) senses: its analog inputs and the
charger's lines.

usage: ~/.venvs/smp/bin/python glance_sensors.py [--watch SECONDS] [--address ADDRESS]
Prints AIN0 (P0.02), AIN1 (P0.03), AIN2 (P0.04) and VDD in mV, and the inputs P0.11, P0.12 and
P0.29 and the side button (1 = high). --watch reads again every SECONDS until Ctrl-C (the clock
reads every 2 s). ADDRESS defaults to the family clock.
"""
import argparse
import asyncio
import struct
import sys
import time

from bleak import BleakClient, BleakScanner

SENSORS_CHR = "3c0a1f41-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"


async def main(args):
    dev = await BleakScanner.find_device_by_address(args.address, timeout=15)
    if dev is None:
        sys.exit(f"{args.address} not found: is the clock on and advertising as 'Glance Z'?")
    async with BleakClient(dev) as client:
        while True:
            a0, a1, a2, vdd, ins, n = struct.unpack("<HHHHBH",
                                                    await client.read_gatt_char(SENSORS_CHR))
            bits = " ".join(f"{name}={ins >> i & 1}"
                            for i, name in enumerate(("P11", "P12", "P29", "button")))
            print(f"{time.strftime('%H:%M:%S')}  AIN0 {a0:4d}  AIN1 {a1:4d}  AIN2 {a2:4d}  "
                  f"VDD {vdd:4d} mV  {bits}  (read {n})", flush=True)
            if not args.watch:
                return
            await asyncio.sleep(args.watch)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--watch", type=float, help="read again every SECONDS")
    p.add_argument("--address", default=FAMILY_CLOCK)
    try:
        asyncio.run(main(p.parse_args()))
    except KeyboardInterrupt:
        pass
