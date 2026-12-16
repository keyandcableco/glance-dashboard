"""Borrow a clock on our firmware from the bridge, for a script that needs its one Bluetooth link.

glanced (zclock.py) holds the family clock's link all the time. The firmware takes one link, so a
script can't reach the clock while glanced has it. With `with borrowed(address):` the script leaves a
hold file in $XDG_RUNTIME_DIR, named for the clock and its pid, and touches it every TOUCH_S; glanced
lets go within a few seconds and takes the clock back once no hold file is fresh (younger than
zclock.HOLD_FRESH_S) with its pid alive, so a killed script can't keep the clock away for long.
"""
import contextlib
import os
import subprocess
import threading
import time
from pathlib import Path

TOUCH_S = 30


def hold_dir():
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def hold_name(address):
    return f"glance-hold-{address.replace(':', '').upper()}"


def linked(address):
    """Whether BlueZ has a link to the clock (glanced's, until it lets go)."""
    try:
        out = subprocess.run(["bluetoothctl", "info", address], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "Connected: yes" in out


@contextlib.contextmanager
def borrowed(address, wait_s=40):
    """Hold the clock for the with-block. SystemExit if glanced still has it after wait_s."""
    folder = hold_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{hold_name(address)}.{os.getpid()}"
    path.touch()
    done = threading.Event()

    def keep_fresh():
        while not done.wait(TOUCH_S):
            path.touch()
    threading.Thread(target=keep_fresh, daemon=True).start()
    try:
        if linked(address):
            print("asking glanced to let go of the clock...", flush=True)
            end = time.monotonic() + wait_s
            while linked(address):
                if time.monotonic() > end:
                    raise SystemExit(f"glanced still holds the clock after {wait_s} s: "
                                     "see journalctl --user -u glanced")
                time.sleep(1)
            time.sleep(3)  # glanced may be mid-connect: it lets go again right after
        yield
    finally:
        done.set()
        path.unlink(missing_ok=True)
