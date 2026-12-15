#!/usr/bin/env python3
"""Read-only look inside a Glance Clock's nRF52832 over SWD, through a CMSIS-DAP probe
(Raspberry Pi Debug Probe, or a Pico running Raspberry Pi's debugprobe firmware).

    ~/.venvs/glance-swd/bin/python glance_swd.py check
    ~/.venvs/glance-swd/bin/python glance_swd.py dump [--out DIR]

check  reads the debug port, the CTRL-AP's APPROTECTSTATUS (is the chip read-locked?) and, when it is
       not locked, FICR's part, variant, package, RAM, flash and the Bluetooth address, which names the
       clock if it matches one in config.toml.
dump   saves the whole flash (512 KB), UICR and FICR to a dated folder with SHA256SUMS and info.json.
       Only on an unlocked chip. The flash is read twice; pages that changed between the passes (the
       clock's own settings storage, as it runs) are listed in info.json.

STRICTLY READ-ONLY. There is no erase, recover, unlock, reset or write here, and no flag that adds one.
Everything goes through ReadOnlyLink, which lets through only the writes that reading needs:
  DP ABORT (clearing sticky errors), DP CTRL/STAT (debug power-up request on and off),
  DP SELECT (AP 0 or AP 1), and AHB-AP (AP 0) CSW and TAR (the read address).
Any other write raises ReadOnlyViolation before it reaches the probe: never the CTRL-AP (AP 1, where
ERASEALL and RESET live), never AHB-AP DRW (which would write memory), never the NVMC.
The chip is not halted or reset; the clock keeps running while it's read. Leave the probe's reset wire off.

pyOCD's target layer is deliberately not used: its nRF52 target mass-erases a locked chip on connect
unless auto_unlock is turned off (pyocd/target/family/target_nRF52.py, check_flash_security). Only its
CMSIS-DAP probe driver is used, for raw DP and AP register reads.

Register facts: pyOCD 0.47's target_nRF52.py (CTRL-AP is AP 1, IDR 0x02880000; APPROTECTSTATUS at 0x00C,
0 = protection on; FICR INFO at 0x10000100; UICR 0x10001000, 0x400 long; build code G0 and later has the
hardened APPROTECT) and ARM ADIv5. FICR DEVICEADDR at 0x0A4/0x0A8 and the address's top two bits: from
the nRF52832 Product Specification as remembered (Nordic's pages wouldn't load on 2026-12-15), not checked.
"""
import argparse
import datetime
import hashlib
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ARM ADIv5 debug port registers (A[3:2]).
DP_IDCODE = 0x0  # read
DP_ABORT = 0x0   # write
DP_CTRL_STAT = 0x4
DP_SELECT = 0x8
DP_RDBUFF = 0xC

ABORT_CLEAR_ALL = 0x1E                 # STKCMPCLR | STKERRCLR | WDERRCLR | ORUNERRCLR
CTRL_STAT_POWER_REQ = 0x50000000       # CSYSPWRUPREQ | CDBGPWRUPREQ
CTRL_STAT_POWER_ACK = 0xA0000000       # CSYSPWRUPACK | CDBGPWRUPACK

# Access ports on the nRF52832.
AHB_AP = 0
CTRL_AP = 1
AP_CSW, AP_TAR, AP_DRW = 0x00, 0x04, 0x0C
AP_IDR = 0xFC                          # bank 0xF, register 0xC

CTRL_AP_APPROTECTSTATUS = 0x0C
CTRL_AP_IDR_EXPECTED = 0x02880000      # version nibble masked off
NRF52_DP_IDCODE = 0x2BA01477           # what an nRF52 is expected to answer (not required)

FICR, FICR_LEN = 0x10000000, 0x1000
UICR, UICR_LEN = 0x10001000, 0x400
FICR_CODEPAGESIZE, FICR_CODESIZE = 0x010, 0x014
FICR_DEVICEADDRTYPE, FICR_DEVICEADDR0, FICR_DEVICEADDR1 = 0x0A0, 0x0A4, 0x0A8
FICR_PART, FICR_VARIANT, FICR_PACKAGE, FICR_RAM, FICR_FLASH = 0x100, 0x104, 0x108, 0x10C, 0x110
EXPECTED_FLASH = 512 * 1024
HARDENED_APPROTECT_FROM = "G0"         # nRF52832 build code (pyOCD's HARDENED_APPROTECT_REVISIONS)
PACKAGES = {0x2000: "QF", 0x2004: "QI", 0x2005: "CK"}

BLOCK = 1024                           # TAR auto-increment is only promised within 1 KB
DEFAULT_OUT = Path.home() / "glance-clock-swd"


class ReadOnlyViolation(Exception):
    """A write that reading never needs. Raised before anything reaches the probe."""


class Locked(Exception):
    pass


class ReadOnlyLink:
    """The only path to the probe. Reads go through; writes only where reading needs them."""

    def __init__(self, probe):
        self._probe = probe
        self._ap = None    # the AP and register bank last selected; None until SELECT is written
        self._bank = None

    # --- the guard -------------------------------------------------------------------------------
    def write_dp(self, addr, value):
        if addr == DP_ABORT and value == ABORT_CLEAR_ALL:
            pass
        elif addr == DP_CTRL_STAT and value in (CTRL_STAT_POWER_REQ, 0):
            pass
        elif addr == DP_SELECT and (value >> 24) in (AHB_AP, CTRL_AP) and value & 0x00FFFF0F == 0:
            self._ap, self._bank = value >> 24, (value >> 4) & 0xF
        else:
            raise ReadOnlyViolation("refused DP write 0x%X = 0x%08X" % (addr, value))
        self._probe.write_dp(addr, value)

    def write_ap(self, addr, value):
        # Bank 0 only: in bank 1 the same offsets are BD0..BD3, which write memory.
        if self._ap != AHB_AP or self._bank != 0 or addr not in (AP_CSW, AP_TAR):
            raise ReadOnlyViolation("refused AP%s bank %s write 0x%02X = 0x%08X"
                                    % (self._ap, self._bank, addr, value))
        self._probe.write_ap(addr, value)

    # --- reads -----------------------------------------------------------------------------------
    def read_dp(self, addr):
        return self._probe.read_dp(addr)

    def read_ap(self, addr):
        return self._probe.read_ap(addr)

    def read_ap_multiple(self, addr, count):
        return self._probe.read_ap_multiple(addr, count)

    def swd_line_reset(self):
        """JTAG-to-SWD switch and line reset: clock pattern on SWDIO, no register touched."""
        self._probe.swj_sequence(51, 0x7FFFFFFFFFFFF)
        self._probe.swj_sequence(16, 0xE79E)
        self._probe.swj_sequence(51, 0x7FFFFFFFFFFFF)
        self._probe.swj_sequence(8, 0)


class Chip:
    """ADIv5 reads on an nRF52832, all through a ReadOnlyLink."""

    def __init__(self, link):
        self.link = link
        self.idcode = None

    def attach(self):
        self.link.swd_line_reset()
        self.idcode = self.link.read_dp(DP_IDCODE)
        self.clear_errors()
        self.link.write_dp(DP_CTRL_STAT, CTRL_STAT_POWER_REQ)
        for _ in range(100):
            if self.link.read_dp(DP_CTRL_STAT) & CTRL_STAT_POWER_ACK == CTRL_STAT_POWER_ACK:
                break
            time.sleep(0.01)
        else:
            raise RuntimeError("the debug port never acknowledged power-up (wiring, or the clock is off)")
        self.clear_errors()

    def detach(self):
        """Drop the debug power-up request. The nRF52 may still stay in its debug interface mode (more
        current) until its next reset or power cycle; SWD.md says to restart the clock afterwards."""
        try:
            self.link.write_dp(DP_CTRL_STAT, 0)
        except Exception:
            pass

    def clear_errors(self):
        self.link.write_dp(DP_ABORT, ABORT_CLEAR_ALL)

    def _select(self, ap, bank):
        self.link.write_dp(DP_SELECT, (ap << 24) | (bank << 4))

    def ap_reg(self, ap, reg):
        self._select(ap, reg >> 4)
        return self.link.read_ap(reg & 0xC)

    def ctrl_ap_ok(self):
        idr = self.ap_reg(CTRL_AP, AP_IDR)
        return (idr & 0x0FFFFFFF) == CTRL_AP_IDR_EXPECTED, idr

    def approtect_on(self):
        return self.ap_reg(CTRL_AP, CTRL_AP_APPROTECTSTATUS) & 1 == 0

    def _setup_ahb(self):
        csw = self.ap_reg(AHB_AP, AP_CSW)
        self._select(AHB_AP, 0)
        self.link.write_ap(AP_CSW, (csw & ~0x3F) | 0x12)  # 32-bit, auto-increment single

    def read_words(self, addr, count, retries=2):
        """Words from addr, in 1 KB pieces so TAR never auto-increments past a 1 KB boundary.
        A piece that fails is read again after clearing the sticky errors, up to `retries` times."""
        self._setup_ahb()
        out = []
        while count:
            n = min(count, (BLOCK - (addr % BLOCK)) // 4)
            for attempt in range(retries + 1):
                try:
                    self.link.write_ap(AP_TAR, addr)
                    out.extend(self.link.read_ap_multiple(AP_DRW, n))
                    break
                except ReadOnlyViolation:
                    raise
                except Exception:
                    if attempt == retries:
                        raise
                    self.clear_errors()
                    self._setup_ahb()
            addr += 4 * n
            count -= n
        return out

    def read32(self, addr):
        return self.read_words(addr, 1)[0]

    def read_bytes(self, addr, length, retries=2):
        words = self.read_words(addr, length // 4, retries)
        return b"".join(w.to_bytes(4, "little") for w in words)

    def read_region(self, addr, length, piece=256):
        """Read in pieces; a piece that faults (nothing there) is noted and skipped, not fatal."""
        data, faults = bytearray(), []
        for off in range(0, length, piece):
            try:
                data += self.read_bytes(addr + off, piece, retries=0)
            except Exception as exc:
                if isinstance(exc, ReadOnlyViolation):
                    raise
                self.clear_errors()
                faults.append("0x%08X: %s" % (addr + off, exc.__class__.__name__))
                data += b"\xff" * piece
        return bytes(data), faults


# --- what the numbers mean ---------------------------------------------------------------------------
def ascii_word(w):
    return w.to_bytes(4, "big").decode("ascii", errors="replace")


def ble_address(addr0, addr1):
    """FICR DEVICEADDR as the clock shows it: a random static address has its top two bits set."""
    value = ((addr1 & 0xFFFF) | 0xC000) << 32 | addr0
    return ":".join("%02X" % b for b in value.to_bytes(6, "big"))


def known_clocks(config=HERE / "config.toml"):
    """{address: name} from config.toml, its commented-out clocks included (the family clock is)."""
    try:
        text = config.read_text()
    except OSError:
        return {}
    found, name = {}, None
    for line in text.splitlines():
        line = re.sub(r"^#\s*", "", line.strip())
        m = re.fullmatch(r"\[clocks\.([A-Za-z0-9_-]+)\]", line)
        if m:
            name = m.group(1)
            continue
        if line.startswith("[") and not line.startswith("[clocks.%s." % name):
            name = None
        m = re.fullmatch(r'address\s*=\s*"([0-9A-Fa-f:]{17})"', line)
        if m and name:
            found[m.group(1).upper()] = name
    return found


def describe_ficr(f):
    """f: {offset: word}. Returns a dict for info.json and the screen."""
    variant = ascii_word(f[FICR_VARIANT])
    build = variant[2:]
    info = {
        "part": "nRF%X" % f[FICR_PART],
        "variant": variant,
        "build_code": build,
        "package": PACKAGES.get(f[FICR_PACKAGE], "0x%X" % f[FICR_PACKAGE]),
        "ram_kb": f[FICR_RAM],
        "flash_kb": f[FICR_FLASH],
        "flash_bytes": f[FICR_CODEPAGESIZE] * f[FICR_CODESIZE],
        "page_bytes": f[FICR_CODEPAGESIZE],
        "hardened_approtect": build >= HARDENED_APPROTECT_FROM,
        "ble_address": ble_address(f[FICR_DEVICEADDR0], f[FICR_DEVICEADDR1]),
        "address_type": "random" if f[FICR_DEVICEADDRTYPE] & 1 else "public",
    }
    info["clock"] = known_clocks().get(info["ble_address"])
    return info


def read_ficr_info(chip):
    return describe_ficr({off: chip.read32(FICR + off) for off in (
        FICR_CODEPAGESIZE, FICR_CODESIZE, FICR_DEVICEADDRTYPE, FICR_DEVICEADDR0, FICR_DEVICEADDR1,
        FICR_PART, FICR_VARIANT, FICR_PACKAGE, FICR_RAM, FICR_FLASH)})


# --- the two commands --------------------------------------------------------------------------------
def check(chip, say=print):
    """Returns a dict: idcode, ctrl_ap_idr, locked, and the FICR facts when unlocked."""
    result = {"idcode": "0x%08X" % chip.idcode}
    say("Debug port IDCODE 0x%08X%s" % (chip.idcode, "" if chip.idcode == NRF52_DP_IDCODE
                                         else " (an nRF52 is expected to say 0x%08X)" % NRF52_DP_IDCODE))
    ok, idr = chip.ctrl_ap_ok()
    result["ctrl_ap_idr"] = "0x%08X" % idr
    if not ok:
        raise RuntimeError("CTRL-AP IDR is 0x%08X, not an nRF52's 0x%08X: stopping"
                           % (idr, CTRL_AP_IDR_EXPECTED))
    locked = chip.approtect_on()
    result["locked"] = locked
    if locked:
        say("LOCKED: APPROTECT is on. Flash, UICR and FICR can't be read over SWD.")
        say("Nothing more to do here. Unlocking means a full erase, which this script never does.")
        return result
    say("Unlocked: APPROTECT is off. The flash can be backed up (dump).")
    info = read_ficr_info(chip)
    result.update(info)
    say("Chip %s %s%s, build code %s, %d KB flash, %d KB RAM"
        % (info["part"], info["package"], info["variant"][:2], info["build_code"],
           info["flash_kb"], info["ram_kb"]))
    say("Hardened APPROTECT (build code G0 or later): %s" % ("yes" if info["hardened_approtect"] else "no"))
    say("Bluetooth address in FICR: %s (%s)%s" % (
        info["ble_address"], info["address_type"],
        " = the %s clock" % info["clock"] if info["clock"]
        else ", not a clock in config.toml (its firmware may set its own)"))
    return result


def new_folder(base, clock):
    stamp = datetime.date.today().isoformat()
    name = "%s-%s" % (stamp, clock or "unknown-clock")
    folder, n = base / name, 2
    while folder.exists():
        folder, n = base / ("%s-%d" % (name, n)), n + 1
    folder.mkdir(parents=True)
    return folder


def dump(chip, out=DEFAULT_OUT, say=print, verify=True):
    """Back up flash, UICR and FICR. Returns the folder, or raises Locked."""
    facts = check(chip, say=say)
    if facts["locked"]:
        raise Locked("the chip is locked: nothing dumped")
    if facts["part"] != "nRF52832" or facts["flash_bytes"] != EXPECTED_FLASH:
        raise RuntimeError("FICR says %s with %d bytes of flash, not an nRF52832 with 512 KB: a bad read? "
                           "Nothing saved." % (facts["part"], facts["flash_bytes"]))
    size = EXPECTED_FLASH

    t0 = time.monotonic()
    flash = chip.read_bytes(0, size)
    say("flash: %d bytes in %.0f s" % (len(flash), time.monotonic() - t0))
    changed = []
    if verify:
        again = chip.read_bytes(0, size)
        page = facts["page_bytes"] or 4096
        changed = ["0x%05X" % p for p in range(0, size, page) if flash[p:p + page] != again[p:p + page]]
        say("second read: %s" % ("identical" if not changed else
                                 "%d page(s) changed while running: %s" % (len(changed), ", ".join(changed))))
    uicr, uicr_faults = chip.read_region(UICR, UICR_LEN)
    ficr, ficr_faults = chip.read_region(FICR, FICR_LEN)
    folder = new_folder(Path(out), facts["clock"])
    say("Saving to %s" % folder)

    files = {"flash.bin": flash, "uicr.bin": uicr, "ficr.bin": ficr}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    facts.update({
        "when": datetime.datetime.now().isoformat(timespec="seconds"),
        "flash_pages_changed_between_reads": changed,
        "unreadable": {"uicr": uicr_faults, "ficr": ficr_faults},
        "uicr_approtect": "0x%08X" % int.from_bytes(uicr[0x208:0x20C], "little"),
        "note": "Read over SWD by glance_swd.py without halting or resetting the clock. "
                "Unreadable pieces are saved as 0xFF.",
    })
    (folder / "info.json").write_text(json.dumps(facts, indent=2) + "\n")
    sums = "".join("%s  %s\n" % (hashlib.sha256((folder / n).read_bytes()).hexdigest(), n)
                   for n in sorted(list(files) + ["info.json"]))
    (folder / "SHA256SUMS").write_text(sums)
    say("Done. Check later with: cd %s && sha256sum -c SHA256SUMS" % folder)
    return folder


# --- the probe ---------------------------------------------------------------------------------------
def open_probe(khz):
    """The first CMSIS-DAP probe, opened and in SWD mode. pyOCD is imported only here."""
    from pyocd.probe.cmsis_dap_probe import CMSISDAPProbe
    from pyocd.probe.debug_probe import DebugProbe
    probes = CMSISDAPProbe.get_all_connected_probes()
    if not probes:
        raise SystemExit("No CMSIS-DAP probe found. Is the Debug Probe plugged in? (lsusb: 2e8a:000c)")
    if len(probes) > 1:
        raise SystemExit("More than one CMSIS-DAP probe is plugged in; unplug the others.")
    probe = probes[0]
    # pyOCD's probe reads its options from a session. A Session made with no probe is only an options
    # container: it builds no board or target, so none of pyOCD's target code (and its auto-unlock) runs.
    from pyocd.core.session import Session
    probe.session = Session(None, auto_unlock=False, config_file=None, no_config=True)
    probe.open()
    probe.connect(DebugProbe.Protocol.SWD)
    probe.set_clock(khz * 1000)
    return probe


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only SWD look at a Glance Clock's nRF52832. Never erases, unlocks or writes.")
    parser.add_argument("--khz", type=int, default=1000, help="SWD clock, default 1000 kHz")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="chip, revision, Bluetooth address and whether it's read-locked")
    d = sub.add_parser("dump", help="back up flash, UICR and FICR (unlocked chips only)")
    d.add_argument("--out", type=Path, default=DEFAULT_OUT, help="parent folder (default %s)" % DEFAULT_OUT)
    d.add_argument("--no-verify", action="store_true", help="read the flash once instead of twice")
    args = parser.parse_args(argv)

    probe = open_probe(args.khz)
    chip = Chip(ReadOnlyLink(probe))
    try:
        chip.attach()
        if args.cmd == "check":
            check(chip)
        else:
            dump(chip, out=args.out, verify=not args.no_verify)
    except (Locked, RuntimeError) as exc:
        print(exc)
        return 2
    finally:
        chip.detach()
        try:
            probe.disconnect()
            probe.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
