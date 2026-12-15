#!/usr/bin/env python3
"""Set the time on a Glance Clock running our Zephyr app (0.3.0+), over Bluetooth.

usage: ~/.venvs/smp/bin/python glance_settime.py [ADDRESS]
ADDRESS defaults to the family clock, F6:E0:EB:4A:DC:85. Writes the laptop's time and UTC offset
(unix seconds as uint32 then offset minutes as int16, little endian) just after a whole second,
so the clock is within about 0.1 s, then reads it back.
"""
import asyncio
import struct
import sys
import time

from bleak import BleakClient, BleakScanner

TIME_CHR = "3c0a1f01-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"


async def main(address):
    dev = await BleakScanner.find_device_by_address(address, timeout=15)
    if dev is None:
        sys.exit(f"{address} not found: is the clock on and advertising as 'Glance Z'?")
    async with BleakClient(dev) as client:
        await asyncio.sleep(1.02 - time.time() % 1)        # write just after a whole second
        now = time.time()
        offset_min = round(time.localtime(now).tm_gmtoff / 60)
        try:
            await client.write_gatt_char(TIME_CHR, struct.pack("<Ih", int(now), offset_min),
                                         response=True)
        except Exception as e:
            sys.exit(f"write failed ({e}). After an update BlueZ may cache the old services: "
                     f"'bluetoothctl remove {address}' and try again")
        unix_s, off = struct.unpack("<Ih", await client.read_gatt_char(TIME_CHR))
        print(f"clock now {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(unix_s + off * 60))} "
              f"(UTC offset {off} min), laptop {time.strftime('%H:%M:%S')}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else FAMILY_CLOCK))
