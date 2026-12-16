#!/usr/bin/env python3
"""Pair the stock Glance clock again after a hang: .venv/bin/python repair_stock_clock.py [--addr ADDR]

On 12-06, 12-13 and 12-15 the stock shop clock (F2:6C:C2:B4:32:4A, firmware 1.6.7) went dark and came back
without its pairing, advertising as "TOZO-T10", once with its settings wiped. This runs the fix from those
mornings, asking before each step that changes something:

  1. stops glanced if glanced drives this clock (and starts it again at the end, whatever happens);
  2. removes the laptop's old pairing with the clock (with it in place a scan doesn't even see the clock);
  3. pairs again with a passkey: the clock shows six digits on its face, and you type them here;
  4. trusts it, then reads its firmware (1.6.7 expected; anything else means it was reset or updated);
  5. reads its settings and, if a hang wiped them, fills in the shop's (full brightness, no night mode, quiet
     hours 23 to 4, 24-hour time, no date), keeping any the clock still has.

A factory reset is only for when the firmware changed or the pairing keeps failing. The clock gets its time
from glanced, so it stays dark or keeps "reaching for the time" until glanced drives it (its address in
config.toml).
"""
import argparse
import asyncio
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "glance"))

STOCK_ADDR = "F2:6C:C2:B4:32:4A"
EXPECTED_FIRMWARE = "1.6.7"
SETTINGS = bytes([5, 0, 0, 0])
SCAN_S = 45
PAIR_S = 40
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x01\x02]")

PASSKEY_ASKED = r"Enter passkey"
PAIRED = r"Pairing successful"
PAIR_FAILED = r"Failed to pair[^\n]*"
TRUSTED = r"trust succeeded"


def clean(text):
    """bluetoothctl's output without its colours, prompt-redraw markers and carriage returns."""
    return ANSI.sub("", text).replace("\r", "\n")


def device_pattern(addr):
    """A line naming the clock during a scan, e.g. '[NEW] Device F2:6C:C2:B4:32:4A TOZO-T10'; group 1 is the
    rest of the line (its name, or what changed)."""
    return rf"Device {re.escape(addr)}\b([^\n]*)"


class Bluetoothctl:
    """An interactive bluetoothctl fed line by line, its output collected by a thread. The passkey question ends
    without a newline, so output is read in chunks, not lines."""

    def __init__(self, cmd=("bluetoothctl",)):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.raw = ""
        self.buf = ""
        self.cursor = 0
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        fd = self.p.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:  # cleaned whole, so a colour code split across two reads is still removed
                self.raw += chunk.decode(errors="replace")
                self.buf = clean(self.raw)

    def send(self, line):
        self.p.stdin.write((line + "\n").encode())
        self.p.stdin.flush()

    def wait_for(self, patterns, timeout):
        """Wait for the first of patterns in the output since the last match; returns (index, match) and moves
        past it, or None after timeout seconds or once bluetoothctl has quit."""
        end = time.monotonic() + timeout
        while True:
            with self.lock:
                text = self.buf[self.cursor:]
                hits = [(m.start(), i, m) for i, p in enumerate(patterns) if (m := re.search(p, text))]
                if hits:
                    _, i, m = min(hits, key=lambda h: h[0])
                    self.cursor += m.end()
                    return i, m
            if time.monotonic() > end or (self.p.poll() is not None and not self.reader.is_alive()):
                return None
            time.sleep(0.1)

    def tail(self, n=15):
        with self.lock:
            lines = [ln for ln in self.buf.splitlines() if ln.strip()]
        return "\n".join(lines[-n:])

    def close(self):
        try:
            self.send("quit")
            self.p.wait(5)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            self.p.kill()
            self.p.wait()
        self.reader.join(2)
        for f in (self.p.stdin, self.p.stdout):
            try:
                f.close()
            except OSError:
                pass


def ask(question):
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def glanced_active():
    """Running, or starting or restarting (a restart loop after a hang still grabs the clock)."""
    return run(["systemctl", "--user", "is-active", "glanced"]).stdout.strip() not in ("inactive", "failed",
                                                                                      "unknown", "")


def glanced_drives(addr):
    """Whether config.toml has a clock at addr, i.e. glanced holds a link to it."""
    try:
        import config
        clocks = config.load()["clocks"].values()
    except (Exception, SystemExit):  # no config, or one that doesn't parse
        return False
    return any(str(c.get("address", "")).upper() == addr for c in clocks)


def is_paired(addr):
    return "Paired: yes" in run(["bluetoothctl", "info", addr]).stdout


def read_passkey():
    """The six digits on the clock's face, or None to give up."""
    while True:
        code = input("Type the six digits shown on the clock (Enter alone gives up): ").strip()
        if not code:
            return None
        if re.fullmatch(r"\d{6}", code):
            return code
        print("  That isn't six digits.")


def pair(addr, bt):
    """Pair with the passkey; True once bluetoothctl says it worked and the clock is trusted."""
    for line in ("agent off", "agent KeyboardDisplay", "default-agent", "scan on"):
        bt.send(line)
        time.sleep(0.5)
    print(f"Looking for the clock (up to {SCAN_S} s)...")
    seen = bt.wait_for([device_pattern(addr)], SCAN_S)
    if not seen:
        print("The clock isn't advertising. If its face is dark, give the side button a short press, then run this"
              " again.")
        return False
    print(f"  found it:{seen[1].group(1).rstrip()}")
    bt.send(f"pair {addr}")
    got = bt.wait_for([PASSKEY_ASKED, PAIRED, PAIR_FAILED], PAIR_S)
    if got is None:
        print("No answer to the pairing request.")
        return False
    if got[0] == 1:
        print("Warning: it paired without asking for a passkey. A pairing like that dropped on the first command"
              " before; if the clock won't take commands, run this again.")
    elif got[0] == 2:
        print(f"Pairing failed: {got[1].group(0)}")
        return False
    else:
        code = read_passkey()
        if code is None:
            print("Gave up on the passkey.")
            return False
        bt.send(code)
        got = bt.wait_for([PAIRED, PAIR_FAILED], PAIR_S)
        if got is None or got[0] == 1:
            print(f"Pairing failed: {got[1].group(0) if got else 'no answer after the passkey'}")
            return False
    print("Paired.")
    bt.send(f"trust {addr}")
    if not bt.wait_for([TRUSTED], 10):
        print("Couldn't mark it trusted; bluetoothctl's last lines:\n" + bt.tail())
        return False
    print("Trusted.")
    bt.send("scan off")
    bt.send(f"disconnect {addr}")
    time.sleep(2)
    return True


def shop_settings(pb):
    """The shop's settings, as written after the 12-14 hang wiped them (brightness 0x1EDCFF read back as 255,
    full, on 1.6.7)."""
    s = pb.Settings()
    s.nightModeEnabled = False
    s.dateFormat = pb.Settings.DateDisabled
    s.pointsAlwaysEnabled = False
    s.displayBrightness = 0x1EDCFF
    s.timeModeEnable = True
    s.timeFormat12 = False
    s.dnd.recurring = True
    s.dnd.fromHour = 23
    s.dnd.tillHour = 4
    return s


def one_line(msg):
    return str(msg).replace("\n", " ").strip() or "(empty)"


async def check_clock(addr, may_write):
    """Read the firmware and settings over a fresh link; write the shop's settings if they were wiped."""
    from bleak import BleakClient

    import glance_pb2 as pb
    from glance import CHAR
    from glance_dfu import FIRMWARE_REV

    for attempt in range(1, 4):
        try:
            async with BleakClient(addr, timeout=20) as c:
                fw = (await c.read_gatt_char(FIRMWARE_REV)).decode(errors="replace").strip()
                print(f"Firmware {fw}" + ("" if fw == EXPECTED_FIRMWARE else
                                          f": NOT {EXPECTED_FIRMWARE}, so it was reset or updated. Check before"
                                          " leaving it on the wall."))
                s = pb.Settings()
                s.MergeFromString(await c.read_gatt_char(CHAR))
                missing = s.FindInitializationErrors()
                if not missing:
                    print(f"Settings intact: {one_line(s)}")
                    return True
                print(f"Settings wiped (missing {', '.join(missing)}).")
                if not may_write:
                    print("  Left as they are (--no-settings).")
                    return True
                full = shop_settings(pb)
                full.MergeFrom(s)  # what the clock kept wins; the shop's values fill only what's missing
                await c.write_gatt_char(CHAR, SETTINGS + full.SerializeToString(), response=True)
                r = pb.Settings()
                r.MergeFromString(await c.read_gatt_char(CHAR))
                print(f"  Filled in the shop's settings; they read back: {one_line(r)}")
                return True
        except Exception as e:  # bleak raises several kinds for a link that won't come up
            print(f"  Couldn't link to the clock (try {attempt} of 3): {type(e).__name__}: {e}")
            await asyncio.sleep(3)
    return False


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--addr", default=STOCK_ADDR, help=f"the clock's Bluetooth address (default {STOCK_ADDR})")
    p.add_argument("--no-settings", action="store_true", help="only read the settings, never write them")
    a = p.parse_args()
    addr = a.addr.upper()

    stopped = False
    try:
        if glanced_drives(addr) and glanced_active():
            if not ask(f"glanced is driving {addr}, so it has to stop while the clock pairs. Stop it?"):
                sys.exit("Left as it was.")
            r = run(["systemctl", "--user", "stop", "glanced"])
            if r.returncode:
                sys.exit(f"Couldn't stop glanced: {r.stderr.strip()}")
            stopped = True
            print("Stopped glanced; it starts again at the end.")

        if is_paired(addr):
            if not ask(f"The laptop still has its old pairing with {addr}. Remove it?"):
                sys.exit("Left as it was.")
            r = run(["bluetoothctl", "remove", addr])
            print(r.stdout.strip() or r.stderr.strip())

        bt = Bluetoothctl()
        try:
            ok = pair(addr, bt)
        finally:
            bt.close()
        if not ok:
            sys.exit(1)
        if not asyncio.run(check_clock(addr, not a.no_settings)):
            sys.exit("Paired, but couldn't read the firmware and settings. Run it again with the clock near the"
                     " laptop.")
        if not glanced_drives(addr):
            print(f"Note: config.toml has no clock at {addr}, so glanced won't give it the time.")
    finally:
        if stopped:
            r = run(["systemctl", "--user", "start", "glanced"])
            print("Started glanced again." if r.returncode == 0 else
                  f"Couldn't start glanced: {r.stderr.strip()}. Start it: systemctl --user start glanced")


if __name__ == "__main__":
    main()
