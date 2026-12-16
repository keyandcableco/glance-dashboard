#!/usr/bin/env python3
"""Play stock's sounds on a Glance Clock running our Zephyr app (0.6.0+), and set its hourly chime.

usage: ~/.venvs/smp/bin/python glance_sound.py [N | --all] [--chime N|off] [--volume V]
  N            play sound N (0..16 on the family clock)
  --all        play them all in turn, saying each number, to pick one
  --chime N    play sound N on the hour, 8:00 to 21:00; --chime off for none
  --volume V   0..255 (128 at first)
With nothing, prints how many sounds there are, the chime and the volume.
"""
import argparse
import asyncio
import sys

from bleak import BleakClient, BleakScanner

SOUND_CHR = "3c0a1f21-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"
WAV_SECONDS = [3.7, 1.8, 0.9, 3.0, 1.1, 1.1, 0.9, 0.9, 1.1, 1.9, 4.1, 1.6, 0.7, 1.7, 0.8, 1.8, 0.8]


def chime_arg(text):
    if text == "off":
        return 0xFF
    try:
        n = int(text)
    except ValueError:
        n = -1
    if not 0 <= n < 0xFF:
        raise argparse.ArgumentTypeError(f"{text!r}: a sound number, or off")
    return n


async def main(a):
    dev = await BleakScanner.find_device_by_address(a.address, timeout=15)
    if dev is None:
        sys.exit(f"{a.address} not found: is the clock on and advertising as 'Glance Z'?")
    async with BleakClient(dev) as client:
        try:
            n, chime, volume = await client.read_gatt_char(SOUND_CHR)
        except Exception as e:
            sys.exit(f"no sound characteristic ({e}): the clock needs app 0.6.0+, or BlueZ "
                     f"caches the old services: 'bluetoothctl remove {a.address}' and try again")

        async def write(b):
            try:
                await client.write_gatt_char(SOUND_CHR, bytes(b), response=True)
            except Exception as e:
                sys.exit(f"write failed ({e}). After an update BlueZ may cache the old services: "
                         f"'bluetoothctl remove {a.address}' and try again")

        if a.volume is not None:
            await write([2, max(0, min(255, a.volume))])
        if a.chime is not None:
            if a.chime != 0xFF and not 0 <= a.chime < n:
                sys.exit(f"sounds are 0..{n - 1}")
            await write([1, a.chime])
        if a.all:
            for i in range(n):
                print(f"sound {i}", flush=True)
                await write([i])
                await asyncio.sleep((WAV_SECONDS[i] if i < len(WAV_SECONDS) else 4) + 1.5)
        elif a.sound is not None:
            if not 0 <= a.sound < n:
                sys.exit(f"sounds are 0..{n - 1}")
            await write([a.sound])
        n, chime, volume = await client.read_gatt_char(SOUND_CHR)
        print(f"{n} sounds, hourly chime {'off' if chime == 0xFF else chime}, volume {volume}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("sound", nargs="?", type=int)
    p.add_argument("--all", action="store_true")
    p.add_argument("--chime", type=chime_arg)
    p.add_argument("--volume", type=int)
    p.add_argument("--address", default=FAMILY_CLOCK)
    asyncio.run(main(p.parse_args()))
