# Reading a Glance Clock's chip over SWD (read-only)

`glance_swd.py` connects to the clock's nRF52832 through a CMSIS-DAP probe, says whether the chip is
read-locked, and if it isn't, backs up its whole flash. It never erases, unlocks, resets or writes, and no
flag adds that (see the top of the script). Use it on the idle family clock first, never the shop clock.

## Not verified: confirm before wiring
- Another owner opened a **v6.1** board ("glance 2018.04.13 v6.1") and photographed it:
  github.com/LORDSn1per/OpenGlance-Clock, README "Inside the Glance Clock" (docs/images/nrf52832-swd.jpg,
  board-back-headers.jpg). On that board XP1 is five open through-holes next to the nRF52832, labeled
  SWDIO, SWDCLK, RESET, GND, Vdds, with the "1" mark at the Vdds end (back side: XJT_5 = SWDIO down to
  XJT_1 = Vdds). Pitch looks like 2.54 mm. All read off photos of someone else's clock: check yours, and
  check GND with the meter (continuity to the battery's black wire) before trusting the order.
- **Our family clock, opened 2026-12-15, matches**: "glance 2018.04.13 v6.1" on the front, and the back
  shows XP1 and XP7 with the same labels, right beside the movement (board map below). Still read off
  silkscreen only: confirm GND with the meter before wiring.
- Their chip is marked N52832 QFAAE1: build code E1, older than G0, so no hardened APPROTECT on that one.
- XP7 on v6.1 reads NC, NC, MSEL, GCK, SPI_CLK, LTH, SPI_MOSI, GND, CS_CMD (v5.3 had ALARM and DOUT);
  XP2 "Flash" reads CS, MISO, CLK, MOSI, GND, Vdds. The LED drivers are three DM164s.
- XP1 can be reached from the back of the board, just above the hands' movement, so the front (fabric and
  hands) needn't come off.
- Vdds is assumed to be the chip's 3.3 V rail. Measure it (step 3) before the probe goes on.
- Neither a Pico nor the Debug Probe has a **VREF pin**: both drive fixed 3.3 V signals (Adafruit's
  Debug Probe page: "Nominal I/O voltage: 3.3V"). A bare Pico's GP2 and GP3 have no series resistors;
  the Debug Probe's protection is from memory, not checked.

## Board map (family clock, back side)
![Back of the board, XP1 and XP7 ringed](docs/swd/back-overview.jpg)

Seen from the back, XP1's "1" (square pad) is the left end. Left to right: **1 Vdds, 2 GND, 3 RESET,
4 SWDCLK, 5 SWDIO** (the XJT_1 to XJT_5 test points under each hole carry the same order). XP7 sits just
above it, pin 1 at its right end.

![XP1 and XP7 close up, each hole named](docs/swd/xp1-xp7-closeup.jpg)

## What you need
- A Pico-style board flashed with Raspberry Pi's debugprobe firmware, from github.com/raspberrypi/debugprobe
  releases: `debugprobe_on_pico.uf2` for an RP2040 board, `debugprobe_on_pico2.uf2` for an RP2350 one.
  Hold BOOT (BOOTSEL) while plugging it in and copy the file to the drive that appears (RPI-RP2 or RP2350).
  Or a Raspberry Pi Debug Probe ($12 at Adafruit, product 5699, in stock 2026-12-15).
  Greg's: a Waveshare RP2350-Zero (Inventory G0414 is probably it), with v2.3.1's `debugprobe_on_pico2.uf2`
  in `~/glance-clock-swd/debugprobe-v2.3.1/` (sha256 98cbb993..., matching GitHub's). It's one of the PR53
  display-sniffer boards: to put that back, its firmware is in
  `/mnt/keyandcable-files/00_KiCAD_Projects/Vintage_Restoration/pr53_project/` (`tap-pico/build/pr53_emu.uf2`
  or `display-pico/build/pr53_fw.uf2`). Either shows up as a CMSIS-DAP probe; this laptop's
  `/etc/udev/rules.d/98-openocd.rules` already lets the plugdev group (you're in it) use it, no sudo.
- A way onto XP1's open holes: best, a 1x5 2.54 mm pin header soldered in from the back (it can stay for
  later work); or three thin wires soldered to SWDIO, SWDCLK and GND; or, with no soldering, a 1x5 pogo-pin
  clip or a loose header pressed in at a slight angle so it wedges. A pressed one can slip mid-read and
  fail the dump (nothing is written, so it's only a retry).
- A multimeter.
- Software: already installed. pyOCD 0.47 in `~/.venvs/glance-swd` (used only as the probe driver).

## Wiring
Only three wires. The probe's 3-pin "D" port (JST SH): **SC**, **GND**, **SD**.

| Probe "D" port | Clock header XP1 | Notes |
|---|---|---|
| SC (SWCLK) | SWDCLK | |
| SD (SWDIO) | SWDIO | |
| GND | GND | Connect this one first |
| (none) | RESET | **Leave unconnected.** The script never resets the chip. |
| (none) | Vdds | **Leave unconnected.** Only the multimeter touches it. |

With a Pico or RP2350-Zero running debugprobe instead (debugprobe v2.3.1, `include/board_pico_config.h`,
used by both the Pico and Pico 2 builds): **GP2 = SWCLK, GP3 = SWDIO**, any GND pin. On the RP2350-Zero
find GP2 and GP3 by the board's silkscreen. GP1 is its reset line: leave it unconnected. Never wire the Pico's 3V3 or VBUS
to the clock. Its USB name is "Debugprobe on Pico (CMSIS-DAP)", which the udev rule above matches.

Power: **the clock powers itself.** Nothing from the probe powers the clock. The probe is powered by the
laptop's USB.

Back-feeding: the probe drives 3.3 V onto SWDIO and SWDCLK. If the clock is off while the probe is
connected and plugged in, that 3.3 V goes into the chip through its pins and can half-power it. So:
- Clock on first, then probe wires on. Probe wires off (or USB out) before the clock goes off.
- Run the clock on its battery with its charger unplugged if the battery holds; that also keeps the
  charger's ground out of it.

### Or an OM-84 MIDI-out rev A board as the probe
Greg has five spare rev A boards (RP2350B, ~/OM84_MIDIOUT, commit 419bb58; passed bring-up 2026-10-15).
Its only free, unloaded GPIOs on reachable pads are the solder jumpers: CH0 (JP3, GPIO35) and CH1 (JP4,
GPIO36), each an open 2-pad jumper with the GPIO on the left pad and GND on the right, nothing else on
the net. J10 is the RP2350's own SWD port, not usable as a probe.

![OM-84 rev A, probe pads lettered](docs/swd/om84-probe-pins.png)

| OM-84 rev A pad | Signal | Glance XP1 hole (from the back) |
|---|---|---|
| CH0 left (GPIO35) | SWCLK | 4 SWDCLK |
| CH1 left (GPIO36) | SWDIO | 5 SWDIO |
| CH0 right (GND) | GND | 2 GND |

CH0 and CH1 must stay open. Power the OM-84 board from its USB-C only (nothing on J8).

The stock debugprobe file won't do: it uses GP2/GP3 on an RP2350A. Built 2026-12-15:
`~/glance-clock-swd/debugprobe-om84/build/debugprobe_on_om84.uf2` (sha256 4a124a0c...). It's debugprobe
v2.3.1 plus `~/glance-clock-swd/debugprobe-v2.3.1-om84.patch`:
- a board config `include/board_om84_config.h`: SWCLK 35, SWDIO 36, no reset pin, the UART bridge on
  GPIO44/45 (unconnected on rev A), LED on GPIO33, USB name "Debugprobe on OM-84 (CMSIS-DAP)" so the udev
  rule and pyOCD still find it;
- `pio_set_gpio_base(pio0, 16)` at the top of `main()`, because a PIO only reaches GPIO 32-47 that way,
  and SM0 kept for SWD there (else the UART autobaud could take it mid-session);
- a `DEBUG_ON_OM84` CMake option. The two pins being next to each other keeps debugprobe's one
  consecutive-pins call working as is.

Rebuild:

    cd ~/glance-clock-swd/debugprobe-om84/build
    PICO_SDK_PATH=~/pico-sdk cmake .. -DPICO_BOARD=om84_midiout \
      -DPICO_BOARD_HEADER_DIRS=~/OM84_MIDIOUT/firmware/boards -DDEBUG_ON_OM84=ON \
      -Dpicotool_DIR=~/OM84_MIDIOUT/firmware/build/_deps/picotool
    make -j8

Flash: hold BOOTSEL, plug in USB-C, copy the .uf2 to the RP2350 drive. To give the board back to the
OM-84, flash its own firmware the same way. After flashing, with nothing wired, check the laptop sees it:
`~/.venvs/glance-swd/bin/pyocd list` should show "Debugprobe on OM-84 (CMSIS-DAP)" and the board's LED
lights once USB is up. (A second OM-84's J10 is a poor test target: the RP2350 is a multidrop SWD chip that
glance_swd.py, written for the nRF52, doesn't select.)

## Steps
1. Open the family clock (not the shop clock). Done 2026-12-15.
2. Find XP1 on the back, right beside the movement (board map above). Check GND first: meter on
   continuity, hole 2 to the battery's black wire should beep.
3. Clock on. With the multimeter, Vdds (hole 1) to GND (hole 2): expect about 3.0 to 3.6 V. **Outside 3.0 to 3.6 V, stop**:
   below, the probe's 3.3 V signals are too high for the chip; above, it isn't the chip's supply (maybe the
   battery rail). Either way the probe doesn't go on.
4. Probe unplugged from the laptop: wire GND, then SWDCLK, then SWDIO. Keep wires short (under 15 cm).
5. Plug the probe into the laptop. glanced can keep running: SWD and Bluetooth don't share anything.
6. Run:

       cd ~/glance-clock
       ~/.venvs/glance-swd/bin/python glance_swd.py check

   It prints the debug port ID, then either **LOCKED** (APPROTECT on: nothing more can be read, and the
   script stops there; unlocking erases the chip, which it never does) or **Unlocked** with the chip's part,
   revision (build code), and the Bluetooth address in its FICR, named "family" or "shop" if it matches
   config.toml.
7. Only if unlocked:

       ~/.venvs/glance-swd/bin/python glance_swd.py dump

   It saves `flash.bin` (512 KB), `uicr.bin`, `ficr.bin`, `info.json` and `SHA256SUMS` to
   `~/glance-clock-swd/<date>-<clock>/` (outside the repo: it's Glance's firmware and must not go public).
   It reads the flash twice; pages the clock rewrote between the reads (its settings storage) are listed
   in info.json. Takes about a minute at the default 1 MHz; `--khz 4000` is faster, `--khz 200` if the
   wires are long or reads fail.
8. Unplug the probe from the laptop, then take the wires off, then close the clock.
9. Restart the clock (hold its side button, or power it off and on). The nRF52 may stay in its debug mode,
   which draws extra current, until its next reset; this script never resets it itself.

The chip keeps running the whole time: the script doesn't halt or reset it, so the clock should go on
showing its screens. Its Bluetooth link to glanced may or may not notice.

If the clock goes dark during a run, unplug the probe from the laptop first, before anything else.

## If it doesn't connect
- "No CMSIS-DAP probe found": `lsusb | grep 2e8a` should show `2e8a:000c`. Try another USB port.
- "never acknowledged power-up" or a transfer error: SWDIO and SWDCLK swapped, a bad GND, the clock off,
  or the header isn't SWD on hardware 6.1. Try `--khz 200`.
- "CTRL-AP IDR ... not an nRF52": stop; it's not the chip we think.

## What the answer means
- **Unlocked**: we have a full backup before anything else is tried, and our own firmware can go on over
  SWD later (the Glance bootloader's signing doesn't apply over SWD).
- **Locked, build code before G0**: the older nRF52832 revisions can be unlocked without erasing by voltage
  glitching (CVE-2020-27211). That's a project of its own; nothing here does it.
- **Locked, build code G0 or later**: hardened APPROTECT. Any change means erasing the chip, so Glance's
  firmware would be gone from that clock. Decide with Greg first; this script won't do it.

The G0 line comes from pyOCD's nRF52 table, not from Nordic's documents: check it there before deciding.

## Later, not built: the external SPI flash (header XP2)
XP2 on v5.3: CS, MISO, CLK, MOSI, GND, Vdds, labeled "Flash" (likely the sounds and pictures). From the
1.6.7 firmware (Poindexter, 2026-12-15, not seen on a board): the nRF52 drives it on SPIM1 at 8 MHz, mode 0,
SCK P0.07, MOSI P0.08, MISO P0.06, CS P0.05; P0.21 is the pin reset. Reading it
over SWD would mean making the nRF52 run code or drive its SPI peripheral, which this read-only script won't
do. The safer way is a separate SPI reader (a CH341A with `flashrom -r`, or sniffing XP2 with a logic
analyzer while the clock plays a sound), but a CH341A powers the flash from outside, which back-feeds the
whole board. Plan it once the board photos show what's on XP2.

## Writing our own firmware (glance_flash.py, family clock only)

The family clock ran our test firmware `firmware/hello` from 2026-12-15 (built with `make` in that folder):
three beeps at start, one every 30 s for 5 minutes, and a status block in RAM that `peek` reads.

    ~/.venvs/glance-swd/bin/python glance_flash.py peek
    ~/.venvs/glance-swd/bin/python glance_flash.py write firmware/hello/hello.hex --backup ~/glance-clock-swd/2026-12-15-family --yes
    ~/.venvs/glance-swd/bin/python glance_flash.py restore ~/glance-clock-swd/2026-12-15-family --yes

`restore` puts the stock 1.6.7 firmware (bootloader, app and UICR) back from the 2026-12-15 backup. A second
copy of that backup is in `/mnt/archive-media/glance-clock-swd/`. Without `--yes` either command only checks
and prints its plan. It refuses anything but the family clock, a locked or hardened chip, a backup of another
chip or one whose SHA256SUMS don't match, and an image that leaves flash and UICR or writes UICR.APPROTECT.

Two things the stock firmware does that matter when writing:
- Its watchdog runs (about 0.6 s) and only a pin or power-on reset stops it; a soft reset doesn't. The
  script feeds it before every flash-algorithm step, and our firmware must feed it too.
- Its interrupts keep running, so the script resets and halts the chip before pyOCD's flash algorithm,
  which they would otherwise overwrite in RAM ("flash init timed out").
