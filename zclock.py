"""A Glance Clock on our own firmware (firmware/zephyr, app 0.8.2+): glanced's driver for it.

Two ways to set one up in config.toml:
    [mirrors.family]              # shows what another clock does: its list, its alerts, its countdowns
    address = "F6:E0:EB:4A:DC:85"
    of = "shop"                   # the clock it shows (default: the first clock)
    gtd = true                    # and Greg's GTD today list, its open items in turn
or
    [clocks.shop]                 # a clock of its own, with its own sources, as a stock clock has
    address = "F6:E0:EB:4A:DC:85"
    kind = "zephyr"
    gtd = true                    # and its [words] source runs for the words round its rings
Either takes quiet_hours = [from, till] (23 to 4 by default): no sounds then; and claude = true or "dry"
(claudeask.py).

It stands in for glanced.Clock where the sources and the panel reach a clock (alert, notify, countdown,
refresh_ring, play, the unread list, mute), and drives the firmware's own Bluetooth services instead
of stock's protocol:
- What's on the unread list goes on the clock as messages (up to MAX_SHOWN, check-ins first, then the
  newest, then the GTD item): the text scrolls across the matrix and the inner ring breathes in the item's
  colour. Timers, pickups, drop-offs and hard stops wait until they're due; started markers stay off.
- A press of the clock's side button answers the message on show, and the bridge does what that item's
  laptop pop-up button does (glanced's act): a check-in's Took it, a due pickup's Picked up, a drop-off's
  Arrived, Dismiss for the rest. One with no button to press (a timer not yet rung, the GTD item) is only
  hidden until it changes.
- The GTD item's colour follows its project, and on 0.20 the outer ring is painted under the agenda for it (todo.py).
- Alerts not kept (answers like "MEDS DONE") show as a message for TRANSIENT_S, then go. A repeat about an item
  that's on the clock ("MEDS NOW" every 10 min) brings that item's message to the front with its sound instead,
  so a press then answers the item.
- The countdown that stock draws on its ring runs on the firmware's timer (ring 1), which rings by itself.
- With claude = true (or "dry"), Claude's sessions waiting on Greg with a question go on as messages too, a
  name tag each ("ERNIE ?") put ahead of the GTD item so the inner ring breathes Claude's orange; a press on
  one types nothing while the clock shows only tags ("dry" logs what it would have typed: claudeask.py).
- The time is set on every link and every hour.
- On app 0.14 or later (its rings service is there, looked for on every link) the four rings each have a steady
  job fed from here (zrings.py): the agenda, how long, the weather and Claude's sessions. Then Claude's name
  tags stay off the messages (the sessions' lights show them) and so does ON BATTERY (the clock shows its own).
- An alert with bell (an email rule with bell = true: a sale) cues the party show on the rings (zshows plays it
  even over the message; one at a time, however many sales come together) and its message carries the drop-off box
  on 0.18. Only on a clock of its own: a mirror of a stock clock gets the message, not the bell.
- On 0.19 or later: the moon in quiet hours (the night flag {9, 1} as they start, {9, 0} as they end, and again on
  every link; the firmware works out the phase), the truck on a package, and a sale's own sound (0xFD, made in the
  firmware) in place of its rule's.
- On 0.18 or later (the running image's version is read over MCUmgr on every link) a message starts with its item's
  8x8 icon: a car on a pickup, a box on a drop-off, a pill on a check-in, an envelope on a text or an email, a calendar
  on an event, Claude's spark on a question; the agenda's entries get theirs in zrings.py.
The firmware takes one link at a time, so glanced lets go of the clock while a script holds it:
glance_update.py and glance_show.py (firmware/zephyr/zhold.py) leave a hold file named for the clock and
their pid in $XDG_RUNTIME_DIR, kept fresh while they run; glanced takes the clock back once none is fresh
with its pid alive. The other firmware scripts don't hold it yet: they can't reach the clock while glanced runs.
The firmware's light shows and words round the rings stand in for stock's Screensaver and Words screens
(zshows.py, app 0.9.0+); a message that comes while they play stops them, so its breathing ring shows.
Not here: stock's other scenes (status ring, Claude's face, forecast, schedule), its settings (brightness,
night mode, quiet hours), its light flash, and stopping a sound (the firmware has no stop).
"""
import asyncio
import contextlib
import datetime
import json
import logging
import os
import re
import struct
import time
import unicodedata
from pathlib import Path

from bleak import BleakClient
from bleak.backends.bluezdbus.manager import get_global_bluez_manager
from bleak.backends.device import BLEDevice

import claudeask
import desktop
import marker
import pickups
import todo
import unread
import zrings
from glance import clock_text, pb

log = logging.getLogger("glanced.zclock")

UUID = "3c0a1f{:02x}-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
TIME_CHR, SOUND_CHR, SENSORS_CHR, TIMERS_CHR, MSG_CHR = (UUID.format(n) for n in (0x01, 0x21, 0x41, 0x51, 0x61))
MAX_SHOWN = 3        # the firmware holds 4 messages; one is kept free for a passing alert
TRANSIENT_S = 15
POLL_S = 1           # how often the clock is asked whether a message was answered: two presses are 1.5 s apart at least
TIME_EVERY_S = 3600
RETRY_S, RETRY_MAX_S = 5, 300
HOLD_CHECK_S = 2
HOLD_FRESH_S = 120   # zhold touches its file every 30 s: an older one was left by a killed script
RING_MAX_S = 24 * 3600  # the firmware's timer is at most a day
RANG_KEPT_S = 600    # timers.c: an ended timer rings until answered, at most 10 minutes
QUIET_HOURS = (23, 4)  # the shop clock's quiet hours
NO_SOUND = 0xFF
WAIT_KINDS = ("pickup", "dropoff", "timer", "stages", "stop", "delivery")  # shown only once due (a package: its day)
GTD = Path.home() / ".local" / "bin" / "gtd"
GTD_EVERY_S, GTD_TURN_S = 120, 180  # read the list every 2 min; each open item has the message for 3 min
GTD_SECTIONS = ("attention", "step", "quick")  # as the shop clock's words screen (clock-words-gtd): no clean-up
GTD_COLOR = "LightSlateBlue"
VOLUME_AT_FIRST = 50  # the firmware's 128 of 255, before anything is set
SENSE_EVERY_S = 5    # how often the power lines are read; a change counts once two reads in a row agree
SENSE_FAILED_S = 60  # after a failed read (an older firmware with no sensors, a link going)
POWER_TEXT = "ON BATTERY - PLUG ME IN"
POWER_SOURCE = "power"
# MCUmgr's SMP over Bluetooth (the firmware's OTA): image state, read for the running version
SMP_CHR = "da2e7828-fbce-4e01-ae9e-261174997c48"
SMP_SEQ = 0x47
SMP_STATE_READ = bytes([0, 0, 0, 1, 0, 1, SMP_SEQ, 0, 0xA0])  # read, length 1, group 1 (image), command 0, an empty map
SMP_WAIT_S = 5
ICON_KINDS = {"pickup": zrings.CAR, "dropoff": zrings.BOX, "checkin": zrings.PILL, "claude": zrings.SPARK,
              "delivery": zrings.TRUCK}
ICON_SOURCES = {"mail": zrings.ENVELOPE, "text": zrings.ENVELOPE, "calendar": zrings.CALENDAR}
PANEL_ICONS = dict(zip(range(1, 10), "🚗💊✉✨🔌🔋📦📅🚚"))  # the panel's stand-ins for the clock's icons
NIGHT_FROM = SALE_SOUND_FROM = (0, 19, 0)
SALE_SOUND = 0xFD     # 0.19's clack and bell
CUE_KEEP_S = 15 * 60  # a cue (zshows) that can't play within this (quiet hours, the battery) is dropped
SALE_SHOW = "party"

# stock's colour names (glance.proto) as RGB, at full strength: the LEDs show hue, the clock sets brightness
COLORS = {
    "black": (200, 200, 200), "darkgoldenrod": (184, 134, 11), "darkorange": (255, 140, 0), "olive": (128, 128, 0),
    "orangered": (255, 69, 0), "red": (255, 0, 0), "maroon": (128, 0, 0), "darkmagenta": (139, 0, 139),
    "mediumvioletred": (199, 21, 133), "brown": (165, 42, 42), "indigo": (75, 0, 130),
    "blueviolet": (138, 43, 226), "white": (200, 200, 200), "lightslateblue": (132, 112, 255),
    "royalblue": (65, 105, 225), "blue": (0, 0, 255), "cornflowerblue": (100, 149, 237), "skyblue": (135, 206, 235),
    "turquoise": (64, 224, 208), "aqua": (0, 255, 255), "mediumspringgreen": (0, 250, 154),
    "limegreen": (50, 205, 50), "darkgreen": (0, 100, 0), "lime": (0, 255, 0), "lawngreen": (124, 252, 0),
}


def rgb(name):
    """A stock colour name as RGB scaled up to full strength; unknown names (Google1..29) are white."""
    r, g, b = COLORS.get(str(name).lower(), COLORS["white"])
    top = max(r, g, b) or 1
    return tuple(min(255, v * 255 // top) for v in (r, g, b))


def sound_number(name):
    """A stock sound name as the firmware's sound number (the WAVs on its flash, in stock's order), or
    NO_SOUND. ValueError on a name stock doesn't have. The order is a guess: Waves = 0, Rise = 1 ..."""
    for key, val in pb.Sound.items():
        if key.lower() == str(name).lower():
            return NO_SOUND if val == 0 else val - 1
    raise ValueError(f"unknown sound {name!r}")


ICON_WORDS = {"heart": "<3", "deg": "o"}


def plain_text(text):
    """The words as the firmware's ASCII font can draw them: {icon} names dropped (a few kept as
    look-alikes), quotes and dashes made plain, accents folded, the rest left out."""
    text = re.sub(r"\{(\w+)\}", lambda m: f" {ICON_WORDS.get(m[1].lower(), '')} ", str(text))
    text = unicodedata.normalize("NFKD", clock_text(text)).encode("ascii", "ignore").decode()
    return " ".join(text.split())[:120]


def wanted(items, now):
    """The items that belong on the clock now, at most MAX_SHOWN: check-ins first, then the newest, and
    Claude's questions in what room is left."""
    def due(item):
        return item.get("kind") not in WAIT_KINDS or item.get("done") or item.get("due", 0) <= now
    shown = [i for i in items if i.get("kind") != marker.KIND and due(i) and plain_text(unread.shown(i))]
    shown.sort(key=lambda i: (i.get("kind") != "checkin", i.get("kind") == "claude", i.get("kind") == "delivery",
                              -i.get("time", 0)))  # a package gives way to what's due
    return shown[:MAX_SHOWN]


def about(item, text):
    """Whether an alert's text is about this item: its own text again, or pickups.watch's repeat for it
    ("MEDS NOW", "PICKUP NOW SAM", "STOP 5 MIN")."""
    words = plain_text(text)
    if words and words == plain_text(unread.shown(item)):
        return True
    spec = pickups.KINDS.get(item.get("kind"))
    if not spec:
        return False
    name = plain_text(item.get("name", ""))
    lead = spec["label"] or plain_text(item.get("say") or name)
    return bool(lead) and words.startswith(lead + " ") and (not spec["label"] or not name or words.endswith(" " + name))


def press_action(item, now):
    """What a press on the clock does to this item: the first button of its laptop pop-up (desktop.describe),
    "clear" for one that has none there (a text), or None where the button would cancel something, and
    for the GTD item."""
    if item.get("kind") == "gtd":
        return None
    described = desktop.describe(item, now)
    if described is None:
        return "clear"
    buttons = described[2]
    if not buttons or buttons[0][0] == "cancel":
        return None
    return buttons[0][0]


# The rings' full level: 254 on firmware 0.15 (it caps it at 128 on battery itself), read as 128 by 0.14; 255 = follow
# the light sensor again
BRIGHTNESS_MAX, BRIGHTNESS_AUTO = 254, 255


def volume_byte(percent):
    """The panel's 0..100 as the firmware's volume (sound.c: 0..255, 128 at first; 255 is a full-scale sample)."""
    return round(percent * 255 / 100)


def brightness_byte(name, value):
    """config.toml's brightness for the rings: "max", 0..254 or "auto" (the clock's light sensor, as at boot), as the
    byte of the firmware's {5, level} (messages.c); None leaves it to the clock."""
    if value is None:
        return None
    if value in ("max", "auto"):
        return BRIGHTNESS_MAX if value == "max" else BRIGHTNESS_AUTO
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= BRIGHTNESS_MAX:
        return value
    log.warning('%s: brightness should be "max", "auto" or 0..%d; left to the clock', name, BRIGHTNESS_MAX)
    return None


def power_of(data):
    """The sensors characteristic's read (sensors.c: four uint16 mV, then the inputs: bit 0 P0.11 power good,
    bit 1 P0.12 charging, 1 = high = not active) as "battery" (no USB power), "charging" or "usb" (charged)."""
    if len(data) < 9:
        raise ValueError(f"a sensors read of {len(data)} bytes")
    if data[8] & 1:
        return "battery"
    return "usb" if data[8] & 2 else "charging"


def looks(data):
    """A message's colour and text, not its id or sound: what a change on the list must redraw."""
    return data[2:5] + data[6:]


def message_bytes(mid, color, sound, text, icon=None):
    """A message as messages.c takes it: id, colour, sound, then up to 120 characters (a 0.18 icon first)."""
    words = plain_text(text)
    if icon:  # the icon and its space take two of the 120: the words give way, not the icon
        words = words[:118].rstrip()
    return bytes([1, mid, *color, sound]) + zrings.with_icon(icon, words).encode()


def icon_of(item):
    """The 0.18 icon for an item's message (zrings' bytes), or None: a sale's (bell) is the box."""
    if item.get("bell"):
        return zrings.BOX
    return ICON_KINDS.get(item.get("kind")) or ICON_SOURCES.get(item.get("source"))


class _Break:
    pass


def cbor(data):
    """A small CBOR decoder for MCUmgr's answers: integers, strings, arrays, maps, true, false and null, of definite or
    indefinite length (zcbor writes the latter), tags passed over. ValueError on anything else or a short answer."""
    data = bytes(data)

    def take(i, n):
        if i + n > len(data):
            raise ValueError("short CBOR")
        return data[i:i + n], i + n

    def until_break(i):
        out = []
        while True:
            value, i = item(i)
            if isinstance(value, _Break):
                return out, i
            out.append(value)

    def item(i):
        (head,), i = take(i, 1)
        major, info = head >> 5, head & 31
        if major == 7:
            if info == 31:
                return _Break(), i
            if info in (20, 21, 22, 23):
                return {20: False, 21: True}.get(info), i
            raise ValueError(f"CBOR simple value {info}")
        if info == 31:
            if major not in (2, 3, 4, 5):
                raise ValueError("CBOR indefinite length on a number")
            parts, i = until_break(i)
            if major in (2, 3):
                return (b"" if major == 2 else "").join(parts), i
            if major == 4:
                return parts, i
            if len(parts) % 2:
                raise ValueError("CBOR map with a key and no value")
            return dict(zip(parts[::2], parts[1::2])), i
        if info < 24:
            n = info
        elif info <= 27:
            raw, i = take(i, 1 << (info - 24))
            n = int.from_bytes(raw, "big")
        else:
            raise ValueError(f"CBOR length {info}")
        if major == 0:
            return n, i
        if major == 1:
            return -1 - n, i
        if major in (2, 3):
            raw, i = take(i, n)
            return (raw.decode() if major == 3 else raw), i
        if major == 6:
            return item(i)
        out = []
        for _ in range(n if major == 4 else 2 * n):
            value, i = item(i)
            if isinstance(value, _Break):
                raise ValueError("CBOR break inside a counted array or map")
            out.append(value)
        return (out if major == 4 else dict(zip(out[::2], out[1::2]))), i

    try:
        value, _ = item(0)
    except (TypeError, RecursionError) as e:  # a text chunk that isn't text, a list as a map key, tags in tags
        raise ValueError(f"bad CBOR: {e}") from None
    if isinstance(value, _Break):
        raise ValueError("CBOR break with nothing open")
    return value


def image_version(answer):
    """The running image's version ("0.18.0") from MCUmgr's answer to SMP_STATE_READ; None if no image is marked
    active. ValueError on an answer that isn't one."""
    if len(answer) < 8 or answer[0] & 7 != 1 or answer[4:6] != b"\x00\x01" or answer[6] != SMP_SEQ or answer[7] != 0:
        raise ValueError(f"not an image state answer: {bytes(answer[:8]).hex()}")
    body = cbor(answer[8:8 + int.from_bytes(answer[2:4], "big")])
    images = body.get("images") if isinstance(body, dict) else None
    if not isinstance(images, list):
        raise ValueError(f"no images in the answer (rc {body.get('rc') if isinstance(body, dict) else body!r})")
    return next((i["version"] for i in images if isinstance(i, dict) and i.get("active") is True
                 and isinstance(i.get("version"), str)), None)


def version_tuple(version):
    """"0.18.0" as (0, 18, 0); () for None or one that doesn't read."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", version or "")
    return tuple(map(int, m.groups())) if m else ()


async def firmware_version(client, wait=SMP_WAIT_S):
    """The linked clock's running version, asked over MCUmgr (SMP image state): the answer comes as notifications,
    collected until the length in its header is in."""
    got, done = bytearray(), asyncio.Event()

    def heard(_char, data):
        got.extend(data)
        if len(got) >= 8 and len(got) >= 8 + int.from_bytes(got[2:4], "big"):
            done.set()

    await client.start_notify(SMP_CHR, heard)
    try:
        await client.write_gatt_char(SMP_CHR, SMP_STATE_READ, response=False)
        await asyncio.wait_for(done.wait(), wait)
    finally:
        with contextlib.suppress(Exception):
            await client.stop_notify(SMP_CHR)
    return image_version(bytes(got))


def hold_dir():
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def held(addr, now=None):
    """Whether a script holds the clock (firmware/zephyr/zhold.py): a hold file named for the clock and a
    pid that still runs, touched within HOLD_FRESH_S."""
    now = time.time() if now is None else now
    for path in hold_dir().glob(f"glance-hold-{addr.replace(':', '').upper()}.*"):
        try:
            pid = int(path.suffix[1:])
            fresh = now - path.stat().st_mtime < HOLD_FRESH_S
        except (OSError, ValueError):
            continue
        if pid <= 1 or not fresh:
            continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:  # alive, another user's
            pass
        return True
    return False


async def held_link(addr):
    """The clock as a device BlueZ is still linked to with no one using it (a test script that was stopped
    leaves that, and the clock doesn't advertise while linked, so a scan can't find it), for bleak to take
    the link over; else the address, for bleak to scan for."""
    try:
        manager = await get_global_bluez_manager()
        path = f"{manager.get_default_adapter()}/dev_{addr.upper().replace(':', '_')}"
        if manager.is_connected(path):
            return BLEDevice(addr, None, {"path": path})
    except Exception as e:  # no adapter powered, BlueZ restarting: the scan says what's wrong
        log.debug("BlueZ lookup of %s failed: %s", addr, e)
    return addr


async def gtd_today_items():
    """The open items on Greg's GTD today list (gtd today), in GTD_SECTIONS order, each as todo.entry keeps it (title,
    `what` project tags, when_tag, on_day, where, note); none before today's list is made."""
    proc = await asyncio.create_subprocess_exec(str(GTD), "today", "--json", stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("gtd took over 30 s") from None
    if proc.returncode:
        raise RuntimeError(f"gtd failed ({proc.returncode})")
    day = json.loads(out)
    if day.get("day") != datetime.date.today().isoformat():
        return []
    sections = {s.get("key"): s.get("items") or [] for s in day.get("sections") or []}
    return [todo.entry(i) for key in GTD_SECTIONS for i in sections.get(key, []) if not i.get("done_at") and i.get("title")]


async def gtd_today():
    """The titles of gtd_today_items."""
    return [i["title"] for i in await gtd_today_items()]


class ZClock:
    kind = "zephyr"

    def __init__(self, name, addr, quiet_hours=QUIET_HOURS, owner=None, gtd=False):
        self.name = name
        self.addr = addr
        self.quiet_hours = tuple(quiet_hours)
        self.owner = owner               # a mirror's: the clock whose list and alerts it shows
        self.gtd = gtd
        self.gtd_items = []              # the open GTD items (todo.entry), in turn on the matrix
        self.todo_cfg = None             # [clocks.<name>.todo]: project colours and shows (todo.py)
        self.client = None
        self.ready = False               # linked, and the clock's messages put right (start_fresh)
        self.lock = asyncio.Lock()
        self.unread = owner.unread if owner else unread.Unread(name)
        self.ring = None                 # (due, item id) on the firmware's timer
        self.ring_unknown = True         # after a link the timer may run one we no longer know about
        self.events = []                 # calendar events, from calwatch
        self.last_alert = 0.0
        self.woken = asyncio.Event()
        self.changed = asyncio.Event()   # look at the unread list now
        self.mute_path = Path(__file__).resolve().parent / f"mute-{name}.json"
        self.muted = self.load_muted()
        self.volume = self.load_volume()  # 0..100, or None: the firmware's own level (read on the next link)
        self.power = None                # "usb", "charging", "battery"; None until read (power_loop)
        self.act = None                  # glanced.make_app's act: (clock, item, action) -> what to say
        self.ids = {}                    # item id -> message id
        self.shown = {}                  # message id on the clock -> (item id or None, bytes sent)
        self.passing = {}                # message id of a passing alert -> monotonic time it goes
        self.hidden = {}                 # item id -> the item as it was when a press hid it
        self.answer_seen = "unknown"     # (message id, seconds since, monotonic time) of the clock's last answer
        self.next_id = 1
        self.time_set = 0.0
        self.rings_until = 0.0           # monotonic time a light show or words on the rings end (zshows)
        self.rings_playing = None        # (what, wall time it ends): the show's name or the words (zshows), for the panel
        self.rings_paused = None         # why the rings are left alone now, or None (zshows.why_not)
        self.claude = None               # claudeask.ClaudeAsk, when Claude's questions come here
        self.claude_items = []           # its items: the questions waiting on Greg
        self.asked = {}                  # {message id: the question its name tag went on for}
        self.written_at = {}             # message id -> monotonic time it was last put on the clock
        self.changes = []                # monotonic times a message was put on or taken off the clock, recent ones
        self.answering = None            # the task typing an answer to one of Claude's questions
        self.press_at = None             # (earliest, latest) monotonic time of the press new_answer found
        self.order = []                  # the message ids on the clock at the last look, oldest first
        self.tasks = set()
        self.brightness = None           # the rings' brightness byte sent on every link, or None (brightness_byte)
        self.own_rings = False           # the linked clock runs 0.14 or later: its rings take the feeds (zrings.py)
        self.feed = None                 # zrings.Feed, while rings_loop runs
        self.shop_url = None             # the shop app, for how long (its clock-in)
        self.forecast_cfg = None         # [clocks.<name>.forecast], for the weather on ring 2
        self.checkins = None             # checkins.Checkins, for the check-ins coming up on the agenda
        self.firmware = None             # the linked clock's version ("0.18.0"), read on every link; None if unread
        self.icons = False               # it's 0.18 or later: messages and agenda entries start with an icon
        self.version = ()                # self.firmware as a tuple, (0, 19, 0); () if unread
        self.night_sent = None           # the night flag last sent on this link (0.19), or None
        self.cues = []                   # what the rings play next, ahead of their turns (zshows.Rings.play_cue)

    # --- the link -----------------------------------------------------------------------------------
    @property
    def connected(self):
        return bool(self.client and self.client.is_connected)

    async def keep_connected(self):
        """Hold the link: retried 5 s after it drops, and less and less often (to 5 min) while the clock
        can't be reached. On every link: the time, then the clock's messages put right."""
        delay = RETRY_S
        while True:
            if held(self.addr):
                log.info("%s: a script holds the clock (a hold file in %s): letting it be", self.name, hold_dir())
                while held(self.addr):
                    await asyncio.sleep(HOLD_CHECK_S)
                log.info("%s: the script is done: taking the clock back", self.name)
                delay = RETRY_S
            linked = False
            lost = asyncio.Event()
            client = None
            try:
                client = BleakClient(await held_link(self.addr), disconnected_callback=lambda _, lost=lost: lost.set())
                await client.connect(timeout=20)
                self.client, self.ready, linked = client, False, True
                if held(self.addr):  # a script came while this was connecting: let go at once
                    continue
                self.own_rings = zrings.has_rings(client)
                await self.learn_firmware(client)
                log.info("%s: connected to %s (our firmware%s%s)", self.name, self.addr,
                         f" {self.firmware}" if self.firmware else "", ", with its own rings" if self.own_rings else "")
                await self.set_time()
                try:
                    await self.send_volume()
                except Exception as e:  # not worth the link: the messages matter more
                    log.warning("%s: volume not sent: %s", self.name, str(e) or type(e).__name__)
                try:
                    await self.send_brightness()
                except Exception as e:  # nor this
                    log.warning("%s: brightness not sent: %s", self.name, str(e) or type(e).__name__)
                await self.start_fresh()
                self.ready = True
                self.changed.set()
                while not lost.is_set() and not held(self.addr):
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(lost.wait(), HOLD_CHECK_S)
                if lost.is_set():
                    log.warning("%s: disconnected", self.name)
            except Exception as e:  # BLE errors come in many types; just retry
                log.warning("%s: link failed: %s; trying again in %d s", self.name,
                            str(e) or type(e).__name__, RETRY_S if linked else delay)
            finally:
                self.ready = False
                if client is not None:  # a link that failed half-way mustn't stay up: the firmware takes one
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.disconnect(), 20)
            if linked:
                delay = RETRY_S
            for _ in range(int(delay / HOLD_CHECK_S)):  # a hold coming meanwhile is seen at once
                if held(self.addr):
                    break
                await asyncio.sleep(HOLD_CHECK_S)
            if not linked:
                delay = min(delay * 2, RETRY_MAX_S)

    async def learn_firmware(self, client):
        """The linked clock's version, and whether it draws icons; unread (an answer that didn't come), no icons."""
        self.firmware, self.icons, self.version, self.night_sent = None, False, (), None
        try:
            async with self.lock:
                self.firmware = await firmware_version(client)
            if self.firmware is None:
                log.warning("%s: firmware version not read: no image marked active", self.name)
        except Exception as e:  # not worth the link: it only means no icons
            log.warning("%s: firmware version not read: %s", self.name, str(e) or type(e).__name__)
        self.version = version_tuple(self.firmware)
        self.icons = self.version >= zrings.ICONS_FROM

    def icon(self, item):
        """The icon for an item's message on this clock: only from 0.18 (on 0.17 the bytes show as '?')."""
        return zrings.drawn(self, icon_of(item))

    async def resync(self):  # glanced.Clock's; here the time is set every hour (sync_loop)
        await asyncio.Event().wait()

    async def _write(self, char, data):
        if not self.connected:
            raise ConnectionError("clock not connected")
        async with self.lock:
            await self.client.write_gatt_char(char, data, response=True)
        if char == MSG_CHR and data[0] in (1, 2):
            mono = time.monotonic()
            if data[0] == 1:
                self.written_at[data[1]] = mono
            self.changes = [t for t in self.changes if t > mono - 3600] + [mono]

    async def _read(self, char):
        if not self.connected:
            raise ConnectionError("clock not connected")
        async with self.lock:
            return bytes(await self.client.read_gatt_char(char))

    async def set_time(self):
        now = time.time()
        offset = time.localtime(now).tm_gmtoff // 60
        await self._write(TIME_CHR, struct.pack("<Ih", int(now), offset))
        self.time_set = now
        log.info("%s: time set", self.name)

    async def start_fresh(self):
        """After a link: clear the clock's messages (it may hold ones from before a bridge restart), then act on
        a press made while the link was down; the timer is put right by _ring."""
        pressed = self.new_answer(await self._read(MSG_CHR))
        entry = self.shown.get(pressed)
        await self._write(MSG_CHR, bytes([2, 0]))
        self.shown.clear()
        self.passing.clear()
        self.asked.clear()
        self.ring_unknown = True
        await self._ring()
        if entry:
            await self.answered(entry, time.time())

    # --- messages -----------------------------------------------------------------------------------
    def new_answer(self, data):
        """The message id of a press made since the last look, or None. The clock gives its last answer's id
        and the seconds since it: a new press is another id, or those seconds starting over. The first look
        of a run only takes note."""
        last, ago = data[5], struct.unpack_from("<I", data, 6)[0]
        mono = time.monotonic()
        seen, self.answer_seen = self.answer_seen, None if not last or ago == 0xFFFFFFFF else (last, ago, mono)
        self.press_at = None
        if self.answer_seen is None or seen == "unknown":
            return None
        if seen is None or last != seen[0] or ago + 1.5 < seen[1] + (mono - seen[2]):
            self.press_at = (mono - ago - 1, mono - ago)  # the clock counts whole seconds
            return last
        return None

    def new_id(self):
        used = set(self.shown) | set(self.ids.values())
        for _ in range(250):
            mid, self.next_id = self.next_id, self.next_id % 250 + 1
            if mid not in used:
                return mid
        self.ids.clear()  # 250 in use can't happen with MAX_SHOWN; start over rather than fail
        return self.next_id

    def item_id(self, item):
        if item["id"] not in self.ids:
            self.ids[item["id"]] = self.new_id()
        return self.ids[item["id"]]

    @property
    def gtd_titles(self):  # a new list each time: assign it, don't change it in place
        return [i["title"] for i in self.gtd_items]

    @gtd_titles.setter
    def gtd_titles(self, titles):  # titles alone: items with no project, day or note
        self.gtd_items = [todo.entry({"title": t}) for t in titles]

    def gtd_current(self, now):
        """The GTD today list's open item whose turn it is (the one on the matrix), or None."""
        if not self.gtd_items:
            return None
        return self.gtd_items[int(now // GTD_TURN_S) % len(self.gtd_items)]

    def gtd_item(self, now):
        """The GTD today list's open item whose turn it is, as an item for the clock, or None. Its colour follows its
        project (config.toml's [todo])."""
        current = self.gtd_current(now)
        if current is None:
            return None
        color = todo.color_name(current, self.todo_cfg, GTD_COLOR)
        return {"id": "gtd", "kind": "gtd", "text": f"TO DO: {current['title']}", "color": color, "time": 0}

    def listed(self, now):
        """The unread list, the GTD item, and Claude's questions (on 0.14 the sessions feed shows those)."""
        gtd = self.gtd_item(now) if self.gtd else None
        return list(self.unread.items) + ([gtd] if gtd else []) + ([] if self.own_rings else list(self.claude_items))

    async def sync_loop(self):
        """Keep the clock's messages in step with the unread list, act on its answers, and keep its time."""
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.changed.wait(), POLL_S)
            self.changed.clear()
            if not (self.ready and self.connected):
                continue
            try:
                if time.time() - self.time_set > TIME_EVERY_S:
                    await self.set_time()
            except Exception as e:
                self.time_set = time.time() - TIME_EVERY_S + 60  # again in a minute; the messages don't wait
                log.warning("%s: time set failed: %s", self.name, str(e) or type(e).__name__)
            try:
                await self.send_night()
            except ConnectionError:
                continue
            except Exception as e:  # tried again next look
                log.warning("%s: night flag not sent: %s", self.name, str(e) or type(e).__name__)
            try:
                await self.sync()
                if self.owner:  # a mirror: the owner's sources move only the owner's ring
                    await self._ring()
            except ConnectionError:
                continue
            except Exception as e:
                log.warning("%s: message sync failed: %s", self.name, str(e) or type(e).__name__)

    async def sync(self):
        """One look: what was answered, what's gone, what's wrong or missing on the clock. A press is acted
        on last, so what's written while its act runs isn't counted against this look."""
        now = time.time()
        data = await self._read(MSG_CHR)
        on_clock = set(data[1:1 + min(data[0], 4)])
        order, self.order = self.order, list(data[1:1 + min(data[0], 4)])
        pressed = self.new_answer(data)
        entry = self.shown.get(pressed) if pressed else None
        asked = self.asked.get(pressed) if pressed else None  # before an answered message's id is let go
        for mid in list(self.shown):  # gone from the clock: answered, or pushed out
            if mid not in on_clock:
                self.shown.pop(mid)
                self.passing.pop(mid, None)
                self.asked.pop(mid, None)
        items = [i for i in wanted(self.listed(now), now)
                 if not self.is_hidden(i) and not (entry and i["id"] == entry[0])]
        want = {self.item_id(i): (i, message_bytes(self.item_id(i), rgb(i.get("color", "Lime")), NO_SOUND,
                                                    unread.shown(i), self.icon(i))) for i in items}
        mono = time.monotonic()
        asks = {mid: item.get("ask") for mid, (item, _data) in want.items() if item.get("kind") == "claude"}
        for mid in sorted(on_clock):
            shown = self.shown.get(mid)
            stale = shown is None or (shown[0] is None and self.passing.get(mid, 0) <= mono) or \
                (shown[0] is not None and (mid not in want or looks(want[mid][1]) != looks(shown[1]))) or \
                (mid in asks and self.asked.get(mid) != asks[mid])
            if stale:
                await self._remove(mid)
        if any(mid not in self.shown for mid in asks):  # a tag goes on: ahead of the GTD item, so the inner
            for mid in [m for m, s in self.shown.items() if s[0] == "gtd"]:  # ring takes its orange (the oldest's)
                await self._remove(mid)
        for mid, (item, data) in sorted(want.items(), key=lambda kv: kv[1][0]["id"] == "gtd"):  # the GTD item last
            if mid not in self.shown:
                if item["id"] != "gtd" and item.get("kind") != "claude":  # those two don't stop the rings (zshows)
                    await self.stop_rings()
                await self._write(MSG_CHR, data)  # quietly: the source's own alert brings its sound
                self.shown[mid] = (item["id"], data)
                if mid in asks:
                    self.asked[mid] = asks[mid]
        live = {i["id"] for i in self.listed(now)}
        for item_id in [k for k in self.ids if k not in live]:  # forget items that left the list
            self.ids.pop(item_id)
            self.hidden.pop(item_id, None)
        if entry:
            await self.answered(entry, now, order, asked)

    async def send_night(self, now=None):
        """On 0.19: the night flag in step with the quiet hours (the moon stands in for the time on the text bar)."""
        if self.version < NIGHT_FROM:
            return
        night = self.in_quiet_hours(now)
        if night != self.night_sent:
            await self._write(MSG_CHR, bytes([9, int(night)]))
            self.night_sent = night
            log.info("%s: night %s", self.name, "on: the moon" if night else "off")

    async def _remove(self, mid):
        await self._write(MSG_CHR, bytes([2, mid]))
        self.shown.pop(mid, None)
        self.passing.pop(mid, None)
        self.asked.pop(mid, None)

    def is_hidden(self, item):
        was = self.hidden.get(item["id"])
        if was is None:
            return False
        if was != item:   # it changed (a pickup came due, a text came again, the GTD item's turn passed)
            self.hidden.pop(item["id"])
            return False
        return True

    async def answered(self, entry, now, order=None, asked=None):
        """A press on the message that showed `entry` (item id or None, bytes); order: the ids on the clock,
        oldest first, at the look before the press (None: the press came while the link was down); asked: the
        question a Claude name tag went on for."""
        item = next((i for i in self.listed(now) if i["id"] == entry[0]), None) if entry[0] else None
        if item is None:
            return  # a passing alert, or one already gone
        self.ids.pop(item["id"], None)  # if it comes back, under a new id, so its next answer can't look like this one
        if item.get("kind") == "claude":
            await self.claude_pressed(entry, item, order, asked)
            return
        action = press_action(item, now)
        if action is None or self.act is None:
            self.hidden[item["id"]] = dict(item)
            log.info("%s: button: %s hidden until it changes", self.name, unread.shown(item))
            return
        try:
            say = await self.act(self.owner or self, item, action)
            log.info("%s: button: %s on %r: %s", self.name, action, unread.shown(item), say)
        except Exception as e:
            self.hidden[item["id"]] = dict(item)
            log.warning("%s: button %s on %r failed: %s", self.name, action, unread.shown(item), e)

    def in_quiet_hours(self, now=None):
        start, end = self.quiet_hours
        hour = time.localtime(now).tm_hour
        return start <= hour or hour < end if start > end else start <= hour < end

    async def claude_pressed(self, entry, item, order, asked=None):
        """A press on one of Claude's questions: its first button typed into the session, if it may be
        (claudeask.press_counts, then ClaudeAsk.answer); not counted, the question comes back."""
        if self.claude is None or not item.get("label"):
            self.hidden[item["id"]] = dict(item)
            log.info("%s: button: %s hidden until it changes (nothing to type)", self.name, item["text"])
            return
        if getattr(self.claude, "dry", True) is False:  # the clock showed only the tag: Greg hasn't read the question
            log.info("%s: button on %r not counted: the clock shows only the tag, not the question", self.name, item["text"])
            return
        mid, shown_text = entry[1][1], entry[1][6:]
        texts = {m: s[1][6:].decode(errors="replace") for m, s in self.shown.items()}
        texts[mid] = shown_text.decode(errors="replace")
        if shown_text != message_bytes(mid, (0, 0, 0), NO_SOUND, unread.shown(item), self.icon(item))[6:] or \
                asked != item.get("ask"):
            ok, why = False, "the question changed since its tag went on"
        elif self.answering and not self.answering.done():
            ok, why = False, "still typing the last answer"
        else:
            ok, why = claudeask.press_counts(mid, self.press_at if order is not None else None, self.written_at.get(mid),
                                             self.changes, order or [], texts)
        if not ok:
            log.info("%s: button on %r not counted: %s", self.name, item["text"], why)
            return
        self.hidden[item["id"]] = dict(item)   # answered: off until it changes
        self.answering = asyncio.get_running_loop().create_task(self._answer(item))

    async def _answer(self, item):
        """Type the answer off the sync loop, which keeps looking at the clock meanwhile."""
        try:
            said = await asyncio.to_thread(self.claude.answer, item)
        except Exception as e:  # xdotool or the app's files: nothing typed, or not all of it
            said = f"failed: {str(e) or type(e).__name__}"
        log.info("%s: button: %r: %s", self.name, item["text"], said)

    def hushed(self, now=None):
        """Muted (or the clock it shows is), or in quiet hours: no sounds."""
        return self.muted or bool(self.owner and self.owner.muted) or self.in_quiet_hours(now)

    def sound_of(self, fields):
        return NO_SOUND if self.hushed() else sound_number(fields.get("sound", "Radar"))

    async def stop_rings(self):
        """A light show or words on the rings (zshows) stopped, if they're playing."""
        if self.rings_until <= time.monotonic():
            return
        self.rings_until = 0.0
        try:
            await self._write(MSG_CHR, bytes([6, 0xFF]))
            await self._write(MSG_CHR, bytes([7, 0, 0, 0, 0]))
        except Exception as e:  # the message still goes up; the rings end by themselves
            log.info("%s: stopping the rings failed: %s", self.name, str(e) or type(e).__name__)

    async def to_front(self, item, sound):
        """An item's message (again, if it's there): it comes to the front, with the sound."""
        if not plain_text(unread.shown(item)):
            return  # nothing the clock can draw
        await self.stop_rings()
        self.hidden.pop(item["id"], None)
        mid = self.item_id(item)
        data = message_bytes(mid, rgb(item.get("color", "Lime")), sound, unread.shown(item), self.icon(item))
        await self._write(MSG_CHR, data)
        self.shown[mid] = (item["id"], bytes([1, mid, *data[2:5], NO_SOUND]) + data[6:])

    async def passing_alert(self, fields):
        """A message that goes by itself after TRANSIENT_S; or, when it's about an item that belongs on the
        clock, that item's message brought to the front."""
        color, sound = rgb(fields.get("color", "Lime")), self.sound_of(fields)
        text = plain_text(fields.get("text", ""))
        if not text:
            return
        now = time.time()
        items = [i for i in wanted(self.listed(now), now) if about(i, text)]
        if len(items) == 1:
            await self.to_front(items[0], sound)
            return
        await self.stop_rings()
        mid = self.new_id()
        data = message_bytes(mid, color, sound, text)
        await self._write(MSG_CHR, data)
        self.shown[mid] = (None, data)
        self.passing[mid] = time.monotonic() + TRANSIENT_S
        asyncio.get_running_loop().call_later(TRANSIENT_S + 0.5, self.changed.set)

    def echo(self, fields):
        """An alert of the clock this one shows (glanced.Clock.echo), here too: in a task of its own, so the
        owner's alert never waits on this clock or fails for it."""
        if not (self.ready and self.connected):
            return
        task = asyncio.get_running_loop().create_task(self._echo({k: v for k, v in fields.items() if k != "strict"}))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _echo(self, fields):
        try:
            await self.passing_alert(fields)
        except Exception as e:
            log.info("%s: %r not shown here: %s", self.name, fields.get("text"), str(e) or type(e).__name__)

    async def gtd_loop(self):
        """Keep gtd_items: Greg's GTD today list, read every GTD_EVERY_S."""
        failed = None
        while True:
            try:
                items = await gtd_today_items()
                if items != self.gtd_items:
                    self.gtd_items = items
                    self.changed.set()
                failed = None
            except Exception as e:  # the Pi away, gtd missing: keep the last list
                why = str(e) or type(e).__name__
                if why != failed:
                    log.warning("%s: GTD list: %s", self.name, why)
                failed = why
            await asyncio.sleep(GTD_EVERY_S)

    # --- what glanced and its sources call ----------------------------------------------------------
    def check_fields(self, fields):
        """Bad names fail before anything is stored, as on the stock clock."""
        sound_number(fields.get("sound", "Radar"))
        for key, enum in (("color", pb.Color), ("anim", pb.Animation)):
            if key in fields and not any(k.lower() == str(fields[key]).lower() for k in enum.keys()):
                raise ValueError(f"unknown value {fields[key]!r}; try --list")
        if fields.get("priority", "high") not in ("low", "medium", "high", "highest", "critical"):
            raise KeyError(fields["priority"])

    def cue(self, why, steps, now=None, keep_s=CUE_KEEP_S):
        """Something for the rings to play next (zshows): steps [("show", name) or ("words", (text, rgb))], in turn."""
        now = time.time() if now is None else now
        self.cues.append({"why": why, "steps": list(steps), "until": now + keep_s})

    async def alert(self, source, keep=False, flash=False, **fields):
        """Show an alert; with keep, also add it to the unread list (even if the clock is offline), where
        the same text again counts up the item already there. With bell (a sale), the party show too. True once
        shown."""
        self.check_fields(fields)
        if fields.get("bell") and not any(c["why"] == "sale" for c in self.cues):
            self.cue("sale", [("show", SALE_SHOW)])
        sound = self.sound_of(fields)
        if fields.get("bell") and sound != NO_SOUND and self.version >= SALE_SOUND_FROM:
            sound = SALE_SOUND
        if keep:
            item = self.unread.add({k: v for k, v in fields.items() if k != "strict"}, source, merge=True)
            await self.to_front(item, sound)
        else:
            await self.passing_alert(fields)
        self.last_alert = time.time()
        return True

    async def notify(self, flash=False, quiet=None, **fields):
        self.check_fields(fields)
        await self.passing_alert(fields)
        self.last_alert = time.time()
        return True

    async def show(self, data, flash=False, quiet=None):
        raise RuntimeError("this clock takes no stock notices")

    async def write(self, data, quiet=None):
        raise RuntimeError("this clock takes no stock commands")

    async def flash(self):
        return  # no light flash on our firmware yet

    def wake(self):
        woken, self.woken = self.woken, asyncio.Event()
        woken.set()
        self.changed.set()

    async def play(self, sound):
        n = sound_number(sound)
        if n != NO_SOUND:
            await self._write(SOUND_CHR, bytes([n]))

    async def countdown(self, due, owner, text):
        for item in self.unread.items:
            if item["id"] == owner:
                item.update(ring_due=due, ring_text=plain_text(text)[:24] or "TIME")
        self.unread._save()
        await self.refresh_ring()

    async def refresh_ring(self):
        """Called on every change and from the sources' own loops: the messages and the timer looked at."""
        self.changed.set()
        await self._ring()

    async def _ring(self):
        """The firmware's timer runs the wanted countdown (a running staged timer first, else the soonest within
        a day), or none."""
        now = time.time()
        wanted_ring = [i for i in self.unread.items if 0 < i.get("ring_due", 0) - now <= RING_MAX_S]
        best = min(wanted_ring, key=lambda i: (not i.get("stages"), i["ring_due"]), default=None)
        try:
            if best is None:
                if self.ring_unknown or (self.ring and self.ring[0] > now):
                    await self._write(TIMERS_CHR, bytes([5]))
                    self.ring, self.ring_unknown = None, False
                return
            if self.ring == (best["ring_due"], best["id"]) and not self.ring_unknown:
                return
            secs = max(1, round(best["ring_due"] - now))
            await self.stop_rings()
            await self._write(TIMERS_CHR, bytes([1]) + struct.pack("<I", secs))
            self.ring, self.ring_unknown = (best["ring_due"], best["id"]), False
        except ConnectionError:
            pass  # put right on the next link (start_fresh)
        except Exception as e:
            log.warning("%s: countdown failed: %s", self.name, e)

    def panel_json(self, now=None):
        """What the panel draws this clock's face from: the messages on it (oldest first, as it has them), its
        countdown, its quiet hours, and what the rings play or why they're left alone."""
        now = time.time() if now is None else now
        messages = []
        for mid in self.order:
            entry = self.shown.get(mid)
            if entry and len(entry[1]) >= 6:
                data = entry[1]
                messages.append({"text": data[6:].decode("ascii", "replace").translate(PANEL_ICONS), "rgb": list(data[2:5])})
        playing = self.rings_playing if self.rings_playing and self.rings_playing[1] > now else None
        rang = self.ring and self.ring[0] > now - RANG_KEPT_S  # an ended timer rings on the clock up to 10 minutes
        return {"messages": messages, "quiet_hours": list(self.quiet_hours),
                "ring": {"due": self.ring[0], "id": self.ring[1]} if rang else None,
                "rings": {"playing": playing[0], "until": playing[1]} if playing and self.connected else None,
                "rings_paused": self.rings_paused if self.connected else "not linked",
                "feeds": self.feed.json() if self.feed and self.own_rings and self.connected else None,
                "firmware": self.firmware if self.connected else None}

    # --- what the panel asks for that stock has and this clock hasn't -------------------------------
    async def read_settings(self):
        raise RuntimeError("this clock (our firmware) has none of stock's settings; it sets its own brightness")

    async def update_settings(self, **_):
        await self.read_settings()

    async def read_state(self):
        raise RuntimeError("this clock (our firmware) has no stock State")

    # --- mute, as glanced.Clock, and the volume, saved with it in mute-<name>.json ------------------
    def saved_sound(self):
        try:
            data = json.loads(self.mute_path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def load_muted(self):
        return self.saved_sound().get("muted") is True

    def load_volume(self):
        v = self.saved_sound().get("volume")
        return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100 else None

    def save_sound(self, muted, volume):
        tmp = self.mute_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"muted": muted, **({} if volume is None else {"volume": volume})}))
        tmp.replace(self.mute_path)

    def set_muted(self, muted):
        if not isinstance(muted, bool):
            raise ValueError("mute must be true or false")
        self.save_sound(muted, self.volume)
        self.muted = muted

    async def set_volume(self, volume):
        """0..100: saved, then sent if the clock is linked (else on the next link). Returns it as saved."""
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not 0 <= volume <= 100:
            raise ValueError("volume must be 0 to 100")
        volume = int(round(volume))
        self.save_sound(self.muted, volume)
        self.volume = volume
        if self.connected:
            try:
                await self.send_volume()
            except Exception as e:  # saved: it goes on the next link
                log.warning("%s: volume not sent: %s", self.name, str(e) or type(e).__name__)
        log.info("%s: volume %d%%", self.name, volume)
        return volume

    async def send_volume(self):
        """The saved volume to the clock; with none saved yet, the clock's own level is read instead (not saved)."""
        if self.volume is None:
            data = await self._read(SOUND_CHR)
            if len(data) >= 3:
                self.volume = round(data[2] * 100 / 255)
            return
        await self._write(SOUND_CHR, bytes([2, volume_byte(self.volume)]))

    async def send_brightness(self):
        """config.toml's brightness to the clock (it keeps it until a power loss: sent on every link)."""
        if self.brightness is not None:
            await self._write(MSG_CHR, bytes([5, self.brightness]))

    # --- power ------------------------------------------------------------------------------------------
    async def rings_loop(self):
        """On 0.14 or later, every zrings.STEP_S: the agenda, Claude's sessions, how long and the weather
        (zrings.Feed); everything sent again on each new link. On an older clock it only waits."""
        self.feed = zrings.Feed(self)
        linked = None
        while True:
            await asyncio.sleep(zrings.STEP_S)
            if not (self.ready and self.connected and self.own_rings):
                linked = None
                continue
            try:
                if linked is not self.client:
                    await self.feed.on_link()
                    linked = self.client
                else:
                    await self.feed.step(time.time())
            except ConnectionError:
                continue
            except Exception as e:  # tried again next step
                log.warning("%s: rings feed failed: %s", self.name, str(e) or type(e).__name__)

    async def power_loop(self):
        """Every SENSE_EVERY_S, the power lines. Unplugged: "ON BATTERY" on the clock and the laptop, kept (it stays
        until power is back or it's dismissed), since on battery the face goes dark after 10 minutes and a pulled plug
        would look like a dead clock. Power back: that item goes and a short note says so. A change counts once two
        reads in a row agree."""
        last, failed = None, False
        while True:
            await asyncio.sleep(SENSE_FAILED_S if failed else SENSE_EVERY_S)
            if not self.ready:  # not known while the link is down: /status and the shows shouldn't go by an old read
                last = self.power = None
                continue
            try:
                power = power_of(await self._read(SENSORS_CHR))
            except Exception as e:  # an older firmware has no sensors characteristic; or the link is going
                if not failed and self.connected:
                    log.warning("%s: power not read: %s", self.name, str(e) or type(e).__name__)
                failed, last = True, None
                continue
            failed = False
            if power == last and power != self.power:
                await self.power_changed(power)
            last = power

    async def power_changed(self, power):
        """The new state is kept once the "ON BATTERY" alert is out: if the link drops while it's written, the
        next read tries again."""
        was = self.power
        log.info("%s: power %s (was %s)", self.name, power, was or "unknown")
        kept = [i for i in self.unread.items if i.get("source") == POWER_SOURCE]
        if self.own_rings:  # 0.14 shows its own BATT label and amber ring: no alert of ours on the clock to double it
            self.power = power
            for item in kept:  # one kept from before the flash
                self.unread.clear(item["id"])
            if kept:
                self.wake()
            if power == "battery":
                desktop.note(f"{self.name.capitalize()} clock is on battery: plug it in.")
            elif was == "battery":
                desktop.note(f"{self.name.capitalize()} clock is on power again.")
            return
        if power == "battery":
            if not kept:  # one already kept (from before a link drop or a bridge restart) isn't counted up again
                await self.alert(POWER_SOURCE, keep=True, text=POWER_TEXT, color="Red", sound="Radar", priority="critical")
            desktop.show_kept(self, POWER_SOURCE, POWER_TEXT)
            self.power = power
            return
        self.power = power
        for item in kept:
            self.unread.clear(item["id"])
        if kept:
            self.wake()
        if was == "battery":
            desktop.note(f"{self.name.capitalize()} clock is on power again.")
            try:
                await self.alert(POWER_SOURCE, text="POWER BACK", color="Lime", sound="NoneSound", priority="critical")
            except Exception as e:  # only a note
                log.warning("%s: power back not shown: %s", self.name, str(e) or type(e).__name__)
