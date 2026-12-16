#!/usr/bin/env python3
"""Run the countdown timer and the stopwatch on a Glance Clock with our Zephyr app (0.7.0+).

usage: ~/.venvs/smp/bin/python glance_timer.py [WHAT] [--sound N|beep] [--address ADDRESS]
WHAT is a time for the countdown (90s, 5m, 1h30m, 25 = minutes, 1:30 = 1 min 30 s), or one of:
  cancel        stop the countdown (or answer it, once it's ringing)
  start         start the stopwatch (again: restart it from zero)
  stop          stop the stopwatch (it stays shown 10 minutes)
  clear         take the stopwatch off
With nothing, prints what's running. --sound sets the countdown's sound (stock's sound N, see
glance_sound.py, or a beep). Holding the clock's side button a second also starts and stops the
stopwatch; a press answers a ringing countdown. ADDRESS defaults to the family clock.
"""
import argparse
import asyncio
import re
import struct
import sys

from bleak import BleakClient, BleakScanner

TIMERS_CHR = "3c0a1f51-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"
WORDS = {"cancel": b"\x05", "start": b"\x02", "stop": b"\x03", "clear": b"\x04"}


def what(text):
    t = text.strip().lower()
    if t in WORDS:
        return WORDS[t]
    m = re.fullmatch(r"(\d+):([0-5]\d)", t)
    if m:
        secs = int(m[1]) * 60 + int(m[2])
    elif re.fullmatch(r"\d+", t):
        secs = int(t) * 60
    else:
        m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", t)
        if not m or not any(m.groups()):
            raise argparse.ArgumentTypeError(
                f"{text!r}: give a time (90s, 5m, 1h30m, 25, 1:30) or cancel/start/stop/clear")
        h, mi, s = (int(x or 0) for x in m.groups())
        secs = h * 3600 + mi * 60 + s
    if not 1 <= secs <= 24 * 3600:
        raise argparse.ArgumentTypeError(f"{text!r}: from 1 second to 24 hours")
    return b"\x01" + struct.pack("<I", secs)


def sound(text):
    if text.lower() == "beep":
        return 0xFF
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r}: a sound number or 'beep'")
    if not 0 <= n < 0xFF:
        raise argparse.ArgumentTypeError(f"{text!r}: a sound number or 'beep'")
    return n


def span(s):
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


async def main(args):
    dev = await BleakScanner.find_device_by_address(args.address, timeout=15)
    if dev is None:
        sys.exit(f"{args.address} not found: is the clock on and advertising as 'Glance Z'?")
    async with BleakClient(dev) as client:
        for cmd in ([args.what] if args.what else []) + (
                [bytes([6, args.sound])] if args.sound is not None else []):
            try:
                await client.write_gatt_char(TIMERS_CHR, cmd, response=True)
            except Exception as e:
                sys.exit(f"refused ({e}): is the time set (glance_settime.py)? After an update "
                         f"BlueZ may cache the old services: 'bluetoothctl remove {args.address}'")
        left, flags, el, snd = struct.unpack("<IBIB", await client.read_gatt_char(TIMERS_CHR))
        if flags & 2:
            print("countdown: done, ringing (press the button, or 'cancel')")
        elif flags & 1:
            print(f"countdown: {span(left)} left")
        else:
            print("countdown: none")
        if flags & 4:
            print(f"stopwatch: {span(el)}" + (" and running" if flags & 8 else ", stopped"))
        else:
            print("stopwatch: none")
        print(f"countdown sound: {'beep' if snd == 0xFF else snd}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("what", nargs="?", type=what, help="a time, or cancel/start/stop/clear")
    p.add_argument("--sound", type=sound, help="the countdown's sound: N or beep")
    p.add_argument("--address", default=FAMILY_CLOCK)
    asyncio.run(main(p.parse_args()))
