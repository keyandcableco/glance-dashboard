#!/usr/bin/env python3
"""Put a message on a Glance Clock with our Zephyr app (0.8.0+), or read which were answered.

usage: ~/.venvs/smp/bin/python glance_message.py [TEXT] [--color C] [--sound N|beep|none]
                                                [--id ID] [--remove ID|all] [--glow C|off]
                                                [--face on|off] [--brightness 0-128|auto]
                                                [--address ADDRESS]
TEXT scrolls across the clock (ASCII; up to 120 characters), the inner ring breathes in its colour
until someone presses the side button, which answers it. C is a name (red, orange, amber, yellow,
green, teal, cyan, blue, purple, pink, white) or R,G,B. --id lets a later message replace this one,
or --remove take it off. --glow sets the inner ring's steady colour while no message is up. --face turns the display off or
on, --brightness sets the rings' brightness (0-128, the most) or lets it follow the room's light
(auto, as at boot).
Prints what's unread and the last one answered. ADDRESS defaults to the family clock.
"""
import argparse
import asyncio
import struct
import sys
import unicodedata
import zlib

from bleak import BleakClient, BleakScanner

MSG_CHR = "3c0a1f61-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"
COLORS = {"red": (255, 0, 0), "orange": (255, 70, 0), "amber": (255, 110, 0),
          "yellow": (255, 190, 0), "green": (0, 220, 40), "teal": (0, 200, 120),
          "cyan": (0, 180, 220), "blue": (0, 60, 255), "purple": (150, 0, 255),
          "pink": (255, 40, 120), "white": (200, 200, 200), "off": (0, 0, 0)}
QUOTES = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
          "…": "..."}


def color(text):
    t = text.lower()
    if t in COLORS:
        return COLORS[t]
    try:
        rgb = tuple(int(x) for x in t.split(","))
    except ValueError:
        rgb = ()
    if len(rgb) != 3 or not all(0 <= v <= 255 for v in rgb):
        raise argparse.ArgumentTypeError(f"{text!r}: a colour name or R,G,B (0-255 each)")
    return rgb


def sound(text):
    t = text.lower()
    if t in ("beep", "none"):
        return 0xFE if t == "beep" else 0xFF
    try:
        n = int(t)
    except ValueError:
        n = -1
    if not 0 <= n < 0xFE:
        raise argparse.ArgumentTypeError(f"{text!r}: a sound number, beep or none")
    return n


def ascii_text(text):
    t = "".join(QUOTES.get(c, c) for c in text)
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return t[:120]


def level(text):
    if text.lower() == "auto":
        return 0xFF
    if not text.isdigit() or int(text) > 128:
        raise argparse.ArgumentTypeError(f"{text!r}: 0 to 128, or auto")
    return int(text)


def an_id(text):
    if text == "all":
        return 0
    n = int(text)
    if not 1 <= n <= 255:
        raise argparse.ArgumentTypeError("an id from 1 to 255, or all")
    return n


async def main(args):
    dev = await BleakScanner.find_device_by_address(args.address, timeout=15)
    if dev is None:
        sys.exit(f"{args.address} not found: is the clock on and advertising as 'Glance Z'?")
    cmds = []
    if args.remove is not None:
        cmds.append(bytes([2, args.remove]))
    if args.glow is not None:
        cmds.append(bytes([3, *args.glow]))
    if args.face is not None:
        cmds.append(bytes([4, args.face == "on"]))
    if args.brightness is not None:
        cmds.append(bytes([5, args.brightness]))
    if args.text:
        text = ascii_text(args.text)
        mid = args.id or (zlib.crc32(text.encode()) % 255 + 1)
        cmds.append(bytes([1, mid, *args.color, args.sound]) + text.encode())
    async with BleakClient(dev) as client:
        for cmd in cmds:
            try:
                await client.write_gatt_char(MSG_CHR, cmd, response=True)
            except Exception as e:
                sys.exit(f"refused ({e}). After an update BlueZ may cache the old services: "
                         f"'bluetoothctl remove {args.address}' and try again")
        n, *ids, last, ago = struct.unpack("<B4BBI", await client.read_gatt_char(MSG_CHR))
        print(f"unread: {n}" + (f" (ids {', '.join(str(i) for i in ids[:n])})" if n else ""))
        if last:
            print(f"last answered: id {last}, {ago} s ago")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("text", nargs="?", help="what to show")
    p.add_argument("--color", type=color, default=COLORS["cyan"])
    p.add_argument("--sound", type=sound, default=0xFE, help="stock's sound N, beep or none")
    p.add_argument("--id", type=an_id, help="1-255; the same id replaces the message")
    p.add_argument("--remove", type=an_id, help="take message ID off (all: every one)")
    p.add_argument("--glow", type=color, help="the steady status colour (off: none)")
    p.add_argument("--face", choices=("on", "off"))
    p.add_argument("--brightness", type=level, metavar="0-128|auto")
    p.add_argument("--address", default=FAMILY_CLOCK)
    asyncio.run(main(p.parse_args()))
