#!/usr/bin/env python3
"""Update a Glance Clock running our Zephyr app over Bluetooth, in one go: no SWD probe needed.

usage: ~/.venvs/smp/bin/python glance_update.py [--build] [PATH] [--address ADDRESS]

PATH is a build folder (default firmware/zephyr/build) or a zephyr.signed.bin. With --build, runs
build.sh into that folder first (it needs the signing key in ~/glance-clock-swd/keys).

Then it sends the image with smpmgr, marked for a test boot. MCUboot swaps it in, and the app
confirms itself after a minute with Bluetooth up and its heartbeat fresh (0.6.1+). If it doesn't,
it resets itself at 2 minutes (or the watchdog resets it) and MCUboot swaps the old one back. The script waits for the clock to come back and says which image runs and whether it's
confirmed. The time and the hands' position live in retained RAM and come through (0.5.0+); the
time falls behind by the swap's length (about 13 s), so the script sets it again afterwards.
glanced, which holds the family clock's link, lets go of it while this runs (zhold.py).
"""
import argparse
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

import zhold

HERE = Path(__file__).resolve().parent
SMPMGR = Path.home() / ".venvs/smp/bin/smpmgr"
FAMILY_CLOCK = "F6:E0:EB:4A:DC:85"
IMAGE_MAGIC = 0x96F3B83D


def image_info(path):
    """(version as smpmgr prints it, SHA-256 hash as hex) from a signed MCUboot image."""
    data = path.read_bytes()
    magic, _, hdr_size, prot_size, img_size = struct.unpack_from("<IIHHI", data, 0)
    if magic != IMAGE_MAGIC:
        sys.exit(f"{path} isn't a signed MCUboot image (want zephyr.signed.bin)")
    major, minor, rev = struct.unpack_from("<BBH", data, 20)
    at = hdr_size + img_size + prot_size          # the unprotected TLVs follow any protected ones
    tlv_magic, tlv_len = struct.unpack_from("<HH", data, at)
    if tlv_magic != 0x6907:
        sys.exit(f"{path}: no MCUboot TLV area where expected")
    end, at = at + tlv_len, at + 4
    while at + 4 <= end:
        t, n = struct.unpack_from("<HH", data, at)
        if t == 0x10:                             # IMAGE_TLV_SHA256
            return f"{major}.{minor}.{rev}", data[at + 4:at + 4 + n].hex().upper()
        at += 4 + n
    sys.exit(f"{path}: no SHA-256 in its TLVs")


def smp(address, *args, timeout=90):
    cmd = [str(SMPMGR), "--ble", address, "--timeout", "10", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def slot0(address):
    """(version, hash, confirmed) of the running image, or None if the clock didn't answer."""
    try:
        rc, out = smp(address, "image", "state-read", timeout=60)
    except subprocess.TimeoutExpired:
        return None
    m = re.search(r"slot=0,\s*version='([^']*)'.*?HashBytes\(\s*'([0-9A-Fa-f]+)'.*?"
                  r"confirmed=(True|False)", out, re.S)
    return (m.group(1), m.group(2).upper(), m.group(3) == "True") if m else None


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("path", nargs="?", default=str(HERE / "build"),
                   help="build folder or zephyr.signed.bin (default firmware/zephyr/build)")
    p.add_argument("--build", action="store_true", help="run build.sh into the build folder first")
    p.add_argument("--address", default=FAMILY_CLOCK)
    a = p.parse_args()

    path = Path(a.path).expanduser().resolve()
    if a.build:
        if path.suffix == ".bin":
            sys.exit("--build wants a build folder, not a .bin")
        print(f"building into {path} ...")
        r = subprocess.run([str(HERE / "build.sh"), str(path)], capture_output=True, text=True)
        if r.returncode:
            sys.exit(r.stdout[-3000:] + r.stderr[-3000:] + "\nbuild failed")
    image = path if path.suffix == ".bin" else path / "app/zephyr/zephyr.signed.bin"
    if not image.is_file():
        sys.exit(f"no image at {image} (build first, or pass --build)")
    new, new_hash = image_info(image)

    with zhold.borrowed(a.address):  # glanced lets go of the clock meanwhile (zhold.py)
        send(a, image, new, new_hash)


def send(a, image, new, new_hash):
    before = slot0(a.address)
    if before is None:
        sys.exit(f"{a.address} didn't answer: is the clock on and advertising as 'Glance Z'?")
    if before[1] == new_hash:
        sys.exit(f"the clock already runs this image ({new})")
    print(f"clock runs {before[0]}{'' if before[2] else ' (not confirmed)'}; sending {new} "
          f"({image.stat().st_size // 1024} KB, about a minute) ...")
    try:
        rc, out = smp(a.address, "upgrade", str(image), timeout=900)
    except subprocess.TimeoutExpired:
        sys.exit("the upload took over 15 minutes and was stopped: the clock still runs "
                 + before[0] + " (an unfinished upload doesn't change it)")
    if rc:
        sys.exit(out[-2000:] + "\nupload failed: the clock still runs " + before[0])

    print("sent; the clock resets, MCUboot swaps the images, and the new one confirms itself "
          "after a healthy minute (about 2 minutes in all) ...")
    started = time.time()
    time.sleep(20)
    now, seen_new = None, False
    while time.time() < started + 380:
        now = slot0(a.address) or now
        if now is not None:
            seen_new |= now[1] == new_hash
            if now[1] == new_hash and now[2]:
                break                  # the new image runs, confirmed
            # The old one back: once we saw the new one run, or once its 2-minute deadline
            # (plus a swap) has surely passed.
            if now[1] != new_hash and (seen_new or time.time() > started + 180):
                break
        time.sleep(10)
    if now is None:
        sys.exit("the clock hasn't come back after 6 minutes: look at it (RTT over SWD, or "
                 "power it off and on)")
    version, h, confirmed = now
    if h == new_hash and confirmed:
        print(f"updated: the clock runs {new}, confirmed")
        try:
            r = subprocess.run([sys.executable, str(HERE / "glance_settime.py"), a.address],
                               capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            sys.exit("time not set again (timed out): run glance_settime.py")
        last = (r.stdout + r.stderr).strip().splitlines()
        if r.returncode:
            sys.exit((last[-1] if last else "") + "\ntime not set again: run glance_settime.py")
        print(last[-1] if last else "time set again")
    elif h == new_hash:
        print(f"the clock runs {new} but it hasn't confirmed itself: it should reset and MCUboot "
              f"put {before[0]} back; check again with smpmgr image state-read")
        sys.exit(1)
    else:
        print(f"the clock runs {version}: {new} didn't take, or was swapped back")
        sys.exit(1)


if __name__ == "__main__":
    main()
