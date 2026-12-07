#!/usr/bin/env python3
"""Put a Glance-signed firmware package on a Glance Clock from a Linux computer, over Bluetooth (Nordic Secure
DFU), without a phone or a Nordic dongle.

    .venv/bin/python glance_dfu.py info  PACKAGE.zip            what the package holds (no Bluetooth)
    .venv/bin/python glance_dfu.py check [--addr ADDR]           link to the clock, read its firmware version and
                                                                 look for its update service; writes nothing
    .venv/bin/python glance_dfu.py flash PACKAGE.zip [--addr ADDR] --yes

ADDR defaults to the first clock in config.toml. The packages are Glance's own, in Hypfer's glance-clock-assets
repository (firmwares/); the clock takes nothing that isn't signed by Glance. A factory reset puts the clock back
on its factory firmware (1.4.47 on hardware 6.1), which refuses several of the bridge's screens; this puts 1.6.7
back. Stop the bridge first (`systemctl --user stop glanced`): it holds the link and would fight for it. Keep the
clock on USB power. Seen working on 2026-12-07: hardware 6.1, 1.4.47 to 1.6.7, about two minutes, pairing kept.

How it goes (Nordic's Secure DFU, as nRF Toolbox does it):
1. On the clock's app, the buttonless service 8e400001-... (notify, write): notifications on, write 0x01; it
   answers 20 01 01 and restarts into its bootloader, which advertises the Secure DFU service FE59 (named DfuTarg,
   usually at the clock's address + 1).
2. For each part, in the manifest's order (softdevice_bootloader before application): the init packet (.dat,
   signed by Glance) as a command object, then the image (.bin) in data objects of the bootloader's max size,
   each checked with CRC-32 before it's executed. The bootloader refuses anything not signed by Glance.
3. After the last part the clock restarts into the new firmware. It will need pairing again (with the passkey)
   if the update dropped its bonds.

Packet receipts are off (PRN 0); instead the CRC is asked for about every CHECK_BYTES, which both checks the
data and keeps the laptop from running ahead of the bootloader. A run that stops part way can be started again:
the bootloader keeps what it has checked, and this picks up from there.
"""
import argparse
import asyncio
import binascii
import contextlib
import json
import struct
import subprocess
import sys
import time
import zipfile

BUTTONLESS = "8e400001-f315-4f60-9fb8-838830daea50"
DFU_SERVICE = "0000fe59-0000-1000-8000-00805f9b34fb"
CONTROL = "8ec90001-f315-4f60-9fb8-838830daea50"
PACKET = "8ec90002-f315-4f60-9fb8-838830daea50"
FIRMWARE_REV = "00002a26-0000-1000-8000-00805f9b34fb"
HARDWARE_REV = "00002a27-0000-1000-8000-00805f9b34fb"
SOFTWARE_REV = "00002a28-0000-1000-8000-00805f9b34fb"

OP_CREATE, OP_PRN, OP_CRC, OP_EXECUTE, OP_SELECT = 0x01, 0x02, 0x03, 0x04, 0x06
RESPONSE, SUCCESS, EXTENDED = 0x60, 0x01, 0x0B
COMMAND, DATA = 0x01, 0x02
CHECK_BYTES = 1024  # a CRC check about every this many bytes (every 51 packets of 20 B, 4 of 244 B)
DONE_ALREADY = (0x05, 0x08, 0x0A)  # what an execute of an object executed before may answer, by SDK version
TIMEOUT_S = 15
EXECUTE_TIMEOUT_S = 30  # executing an object writes flash
ORDER = ("softdevice_bootloader", "softdevice", "bootloader", "application")  # nRF Toolbox's order

RESULTS = {0x00: "invalid opcode", 0x02: "opcode not supported", 0x03: "invalid parameter",
           0x04: "insufficient resources", 0x05: "invalid object", 0x07: "unsupported type",
           0x08: "operation not permitted", 0x0A: "operation failed", 0x0B: "extended error"}
EXTENDED_ERRORS = {0x00: "no error", 0x01: "invalid error code", 0x02: "wrong command format",
                   0x03: "unknown command", 0x04: "init command invalid", 0x05: "firmware version too low",
                   0x06: "wrong hardware version", 0x07: "wrong SoftDevice version", 0x08: "signature missing",
                   0x09: "wrong hash type", 0x0A: "hash failed", 0x0B: "wrong signature type",
                   0x0C: "signature check failed (not signed by Glance?)", 0x0D: "not enough space"}


class DfuError(Exception):
    pass


class NoAnswer(DfuError):
    pass


def crc32(data):
    return binascii.crc32(data) & 0xFFFFFFFF


def parts(zip_path):
    """The package's parts in flashing order: [(kind, init packet, image)]."""
    with zipfile.ZipFile(zip_path) as z:
        manifest = json.loads(z.read("manifest.json"))["manifest"]
        unknown = set(manifest) - set(ORDER)
        if unknown:
            raise DfuError(f"package has parts this doesn't know: {sorted(unknown)}")
        return [(kind, z.read(manifest[kind]["dat_file"]), z.read(manifest[kind]["bin_file"]))
                for kind in ORDER if kind in manifest]


class Dfu:
    """The Secure DFU exchange over a transport: write_control (with response), write_packet (without), and every
    control-point notification handed to on_notify. Kept apart from Bluetooth so it can be tested on a stand-in."""

    def __init__(self, write_control, write_packet, packet_size, say=print):
        self.write_control = write_control
        self.write_packet = write_packet
        self.packet_size = packet_size
        self.say = say
        self.answers = asyncio.Queue()

    def on_notify(self, data):
        self.answers.put_nowait(bytes(data))

    async def request(self, payload, timeout=TIMEOUT_S, allow=()):
        """Send one control-point request; its answer's bytes after the result. allow: results taken as done."""
        op = payload[0]
        while not self.answers.empty():  # nothing left over from before belongs to this request
            self.say(f"  (dropped a stray answer {self.answers.get_nowait().hex()})")
        await self.write_control(bytes(payload))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            try:
                if left <= 0:
                    raise asyncio.TimeoutError
                answer = await asyncio.wait_for(self.answers.get(), left)
            except asyncio.TimeoutError:
                raise NoAnswer(f"no answer to request {op:#04x} in {timeout} s") from None
            if len(answer) < 3 or answer[0] != RESPONSE or answer[1] != op:
                self.say(f"  (dropped an answer to something else: {answer.hex()})")
                continue
            result = answer[2]
            if result == SUCCESS or result in allow:
                return answer[3:]
            if result == EXTENDED and len(answer) > 3:
                raise DfuError(f"request {op:#04x} refused: {EXTENDED_ERRORS.get(answer[3], hex(answer[3]))}")
            raise DfuError(f"request {op:#04x} refused: {RESULTS.get(result, hex(result))}")

    async def select(self, kind):
        max_size, offset, crc = struct.unpack("<III", (await self.request([OP_SELECT, kind]))[:12])
        return max_size, offset, crc

    async def checksum(self):
        offset, crc = struct.unpack("<II", (await self.request([OP_CRC]))[:8])
        return offset, crc

    async def send(self, data, start):
        """Write data as packets; the CRC is checked every CHECK_EVERY packets and at the end, against everything
        from the image's start (start = where data begins in it)."""
        sent = 0
        every = max(4, CHECK_BYTES // self.packet_size)
        for n, i in enumerate(range(0, len(data), self.packet_size), 1):
            chunk = data[i:i + self.packet_size]
            await self.write_packet(chunk)
            sent += len(chunk)
            if n % every == 0 and sent < len(data):
                await self.check(start + sent)
        await self.check(start + sent)

    async def check(self, expected_offset):
        offset, crc = await self.checksum()
        if offset != expected_offset or crc != crc32(self.image[:offset]):
            raise CrcMismatch(offset, expected_offset)

    async def put_object(self, kind, data, start, last=False, max_tries=3):
        """Create one object of data at start in the image, send it, check it and execute it. last: the image's
        last object, after whose execute the bootloader validates the part and restarts, so a missing answer or a
        dropped link then means it's restarting, not a failure (everything was CRC-checked already)."""
        for attempt in range(1, max_tries + 1):
            await self.request([OP_CREATE, kind] + list(struct.pack("<I", len(data))))
            try:
                await self.send(data, start)
            except CrcMismatch as e:
                self.say(f"  CRC check failed at {e.offset} (expected {e.expected}); sending that object again"
                         f" ({attempt}/{max_tries})")
                continue
            await self.execute(last)
            return
        raise DfuError(f"an object at {start} failed its CRC check {max_tries} times")

    async def execute(self, last=False, allow=()):
        try:
            await self.request([OP_EXECUTE], timeout=EXECUTE_TIMEOUT_S, allow=allow)
        except NoAnswer:
            if not last:
                raise
            self.say("  no answer to the last execute; it's restarting")
        except DfuError:
            raise  # refused: a real failure (a bad signature shows here for the image's last object)
        except Exception as e:  # the link dropped
            if not last:
                raise
            self.say(f"  the link dropped after the last execute ({type(e).__name__}); it's restarting")

    async def send_part(self, init, image, label=""):
        """One part: its init packet, then its image. Picks up where an earlier run stopped."""
        await self.request([OP_PRN, 0, 0])
        # init packet
        self.image = init
        max_size, offset, crc = await self.select(COMMAND)
        if offset == len(init) and crc == crc32(init):
            self.say(f"{label}: init packet already there")
            await self.execute(allow=DONE_ALREADY)  # executed already: its refusal is fine
        else:
            if len(init) > max_size:
                raise DfuError(f"init packet is {len(init)} B, the bootloader takes {max_size}")
            await self.put_object(COMMAND, init, 0)
            self.say(f"{label}: init packet accepted (signature and versions checked)")
        # image
        self.image = image
        max_size, offset, crc = await self.select(DATA)
        start = 0
        if offset:
            if offset > len(image) or crc != crc32(image[:offset]):
                raise DfuError(f"the bootloader holds {offset} B that don't match this image; not going on")
            if offset % max_size == 0 or offset == len(image):  # a whole object: executed already, or not yet
                await self.execute(last=offset == len(image), allow=DONE_ALREADY)
                start = offset
            else:  # a partial object: it's sent again
                start = offset - offset % max_size
            self.say(f"{label}: picking up at {start} of {len(image)} B")
        t0 = time.monotonic()
        for at in range(start, len(image), max_size):
            await self.put_object(DATA, image[at:at + max_size], at, last=at + max_size >= len(image))
            done = min(at + max_size, len(image))
            self.say(f"{label}: {done}/{len(image)} B ({100 * done // len(image)}%), {time.monotonic() - t0:.0f} s")


class CrcMismatch(Exception):
    def __init__(self, offset, expected):
        super().__init__(f"CRC mismatch at {offset}")
        self.offset, self.expected = offset, expected


# ----- Bluetooth -----

def glanced_running():
    """The bridge as the systemd user unit glanced (contrib/glanced.service). One started any other way isn't
    seen: stop it by hand first."""
    try:
        out = subprocess.run(["systemctl", "--user", "is-active", "glanced"], capture_output=True, text=True).stdout
    except OSError:  # no systemd
        return False
    return out.strip() == "active"


def plus_one(addr):
    n = (int(addr.replace(":", ""), 16) + 1) & 0xFFFFFFFFFFFF
    return ":".join(f"{n:012X}"[i:i + 2] for i in range(0, 12, 2))


def forget(address):
    """Drop BlueZ's record of the bootloader's address (never the clock's own, which holds its pairing), so its
    services are found afresh: a new bootloader can have a different attribute table, and BlueZ caches by address."""
    subprocess.run(["bluetoothctl", "remove", address], capture_output=True, timeout=10)


async def find_bootloader(addr, timeout=40):
    """The clock in its bootloader: advertising FE59 (or named DfuTarg) at its address + 1, or its own. Another
    device's bootloader nearby is never taken. None if it isn't seen in timeout s."""
    from bleak import BleakScanner
    wanted = (plus_one(addr), addr.upper())
    found = {}

    def seen(device, adv):
        uuids = [u.lower() for u in adv.service_uuids or []]
        if DFU_SERVICE in uuids or (adv.local_name or device.name or "") == "DfuTarg":
            found[device.address.upper()] = device

    async with BleakScanner(seen):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for a in wanted:
                if a in found:
                    return found[a]
            await asyncio.sleep(0.5)
    if found:
        print(f"  (other devices' bootloaders seen, left alone: {sorted(found)})")
    return None


async def packet_size_of(client):
    try:
        await client._backend._acquire_mtu()  # BlueZ only learns the MTU this way (bleak's own warning says so)
    except Exception:
        pass
    mtu = client.mtu_size or 23
    print(f"  link MTU {mtu}")
    return max(20, min(mtu - 3, 244))


async def check(addr):
    from bleak import BleakClient
    async with BleakClient(addr) as c:
        fw = (await c.read_gatt_char(FIRMWARE_REV)).decode(errors="replace")
        hw = (await c.read_gatt_char(HARDWARE_REV)).decode(errors="replace")
        sw = (await c.read_gatt_char(SOFTWARE_REV)).decode(errors="replace")
        has = any(ch.uuid == BUTTONLESS for s in c.services for ch in s.characteristics)
        print(f"{addr}: hardware {hw}, firmware {fw}, software id {sw} (a package's file name starts with the"
              f" software id of the clock it's for), update service {'there' if has else 'MISSING'}")
        print(f"packets would be {await packet_size_of(c)} B")


async def enter_bootloader(addr):
    """Ask the clock's app to restart into its bootloader. A link that drops once 0x01 is written means it did."""
    from bleak import BleakClient
    answer = asyncio.Queue()
    c = BleakClient(addr)
    try:
        await c.connect()
    except Exception as e:
        raise DfuError(f"couldn't link to the clock at {addr} ({type(e).__name__}: {e}); on 1.4.47 it may need"
                       " a short press of its button first") from e
    try:
        fw = (await c.read_gatt_char(FIRMWARE_REV)).decode(errors="replace")
        print(f"clock on firmware {fw}; asking it to restart into its bootloader")
        await c.start_notify(BUTTONLESS, lambda _, d: answer.put_nowait(bytes(d)))
        try:
            await c.write_gatt_char(BUTTONLESS, b"\x01", response=True)
            a = await asyncio.wait_for(answer.get(), 10)
            print(f"  it answered {a.hex()}")
            if a[:2] == b"\x20\x01" and len(a) > 2 and a[2] != 0x01:
                raise DfuError(f"the clock refused to enter its bootloader ({a.hex()})")
        except DfuError:
            raise
        except asyncio.TimeoutError:
            print("  no answer (it may have restarted at once)")
        except Exception as e:  # the link dropped as it restarted
            print(f"  the link dropped ({type(e).__name__}): restarting")
    finally:
        with contextlib.suppress(Exception):
            await c.disconnect()
    await asyncio.sleep(2)


async def flash_part(addr, kind, init, image, timeout=40):
    from bleak import BleakClient
    target = await find_bootloader(addr, timeout)
    if target is None:
        raise DfuError(f"the clock's bootloader wasn't seen in {timeout} s")
    print(f"bootloader at {target.address} ({target.name})")
    async with BleakClient(target) as c:
        size = await packet_size_of(c)
        dfu = Dfu(lambda d: c.write_gatt_char(CONTROL, d, response=True),
                  lambda d: c.write_gatt_char(PACKET, d, response=False), size)
        await c.start_notify(CONTROL, lambda _, d: dfu.on_notify(d))
        print(f"{kind}: {len(image)} B in {size}-B packets")
        try:
            await dfu.send_part(init, image, kind)
        except DfuError:
            raise
        except Exception as e:  # a dropped link or a timeout part way: the next run picks up from there
            raise DfuError(f"{type(e).__name__}: {e}") from e
    print(f"{kind}: done; the clock restarts")


async def flash(zip_path, addr):
    """All the package's parts. A run that stopped part way finds the clock still in its bootloader and goes on
    there; only a clock that isn't in it is asked to restart into it."""
    todo = parts(zip_path)
    if plus_one(addr) != addr.upper():
        forget(plus_one(addr))
    if await find_bootloader(addr, timeout=8):
        print("the clock is in its bootloader already (an earlier run): going on there")
    else:
        await enter_bootloader(addr)
    for n, (kind, init, image) in enumerate(todo):
        if n:  # after a part the clock restarts into its (new) bootloader, which copies itself into place first
            print("waiting for the clock's bootloader to come back (up to 2 min)")
            forget(plus_one(addr))
            await asyncio.sleep(10)
        # a part already on the clock goes quickly: its init packet and image are found there and only executed
        await flash_part(addr, kind, init, image, timeout=120 if n else 40)
    print("All parts sent. The clock should restart on the new firmware; pair it again with the passkey if needed,"
          " then start glanced (systemctl --user start glanced).")


def info(zip_path):
    for kind, init, image in parts(zip_path):
        print(f"{kind}: init packet {len(init)} B, image {len(image)} B, CRC {crc32(image):08x}")


def default_address():
    try:
        import config
        return config.default_address()
    except Exception:
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("action", choices=["info", "check", "flash"])
    p.add_argument("package", nargs="?", help="the firmware zip (info, flash)")
    p.add_argument("--addr", help="the clock's Bluetooth address (default: the first clock in config.toml)")
    p.add_argument("--yes", action="store_true", help="flash: really do it")
    a = p.parse_args()
    if a.action in ("info", "flash") and not a.package:
        p.error(f"{a.action} needs the firmware zip")
    if a.action == "info":
        info(a.package)
        return
    addr = (a.addr or default_address() or "").upper()
    if not addr:
        p.error("give the clock's address with --addr (none in config.toml)")
    if glanced_running():
        sys.exit("glanced is running; stop it first (systemctl --user stop glanced)")
    if a.action == "check":
        asyncio.run(check(addr))
        return
    zip_path = a.package
    info(zip_path)
    if not a.yes:
        sys.exit("Not flashed: add --yes to put this on the clock.")
    try:
        asyncio.run(flash(zip_path, addr))
    except DfuError as e:
        sys.exit(f"Stopped: {e}\nRun the same command again to pick up where it stopped.")


if __name__ == "__main__":
    main()
