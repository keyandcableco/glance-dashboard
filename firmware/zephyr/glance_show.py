#!/usr/bin/env python3
"""Play a light show on a Glance Clock with our Zephyr app (0.9.0+), or scroll words round its rings.

usage: ~/.venvs/smp/bin/python glance_show.py [SHOW] [--seconds N] [--words TEXT] [--color C]
                                             [--passes N] [--stop] [--address ADDRESS]
SHOW: demo (each in turn, 8 s apiece, its name on the matrix), rainbow, fire, rain, snow, party,
aurora, comets or ripple; --seconds how long (default 15, up to 3600).
--words scrolls TEXT across the top half of the rings in the 3x4 ring font (letters, digits, spaces,
& ! ? - : * and <3 for a heart), --passes times (default 2; 0 = until --stop), in --color (a name
from glance_message.py or R,G,B). --stop ends the show and the words.
glanced, which holds the family clock's link, lets go of it while this runs (zhold.py).
"""
import argparse
import asyncio
import struct
import sys

from bleak import BleakClient, BleakScanner

import zhold
from glance_message import COLORS, FAMILY_CLOCK, MSG_CHR, color

SHOWS = ["rainbow", "fire", "rain", "snow", "party", "aurora", "comets", "ripple"]


def commands(a):
    cmds = []
    if a.stop:
        cmds += [bytes([6, 0xFF]), bytes([7, 0, 0, 0, 0])]
    if a.show:
        n = 0 if a.show == "demo" else SHOWS.index(a.show) + 1
        cmds.append(bytes([6, n]) + struct.pack("<H", a.seconds))
    if a.words:
        text = a.words.upper().replace("<3", "~").encode("ascii", "replace")[:64]
        cmds.append(bytes([7, a.passes, *a.color]) + text)
    return cmds


async def send(a, cmds):
    dev = await BleakScanner.find_device_by_address(a.address, timeout=20)
    if dev is None:
        sys.exit(f"{a.address} not found: is the clock on and advertising as 'Glance Z'?")
    async with BleakClient(dev) as client:
        for cmd in cmds:
            try:
                await client.write_gatt_char(MSG_CHR, cmd, response=True)
            except Exception as e:
                sys.exit(f"write failed: {e or type(e).__name__} (an app older than 0.9.0 refuses shows)")
    print("sent")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("show", nargs="?", choices=["demo", *SHOWS])
    p.add_argument("--seconds", type=int, default=15, choices=range(1, 3601), metavar="1-3600")
    p.add_argument("--words")
    p.add_argument("--color", type=color, default=COLORS["amber"])
    p.add_argument("--passes", type=int, default=2, choices=range(0, 256), metavar="0-255")
    p.add_argument("--stop", action="store_true")
    p.add_argument("--address", default=FAMILY_CLOCK)
    a = p.parse_args()
    cmds = commands(a)
    if not cmds:
        p.error("name a show, --words or --stop")
    with zhold.borrowed(a.address):
        asyncio.run(send(a, cmds))
