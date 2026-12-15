#!/usr/bin/env python3
"""Write our own firmware onto the family Glance Clock's nRF52832 over SWD, or put its backup back.

    ~/.venvs/glance-swd/bin/python glance_flash.py write firmware/hello/hello.hex --backup DIR --yes
    ~/.venvs/glance-swd/bin/python glance_flash.py restore ~/glance-clock-swd/2026-12-15-family --yes
    ~/.venvs/glance-swd/bin/python glance_flash.py peek

write    erases the whole chip (flash and UICR) and writes an Intel hex image, then reads it back.
restore  the same with a glance_swd.py dump folder: its flash.bin and uicr.bin.
peek     reads the hello firmware's status block in RAM (read-only, through glance_swd.py).

This one erases and writes, unlike glance_swd.py, which stays strictly read-only. Before anything is
written, a read-only check (glance_swd.py's) must find:
  - an unlocked, non-hardened nRF52832 with 512 KB of flash,
  - the family clock (FICR Bluetooth address = config.toml's family clock); never the shop clock,
  - the backup folder named on the command line: of this very chip, SHA256SUMS listing and matching
    flash.bin, uicr.bin and info.json, not torn between its two reads, not blank,
  - an image that stays inside flash and UICR, has a sane vector table, and leaves UICR.APPROTECT erased.
Without --yes it only prints what it would do.

The writing is pyOCD's nRF52832 target with auto_unlock off (it would mass-erase a locked chip on connect
otherwise; the check above has already found it unlocked), chip erase, then all of flash and UICR
read back and compared byte for byte. The probe is the one the check used, and the chip's FICR address
is read again inside the writing session.
"""
import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

import glance_swd as swd

FAMILY = "family"
FLASH_END = 0x80000
UICR, UICR_END = 0x10001000, 0x10001400
UICR_APPROTECT = 0x10001208
RAM, RAM_END = 0x20000000, 0x20010000
HELLO_MAGIC = 0x4F4C4548                    # "HELO" in memory order
WDT_RUNSTATUS, WDT_RREN, WDT_RR0 = 0x40010400, 0x40010508, 0x40010600
WDT_RELOAD = 0x6E524635


class Refused(Exception):
    pass


class WriteFailed(Exception):
    """Something failed after the erase began: the chip may be blank."""


# --- the gates ---------------------------------------------------------------------------------------
def check_chip(facts):
    """facts: glance_swd.check()'s result."""
    if facts.get("locked"):
        raise Refused("the chip is locked; this script never unlocks")
    if facts.get("part") != "nRF52832" or facts.get("flash_bytes") != swd.EXPECTED_FLASH:
        raise Refused("not an nRF52832 with 512 KB flash: %s, %s bytes"
                      % (facts.get("part"), facts.get("flash_bytes")))
    if facts.get("hardened_approtect"):
        raise Refused("build code %s has the hardened APPROTECT: an erased UICR would lock it"
                      % facts.get("build_code"))
    if facts.get("clock") != FAMILY:
        raise Refused("this is %s, not the family clock: refusing"
                      % ("the %s clock" % facts["clock"] if facts.get("clock")
                         else "an unknown chip (%s)" % facts.get("ble_address")))


def verified_backup(folder):
    """The folder's info.json, if its SHA256SUMS all match and it holds a whole flash; else Refused."""
    folder = Path(folder)
    sums = folder / "SHA256SUMS"
    if not sums.is_file():
        raise Refused("%s has no SHA256SUMS" % folder)
    listed = {}
    for line in sums.read_text().splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0], parts[1].lstrip("*")
        if "/" in name or name.startswith("."):
            raise Refused("%s lists an odd file name: %r" % (sums, name))
        listed[name] = digest
    for name in ("flash.bin", "uicr.bin", "info.json"):
        if name not in listed:
            raise Refused("%s doesn't list %s" % (sums, name))
    for name, digest in listed.items():
        path = folder / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise Refused("%s in %s doesn't match its SHA256SUMS" % (name, folder))
    info = json.loads((folder / "info.json").read_text())
    if (folder / "flash.bin").stat().st_size != swd.EXPECTED_FLASH or \
            (folder / "uicr.bin").stat().st_size != swd.UICR_LEN:
        raise Refused("%s doesn't hold a whole flash and UICR" % folder)
    if info.get("unreadable", {}).get("uicr"):
        raise Refused("%s has unreadable UICR pieces" % folder)
    if info.get("flash_pages_changed_between_reads"):
        raise Refused("%s: flash pages changed between the two reads (a torn backup)" % folder)
    flash = (folder / "flash.bin").read_bytes()
    if flash == b"\xff" * len(flash):
        raise Refused("%s holds a blank flash" % folder)
    return info


def backup_of(folder, address):
    """A verified backup that is of the chip with this Bluetooth address; else Refused."""
    info = verified_backup(folder)
    if info.get("ble_address") != address:
        raise Refused("%s is a backup of %s, not this chip (%s)" % (folder, info.get("ble_address"), address))
    return info


def check_image(ih):
    """ih: an IntelHex. Every byte in flash or UICR, a vector table at 0, APPROTECT left erased."""
    for start, end in ih.segments():
        if not (0 <= start and end <= FLASH_END) and not (UICR <= start and end <= UICR_END):
            raise Refused("image has data at 0x%08X-0x%08X, outside flash and UICR" % (start, end))
    words = [ih[i] | ih[i + 1] << 8 | ih[i + 2] << 16 | ih[i + 3] << 24 for i in range(0, 8, 4)]
    sp, reset = words
    if not (RAM < sp <= RAM_END and sp % 8 == 0):
        raise Refused("initial stack pointer 0x%08X is not in RAM" % sp)
    if not (reset & 1 and reset < FLASH_END):
        raise Refused("reset vector 0x%08X is not a Thumb address in flash" % reset)
    present = [UICR_APPROTECT + i for i in range(4) if (UICR_APPROTECT + i) in ih.addresses()]
    if present and any(ih[a] != 0xFF for a in range(UICR_APPROTECT, UICR_APPROTECT + 4)):
        raise Refused("image writes UICR.APPROTECT: that would lock the chip")


def expected_contents(ih):
    """(flash, uicr) as the chip should read after a chip erase and writing ih."""
    flash = ih.tobinstr(start=0, end=FLASH_END - 1)
    uicr = ih.tobinstr(start=UICR, end=UICR_END - 1)
    return flash, uicr


def backup_image(folder):
    """flash.bin at 0 and uicr.bin at UICR as an IntelHex, leaving out erased (all 0xFF) pages."""
    from intelhex import IntelHex
    ih = IntelHex()
    flash = (Path(folder) / "flash.bin").read_bytes()
    for page in range(0, len(flash), 4096):
        chunk = flash[page:page + 4096]
        if chunk != b"\xff" * len(chunk):
            ih.frombytes(chunk, offset=page)
    ih.frombytes((Path(folder) / "uicr.bin").read_bytes(), offset=UICR)
    return ih


# --- the probe ---------------------------------------------------------------------------------------
def read_only_check(khz):
    probe = swd.open_probe(khz)
    chip = swd.Chip(swd.ReadOnlyLink(probe))
    try:
        chip.attach()
        facts = swd.check(chip)
        facts["probe_id"] = probe.unique_id
        return facts
    finally:
        chip.detach()
        probe.disconnect()
        probe.close()


def feed_watchdog(target):
    """Reload every enabled watchdog request register, if the watchdog runs. The stock firmware starts
    it with about 0.6 s; only a pin or power-on reset stops it (a soft reset doesn't: seen 2026-12-15).
    It pauses while the core is halted, so feeding it before each flash-algorithm call is enough."""
    if target.read32(WDT_RUNSTATUS) & 1:
        enabled = target.read32(WDT_RREN)
        for i in range(8):
            if enabled >> i & 1:
                target.write32(WDT_RR0 + 4 * i, WDT_RELOAD)


def program(hex_path, expected, facts, khz, say=print):
    """Chip erase, write, read the whole flash and UICR back, reset. expected = (flash, uicr) bytes.
    Returns the list of mismatches (empty = good); on a mismatch the core is left halted."""
    from pyocd.core.helpers import ConnectHelper
    from pyocd.flash.file_programmer import FileProgrammer
    options = {"target_override": "nrf52832", "auto_unlock": False, "frequency": khz * 1000,
               "connect_mode": "halt", "no_config": True, "config_file": None,
               "resume_on_disconnect": False}
    session = ConnectHelper.session_with_chosen_probe(blocking=False, unique_id=facts["probe_id"],
                                                      options=options)
    if session is None:
        raise Refused("the probe %s is gone" % facts["probe_id"])
    with session:
        target = session.target
        if target.is_locked():                  # cannot happen after the check, but never write blind
            raise Refused("pyOCD sees the chip locked: stopping")
        address = swd.ble_address(target.read32(swd.FICR + swd.FICR_DEVICEADDR0),
                                  target.read32(swd.FICR + swd.FICR_DEVICEADDR1))
        if address != facts["ble_address"]:
            raise Refused("the chip now answers as %s, not %s: stopping" % (address, facts["ble_address"]))
        # Reset and halt at the reset vector first: the stock firmware's interrupts would otherwise run
        # during pyOCD's flash algorithm and overwrite it in RAM (flash init timed out, 2026-12-15).
        # A soft reset clears the peripherals and interrupts but not the watchdog, hence fed_call below.
        target.reset_and_halt()
        t0 = time.monotonic()
        from pyocd.flash.flash import Flash
        original = Flash._call_function

        def fed_call(self, *args, **kwargs):  # every flash-algorithm run starts with a fed watchdog
            feed_watchdog(self.target)
            return original(self, *args, **kwargs)

        Flash._call_function = fed_call
        try:
            FileProgrammer(session, chip_erase="chip", smart_flash=False, trust_crc=False).program(str(hex_path))
            say("written in %.0f s; reading all of flash and UICR back" % (time.monotonic() - t0))
            flash = bytes(target.read_memory_block8(0, FLASH_END))
            uicr = bytes(target.read_memory_block8(UICR, UICR_END - UICR))
        except Exception as exc:
            raise WriteFailed("%s: %s" % (exc.__class__.__name__, exc)) from exc
        finally:
            Flash._call_function = original
        bad = ["flash page 0x%05X" % p for p in range(0, FLASH_END, 4096)
               if flash[p:p + 4096] != expected[0][p:p + 4096]]
        bad += ["UICR word 0x%08X reads 0x%08X" % (UICR + o, int.from_bytes(uicr[o:o + 4], "little"))
                for o in range(0, len(uicr), 4) if uicr[o:o + 4] != expected[1][o:o + 4]]
        if not bad:
            target.reset()
        return bad


def describe_status(first, second, dt, say=print):
    """first, second: the status block's words read dt seconds apart. True if the firmware is running."""
    magic, version, ms0, beeps, resetreas, wdt = first[:6]
    if magic != HELLO_MAGIC:
        say("No hello firmware status block at 0x%08X (first word 0x%08X)." % (RAM, magic))
        return False
    ms1 = second[2]
    say("hello v%d: up %.1f s, %d beeps, reset reason 0x%X, watchdog %s"
        % (version, ms1 / 1000, second[3], resetreas, "was running (fed)" if wdt else "off"))
    say("running: the counter moved %d ms in %.1f s" % (ms1 - ms0, dt) if ms1 != ms0
        else "STOPPED: the counter didn't move in %.1f s" % dt)
    if version >= 3:
        rtc0, lfstat, _, lfxo_ms = first[6:10]
        rtc1, presses, p0_in, vdd, ain0, ain2, readings = (second[6],) + tuple(second[10:16])
        source = {0: "RC", 1: "crystal", 2: "synthesized"}.get(lfstat & 3, "?")
        say("32 kHz clock: %s, %s%s" % (
            source, "running" if lfstat >> 16 & 1 else "NOT running",
            "" if lfxo_ms == 0xFFFFFFFF else ", started in %d ms" % lfxo_ms))
        if lfxo_ms == 0xFFFFFFFF:
            say("  the crystal didn't start in 1 s: fell back to the RC oscillator")
        say("RTC: %.3f s since start; moved %.3f s while the SysTick counter moved %.3f s"
            % (rtc1 / 8, (rtc1 - rtc0) / 8, (ms1 - ms0) / 1000))
        say("side button presses: %d (P0.25 at the last reading: %s)"
            % (presses, "up" if p0_in >> 25 & 1 else "PRESSED"))
        say("VDD %d mV, AIN0 (P0.02) %d mV, AIN2 (P0.04, battery divider?) %d mV; %d readings"
            % (vdd, ain0, ain2, readings))
        say("P0.11 (CHG?) %s, P0.12 (PG?) %s, P0.29 %s; P0 IN 0x%08X" % tuple(
            ["high" if p0_in >> b & 1 else "LOW" for b in (11, 12, 29)] + [p0_in]))
    if version >= 4 and len(second) > XF_JEDEC:
        j = second[XF_JEDEC]
        size = xf_size(j)
        say("external flash JEDEC ID 0x%06X%s" % (j, ", %d KB" % (size // 1024) if size else ", size not in the ID: extdump measures it"))
    return ms1 != ms0


def peek(khz, say=print, wait=2.0):
    probe = swd.open_probe(khz)
    chip = swd.Chip(swd.ReadOnlyLink(probe))
    try:
        chip.attach()
        first = chip.read_words(RAM, 23)
        t0 = time.monotonic()
        time.sleep(wait)
        second = chip.read_words(RAM, 23)
        dt = time.monotonic() - t0
    finally:
        chip.detach()
        probe.disconnect()
        probe.close()
    return describe_status(first, second, dt, say)


# --- the external SPI flash (hello v4 reads it; we only read RAM and write its request mailbox) ----
XF_JEDEC, XF_ADDR, XF_LEN, XF_SEQ_REQ, XF_SEQ_DONE, XF_BUF, XF_BUF_SIZE = range(16, 23)
XF_SIZES = [1 << n for n in range(19, 24)]   # 512 KB .. 8 MB tried for the wrap
XF_MAX = 1 << 24                             # 16 MB: all a 24-bit READ reaches


def xf_size(jedec):
    """Bytes, from the JEDEC capacity byte (2^n for the usual SPI NOR makers); None if implausible."""
    if jedec in (0, 0xFFFFFF):
        return None
    cap = jedec & 0xFF
    return 1 << cap if 16 <= cap <= 24 else None     # 64 KB .. 16 MB (24-bit addressing)


def extdump(khz, out=swd.DEFAULT_OUT, say=print):
    """Read the external flash twice through hello v4 and save it with SHA256SUMS. Returns the folder."""
    facts = read_only_check(khz)
    check_chip(facts)
    from pyocd.core.helpers import ConnectHelper
    options = {"target_override": "nrf52832", "auto_unlock": False, "frequency": khz * 1000,
               "connect_mode": "attach", "no_config": True, "config_file": None}
    session = ConnectHelper.session_with_chosen_probe(blocking=False, unique_id=facts["probe_id"],
                                                      options=options)
    if session is None:
        raise Refused("the probe %s is gone" % facts["probe_id"])
    with session:
        t = session.target
        if t.is_locked():
            raise Refused("pyOCD sees the chip locked: stopping")
        words = t.read_memory_block32(RAM, 23)
        if words[0] != HELLO_MAGIC or words[1] < 4:
            raise Refused("the clock isn't running hello v4 or later (magic 0x%08X, version %d)"
                          % (words[0], words[1]))
        jedec, buf, buf_size = words[XF_JEDEC], words[XF_BUF], words[XF_BUF_SIZE]
        if jedec >> 16 in (0x00, 0xFF):
            raise Refused("external flash JEDEC ID 0x%06X has no maker byte: not answering?" % jedec)
        if not (RAM <= buf and buf + buf_size <= RAM_END):
            raise Refused("buffer 0x%08X+%d isn't in RAM" % (buf, buf_size))
        seq = t.read32(RAM + 4 * XF_SEQ_REQ)

        def read_chunk(addr):
            nonlocal seq
            seq = (seq + 1) & 0x7FFFFFFF
            t.write32(RAM + 4 * XF_ADDR, addr)
            t.write32(RAM + 4 * XF_LEN, buf_size)
            t.write32(RAM + 4 * XF_SEQ_REQ, seq)
            t0 = time.monotonic()
            while True:
                done = t.read32(RAM + 4 * XF_SEQ_DONE)
                if done == seq:
                    return bytes(t.read_memory_block8(buf, buf_size))
                if done == seq | 0x80000000:
                    raise Refused("the firmware refused or timed out on the read at 0x%06X" % addr)
                if time.monotonic() - t0 > 2:
                    raise Refused("no answer from the firmware for the read at 0x%06X" % addr)

        # The size, measured: a read past the end wraps to address 0 (24-bit addresses, upper bits
        # ignored), so the first power of two whose chunks read back like the start is the size.
        # (The JEDEC capacity byte isn't 2^n for every maker: Adesto's 1F 86 01 isn't.)
        start = read_chunk(0) + read_chunk(buf_size)
        if start.count(0xFF) == len(start):
            raise Refused("the first %d KB are blank: can't measure the size by wrap-around" % (len(start) // 1024))
        size = XF_MAX
        for p in XF_SIZES:
            if read_chunk(p) + read_chunk(p + buf_size) == start:
                size = p
                break
        guess = xf_size(jedec)
        say("external flash: JEDEC ID %02X %02X %02X, %d KB by wrap-around%s"
            % (jedec >> 16, jedec >> 8 & 0xFF, jedec & 0xFF, size // 1024,
               "" if guess is None else " (the ID's capacity byte says %d KB)" % (guess // 1024)))
        if guess is not None and guess != size:
            raise Refused("the wrap-around size and the ID's capacity byte disagree: nothing read")
        passes = []
        for n in (1, 2):
            t0 = time.monotonic()
            data = b"".join(read_chunk(a) for a in range(0, size, buf_size))
            say("pass %d: %d bytes in %.0f s" % (n, len(data), time.monotonic() - t0))
            passes.append(data)
    if passes[0] != passes[1]:
        bad = ["0x%06X" % a for a in range(0, size, 4096) if passes[0][a:a + 4096] != passes[1][a:a + 4096]]
        raise Refused("the two reads differ in %d sector(s): %s; nothing saved" % (len(bad), ", ".join(bad[:10])))
    data = passes[0]
    if data.count(0xFF) == len(data) or data.count(0) == len(data):
        raise Refused("the whole chip read as 0x%02X: MISO stuck? nothing saved" % data[0])
    folder = swd.new_folder(Path(out), "%s-extflash" % facts["clock"])
    (folder / "ext_flash.bin").write_bytes(data)
    used = sum(1 for a in range(0, size, 4096) if data[a:a + 4096] != b"\xff" * 4096)
    info = {"jedec_id": "0x%06X" % jedec, "bytes": size, "size_by": "address wrap-around", "sectors_used": used, "sectors": size // 4096,
            "clock": facts["clock"], "ble_address": facts["ble_address"],
            "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "note": "Read twice (identical) by firmware/hello v4 over SPIM1 with READ 0x03, through "
                    "glance_flash.py extdump. Nothing was written to the external flash."}
    (folder / "info.json").write_text(json.dumps(info, indent=2) + "\n")
    sums = "".join("%s  %s\n" % (hashlib.sha256((folder / n).read_bytes()).hexdigest(), n)
                   for n in ("ext_flash.bin", "info.json"))
    (folder / "SHA256SUMS").write_text(sums)
    say("identical twice; %d of %d sectors used; saved in %s" % (used, size // 4096, folder))
    return folder


# --- main --------------------------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(description="Erase and write the family Glance Clock's nRF52832.")
    parser.add_argument("--khz", type=int, default=1000, help="SWD clock, default 1000 kHz")
    sub = parser.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write", help="erase the chip and write an Intel hex image")
    w.add_argument("image", type=Path)
    w.add_argument("--backup", type=Path, required=True,
                   help="this chip's stock backup folder (glance_swd.py dump), checked before erasing")
    w.add_argument("--yes", action="store_true", help="really erase and write")
    r = sub.add_parser("restore", help="erase the chip and write a glance_swd.py backup back")
    r.add_argument("backup", type=Path)
    r.add_argument("--yes", action="store_true", help="really erase and write")
    sub.add_parser("peek", help="read the hello firmware's status block (read-only)")
    x = sub.add_parser("extdump", help="back up the external SPI flash through hello v4 (reads it twice)")
    x.add_argument("--out", type=Path, default=swd.DEFAULT_OUT)
    args = parser.parse_args(argv)

    if args.cmd == "peek":
        return 0 if peek(args.khz) else 2
    if args.cmd == "extdump":
        try:
            extdump(args.khz, args.out)
        except Refused as exc:
            print("Refused: %s" % exc)
            return 2
        return 0

    from intelhex import IntelHex
    try:
        if args.cmd == "write":
            ih = IntelHex(str(args.image))
            check_image(ih)
            expected = expected_contents(ih)
        else:
            verified_backup(args.backup)
            ih = backup_image(args.backup)
            check_image(ih)
            expected = ((args.backup / "flash.bin").read_bytes(), (args.backup / "uicr.bin").read_bytes())
        facts = read_only_check(args.khz)
        check_chip(facts)
        backup_of(args.backup, facts["ble_address"])
        print("Backup of this chip, checked: %s" % args.backup)
        what = args.image if args.cmd == "write" else args.backup
        size = sum(e - s for s, e in ih.segments())
        print("Plan: erase the whole chip (flash and UICR), write %d bytes from %s, read it back, reset."
              % (size, what))
        if not args.yes:
            print("Not written: add --yes to do it.")
            return 1
        with tempfile.TemporaryDirectory() as tmp:
            hex_path = Path(tmp) / "image.hex"
            ih.write_hex_file(str(hex_path))
            bad = program(hex_path, expected, facts, args.khz)
    except Refused as exc:
        print("Refused: %s" % exc)
        return 2
    except WriteFailed as exc:
        print("WRITE FAILED after the erase began: %s" % exc)
        print("The chip may be blank. Put the stock firmware back with:")
        print("  ~/.venvs/glance-swd/bin/python glance_flash.py restore %s --yes" % args.backup)
        return 3
    if bad:
        print("READ-BACK MISMATCH, left halted: %s" % ", ".join(bad[:10]))
        print("Run it again, or restore: glance_flash.py restore %s --yes" % args.backup)
        return 3
    print("Written, read back identical, and reset. The clock is running the new image.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
