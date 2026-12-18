"""What glanced sends a clock on our firmware 0.14 or later, whose four rings each have a steady job (Greg,
2026-12-16, "Recommended set"; the firmware's side is firmware/zephyr/app/src/agenda.c, sessions.c, rings.c):
- outer ring, the next hour: the agenda. The shop calendar's events, pickups, drop-offs, hard stops, timers other
  than the one on the firmware's own countdown, and today's check-ins (meds), each in its kind's colour with a
  short label ("PICKUP", "MEDS", the event's first word). glanced's own alerts still bring the sounds and ring
  them, so the firmware's warning is silent (its label at 10 minutes, again every 3) and it never rings them.
- ring 1, how long: from the newest running started marker, else the shop app's clock-in.
- ring 2, the weather for the next 12 hours, painted here against the hour hand (4 LEDs an hour from LED
  4 x (hour % 12)): each hour by its temperature, blue cold through green and amber to red hot; a rain hour
  dotted (every other light off), since white-blue shows as plain blue on this clock's LEDs, the same as cold.
  A package coming today with a window (deliveries.py, UPS's emails) is on it too, its window as the entry's length.
- inner ring, who needs Greg: Claude's sessions as lights, by the keypad ring's rules (inkkeys sessionring.py):
  red a turn that died, orange waiting on him (dim once he's looked), blue working, green done.
A clock without 0.14's services (0.9.1) gets none of this: zclock looks for the rings service on every link, and
until then it keeps its 0.9.1 ways (Claude's name tags as messages, the host's ON BATTERY alert).
From firmware 0.18 (zclock reads the version on every link) an agenda entry's text starts with its kind's 8x8 icon
(a car on a pickup, a box on a drop-off, a calendar on an event, a pill on a check-in), which the matrix shows
before the "12M"; the ring labels leave it out.
"""
import asyncio
import contextlib
import datetime
import glob
import json
import logging
import os
import re
import struct
import time
import unicodedata
from pathlib import Path

import aiohttp

import claudeask
import deliveries
import forecast
import marker
import shopapp
import todo

UUID = "3c0a1f{:02x}-6d2e-4b8a-9c1d-5e7f8a9b0c1d"
AGENDA_CHR, SESSIONS_CHR, RINGS_CHR = UUID.format(0x71), UUID.format(0x81), UUID.format(0x91)

STEP_S = 5                 # how often the feeds are looked at
AHEAD_S = 12 * 3600        # agenda entries starting within this are sent
SHOWN_AFTER_S = 15 * 60    # a pickup or drop-off with no length stays this long past its time
MAX_ENTRIES = 16           # agenda.c keeps 16
LABEL_LEN = 6              # about 6 letters fit standing on the rings
NEVER, NO_SOUND = 0xFF, 0xFF
KINDS = {  # kind: (colour, label, minutes before its label shows: 0 none); the colours of the firmware's hand-over
    "pickup": ((184, 134, 11), "PICKUP", 10),    # gold
    "dropoff": ((124, 252, 0), "DROP", 10),      # green
    "stop": ((255, 0, 0), "STOP", 10),           # red: a hard stop
    "timer": ((64, 224, 208), "TIMER", 0),       # turquoise, as the firmware's own countdown end
    "calendar": ((0, 255, 255), None, 10),       # aqua; the label is the event's first word
    "checkin": ((135, 206, 235), None, 0),       # sky blue; the label is the check-in's name (MEDS)
    "delivery": ((255, 100, 0), "UPS", 0),       # amber-orange; a window, not an appointment: no warning
}
# Firmware 0.18's 8x8 matrix icons (icons.h): the byte, then a space, ahead of a message's or an agenda entry's words
CAR, PILL, ENVELOPE, SPARK, PLUG, BATTERY, BOX, CALENDAR = range(1, 9)
TRUCK = 9                  # 0.19's (10 is skipped: it ends a line)
ICONS_FROM = (0, 18, 0)
ICON_SINCE = {TRUCK: (0, 19, 0)}  # icons newer than 0.18's eight: the version that draws each
AGENDA_ICONS = {"pickup": CAR, "dropoff": BOX, "calendar": CALENDAR, "checkin": PILL, "delivery": TRUCK}

LIGHTS_RESEND_S = 5 * 60   # sessions.c puts the lights out 15 minutes after the last write
MAX_LIGHTS, NAME_LEN = 12, 8
RUNNING, WAITING, WAITING_SEEN, DONE, ERROR = 1, 2, 3, 4, 5
ORDER = {ERROR: 0, WAITING: 1, WAITING_SEEN: 2, RUNNING: 3, DONE: 4}

CLOCK_IN_EVERY_S = 120     # the shop app's clock-in is asked this often
PAINT_EVERY_S = 10 * 60    # rings.c gives a ring back 30 minutes after its last paint
TODO_FROM = (0, 20, 0)      # the firmware that paints a ring under its job (rings.c PAINT_UNDER)
UNKNOWN = "unknown"        # Feed.todo_painted on a new link: what the ring shows isn't known
PAINT_RETRY_S = 60         # a paint that failed is tried again after this
FORECAST_RETRY_S = 120     # a forecast fetch that failed is tried again after this
PAINT_MTU = 150            # a paint is 147 bytes and the firmware takes no long writes: it needs this ATT MTU
WEATHER_RING, STEADY = 2, 1
LEVEL = 1.0                # the weather's brightness, full (Greg, 2026-12-16: "make everything max brightness")
RAIN_PCT = 50
# On these LEDs yellow shows green and white shows blue (green strongest): warm stops at amber (255, 130, 0)
TEMPS = ((10, (0, 40, 255)), (40, (0, 200, 255)), (60, (0, 255, 60)), (75, (255, 130, 0)), (90, (255, 30, 0)))

APP_SESSIONS = str(Path.home() / ".config" / "Claude" / "claude-code-sessions" / "*" / "*" / "local_*.json")
HOOK_SESSIONS = Path.home() / ".cache" / "inkkeys" / "sessions"
QUIET_RUNNING = 600        # sessionring.py's: a "running" session whose transcript hasn't moved this long stopped
WOKEN = (20, 60)
DONE_FOR = 2 * 3600
PROMPT_FOR = 6 * 3600
ASKING_FOR = 10
FRESH_FOR = 12 * 3600
WAITING_FOR = 3 * 24 * 3600

log = logging.getLogger("glanced.zrings")


def has_rings(client):
    """Whether the linked clock runs 0.14 or later: its rings service is there."""
    try:
        return client.services.get_characteristic(RINGS_CHR) is not None
    except Exception:
        return False


def label(text):
    """The label's top line: plain capitals and digits, LABEL_LEN at most."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", text)[:LABEL_LEN]


def first_word(title):
    return next((w for w in (label(w) for w in str(title or "").split()) if w), "")


def drawn(clock, icon):
    """The icon if the linked clock's firmware draws it (clock.version, read on every link), else None."""
    if not icon or not getattr(clock, "icons", False):  # icons: 0.18's eight
        return None
    return icon if icon not in ICON_SINCE or tuple(getattr(clock, "version", ())) >= ICON_SINCE[icon] else None


def with_icon(icon, text):
    """The words with a 0.18 icon ahead of them: its byte and a space; with none, the words alone."""
    return f"{chr(icon)} {text}" if icon else text


# --- the agenda (outer ring) --------------------------------------------------------------------------------------
def agenda_entries(clock, now):
    """[(key, start, minutes, kind, text)], soonest first, at most MAX_ENTRIES: what the next AHEAD_S holds."""
    out = []
    ring_owner = clock.ring[1] if clock.ring else None
    for item in clock.unread.items:
        kind, due = item.get("kind"), item.get("due")
        if kind not in ("pickup", "dropoff", "stop", "timer") or not isinstance(due, (int, float)) or item.get("done"):
            continue
        if kind == "timer" and item["id"] == ring_owner:
            continue  # on the firmware's own countdown already
        if now - SHOWN_AFTER_S <= due <= now + AHEAD_S:
            out.append((f"item:{item['id']}", due, 0, kind, KINDS[kind][1]))
    for item in clock.unread.items:
        window = deliveries.agenda_window(item, now)
        if window and window[1] > now and window[0] <= now + AHEAD_S:
            out.append((f"delivery:{item.get('tracking')}", window[0], round((window[1] - window[0]) / 60), "delivery",
                        KINDS["delivery"][1]))
    for uid, start, title, end in getattr(clock, "events", []) or []:
        if end > now and start <= now + AHEAD_S:
            out.append((f"cal:{uid}|{int(start)}", start, max(0, round((end - start) / 60)), "calendar",
                        first_word(title) or "EVENT"))
    checks = getattr(clock, "checkins", None)
    if checks is not None:
        names = {clock.name, *([clock.owner.name] if getattr(clock, "owner", None) else [])}
        today = datetime.datetime.fromtimestamp(now).replace(second=0, microsecond=0)
        for entry in checks.entries:
            if not names & set(entry.get("clocks", [])):
                continue
            for day in (0, 1):
                for h, m in entry["times"]:
                    at = (today + datetime.timedelta(days=day)).replace(hour=h, minute=m)
                    key = f"{at:%Y-%m-%d %H:%M} {entry['name']}"  # checkins.slot_key
                    if now < at.timestamp() <= now + AHEAD_S and key not in checks.asked:
                        out.append((f"checkin:{key}", at.timestamp(), 0, "checkin", label(entry["name"]) or "MEDS"))
    coming = sorted((e for e in out if e[1] >= now), key=lambda e: (e[1], e[0]))[:MAX_ENTRIES]
    on_now = sorted((e for e in out if e[1] < now), key=lambda e: (-e[1], e[0]))  # the latest begun first
    out = sorted(coming + on_now[:MAX_ENTRIES - len(coming)], key=lambda e: (e[1], e[0]))  # what's on now takes
    # only the room left, so it never pushes out what's coming
    if getattr(clock, "icons", False):
        out = [(key, start, minutes, kind, with_icon(drawn(clock, AGENDA_ICONS.get(kind)), text))
               for key, start, minutes, kind, text in out]
    return out


def agenda_bytes(aid, start, minutes, kind, text):
    return (struct.pack("<BBIH", 1, aid, int(start), min(minutes, 0xFFFF)) + bytes(KINDS[kind][0])
            + bytes([NO_SOUND, KINDS[kind][2], NEVER]) + text.encode("ascii", "ignore")[:24])


class Agenda:
    """The agenda on the clock kept in step with agenda_entries: changes only, by stable ids 1..255."""

    def __init__(self):
        self.ids = {}   # key -> agenda id
        self.sent = {}  # agenda id -> bytes on the clock

    def reset(self):
        self.sent.clear()

    def wanted(self, entries):
        keys = {e[0] for e in entries}
        for key in [k for k in self.ids if k not in keys]:
            del self.ids[key]
        out = {}
        for key, start, minutes, kind, text in entries:
            if key not in self.ids:
                used = set(self.ids.values()) | set(self.sent)
                free = next((i for i in range(1, 256) if i not in used), None)
                if free is None:
                    continue
                self.ids[key] = free
            out[self.ids[key]] = agenda_bytes(self.ids[key], start, minutes, kind, text)
        return out

    async def sync(self, write, wanted):
        """Removals first, then what's new or changed. An entry the clock refuses doesn't hold up the rest: the
        first such error is raised at the end (the link going is raised at once)."""
        refused = None
        for aid in [a for a in self.sent if a not in wanted]:
            await write(AGENDA_CHR, bytes([2, aid]))
            del self.sent[aid]
        for aid, data in wanted.items():
            if self.sent.get(aid) != data:
                try:
                    await write(AGENDA_CHR, data)
                except ConnectionError:
                    raise
                except Exception as e:
                    refused = refused or e
                    continue
                self.sent[aid] = data
        if refused:
            raise refused


# --- Claude's sessions (inner ring) -------------------------------------------------------------------------------
def _ms(value):
    try:
        return int(value or 0) / 1000
    except (TypeError, ValueError, OverflowError):
        return 0


def name_of(title, cwd=""):
    """ERNIE for "Ernie: Glance SWD probe", as claudeask's name tags, cut to the light's NAME_LEN."""
    return claudeask.name_of({"title": title, "cwd": cwd})[:NAME_LEN].strip() or "CLAUDE"


def hook_state(path, now):
    """sessionring.py's _hookState: (state, since, transcript last written)."""
    lines = Path(path).read_text().split("\n")
    stamp, state = lines[0].split()[:2]
    since = float(stamp)
    changed = os.path.getmtime(lines[2]) if len(lines) > 2 and lines[2] else since
    if state == "asking":
        state = "waiting" if now - since < ASKING_FOR else "running"
    if state == "waiting" and changed > since + 2:
        state = "running"
    if state == "error" and changed > since + WOKEN[0]:
        state = "running"
    return state, since, changed, (lines[1] if len(lines) > 1 else "")


class Sessions:
    """Claude's sessions as the clock's lights [(mode, name)], by the keypad ring's rules, one light each."""

    def __init__(self, app_sessions=APP_SESSIONS, hooks=HOOK_SESSIONS):
        self.app_sessions, self.hooks = app_sessions, Path(hooks)
        self.files = {}  # path -> (mtime, app session info or None)

    def _app(self):
        seen = set()
        for path in glob.glob(self.app_sessions):
            seen.add(path)
            try:
                mtime = os.path.getmtime(path)
                if path not in self.files or self.files[path][0] != mtime:
                    d = json.loads(Path(path).read_text())
                    summary = d.get("postTurnSummary") or {}
                    current = d.get("postTurnSummaryFor") == d.get("lastAssistantUuid") and \
                        _ms(d.get("latestUserFrameAt")) <= _ms(d.get("lastTurnEdgeAt"))
                    self.files[path] = (mtime, {
                        "id": d.get("sessionId"), "cli": d.get("cliSessionId"), "archived": bool(d.get("isArchived")),
                        "status": summary.get("status_category") if current else None,
                        "stopped": _ms(d.get("lastTurnEdgeAt")), "focused": _ms(d.get("lastFocusedAt")),
                        "spawned": bool((d.get("spawnedFrom") or {}).get("sessionId")),
                        "name": name_of(d.get("title"), d.get("cwd"))})
            except (OSError, ValueError, AttributeError):
                self.files[path] = (None, None)  # half written: read again next time
        for path in set(self.files) - seen:
            del self.files[path]
        return [info for _m, info in self.files.values() if info]

    def lights(self, now=None):
        now = time.time() if now is None else now
        app = self._app()
        by_cli = {i["cli"]: i for i in app if i["cli"]}
        archived = {i["cli"] for i in app if i["archived"] and i["cli"]}
        modes = {}  # session key -> (mode, name)
        prompts = set()
        hook_files = []  # a hook file is written at each prompt and turn's end: one not touched in days is old
        with contextlib.suppress(OSError):
            for path in self.hooks.iterdir():
                with contextlib.suppress(OSError):
                    if path.stat().st_mtime > now - WAITING_FOR:
                        hook_files.append(path)
        for path in hook_files:
            cli = path.name
            if cli in archived:
                continue
            try:
                state, since, changed, cwd = hook_state(path, now)
            except (OSError, ValueError, IndexError):
                continue
            info = by_cli.get(cli)
            name = info["name"] if info else name_of("", cwd)
            if state in ("waiting", "error") and now - since < PROMPT_FOR:
                modes[cli] = (WAITING if state == "waiting" else ERROR, name)
                if info:
                    prompts.add(info["id"])
            elif state == "running" and now - changed < QUIET_RUNNING:
                modes[cli] = (RUNNING, name)
            elif state == "done" and changed > since + WOKEN[0] and now - changed < WOKEN[1]:
                modes[cli] = (RUNNING, name)
        for info in app:
            if info["archived"] or info["id"] in prompts or not info["status"] or info["cli"] in modes:
                continue
            unseen = info["focused"] < info["stopped"]
            if info["status"] == "blocked":
                if now - info["stopped"] < WAITING_FOR:
                    mode = WAITING if unseen and now - info["stopped"] < FRESH_FOR else WAITING_SEEN
                    modes[info["cli"] or info["id"]] = (mode, info["name"])
            elif unseen and not info["spawned"] and now - info["stopped"] < DONE_FOR:
                modes[info["cli"] or info["id"]] = (DONE, info["name"])
        return sorted(modes.values(), key=lambda mn: (ORDER[mn[0]], mn[1]))[:MAX_LIGHTS]


def lights_bytes(lights):
    out = bytearray([1, len(lights)])
    for mode, name in lights:
        n = name.encode("ascii", "ignore")[:NAME_LEN]
        out += bytes([mode, len(n)]) + n
    return bytes(out)


# --- how long (ring 1) and the weather (ring 2) -------------------------------------------------------------------
def how_long_start(clock, clocked_in):
    """When he started: the newest running started marker, else the shop app's clock-in (epoch), else 0."""
    newest = marker.newest(clock.unread.items)
    if newest:
        return int(newest["start"])
    return int(clocked_in or 0)


def clock_in_start(data, now):
    """The shop app's /api/clock as the epoch he clocked in, or 0: its "since" ("9:12 am", the shop's wall clock)
    on the day its "minutes" point to; the minutes alone (rounded, so off by up to a minute) if "since" is odd."""
    minutes = data.get("minutes")
    if not data.get("clocked_in") or not isinstance(minutes, int):
        return 0
    rough = now - minutes * 60
    m = re.fullmatch(r"(\d{1,2}):(\d{2}) ([ap]m)", str(data.get("since") or "").strip())
    if not m or not 1 <= int(m[1]) <= 12 or int(m[2]) > 59:
        return int(rough // 60 * 60)
    day = datetime.datetime.fromtimestamp(rough).replace(hour=int(m[1]) % 12 + (12 if m[3] == "pm" else 0),
                                                         minute=int(m[2]), second=0, microsecond=0)
    near = min((day + datetime.timedelta(days=d) for d in (-1, 0, 1)), key=lambda t: abs(t.timestamp() - rough))
    if abs(near.timestamp() - rough) > 180:  # "since" in another time zone than this laptop's: the minutes win
        return int(rough // 60 * 60)
    return int(near.timestamp())


def temp_color(f):
    if f <= TEMPS[0][0]:
        return TEMPS[0][1]
    for (t0, c0), (t1, c1) in zip(TEMPS, TEMPS[1:]):
        if f <= t1:
            k = (f - t0) / (t1 - t0)
            return tuple(round(a + (b - a) * k) for a, b in zip(c0, c1))
    return TEMPS[-1][1]


def weather_ring(hours, now):
    """48 colours for ring 2 from [(hour start epoch, temperature F, rain %)]: the next 12 hours from the current
    one, each on its 4 LEDs under where the hour hand will be. An hour with no forecast stays dark."""
    leds = [(0, 0, 0)] * 48
    first = datetime.datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0).timestamp()
    for start, temp, rain in hours:
        if not first <= start < first + 12 * 3600 or temp is None:
            continue
        color = tuple(round(c * LEVEL) for c in temp_color(temp))
        rainy = isinstance(rain, (int, float)) and rain >= RAIN_PCT
        led = 4 * (datetime.datetime.fromtimestamp(start).hour % 12)
        for i in range(4):
            leds[led + i] = (0, 0, 0) if rainy and i % 2 else color
    return leds


def link_mtu(client):
    """The link's ATT MTU, as BlueZ (5.62+) gives it on each characteristic; 23, the least, if unknown."""
    try:
        return client.services.get_characteristic(RINGS_CHR).max_write_without_response_size + 3
    except Exception:
        return 23


def paint_bytes(ring, leds, mode=STEADY):
    return bytes([1, ring, mode]) + b"".join(bytes(c) for c in leds)


async def fetch_hours(http, cfg):
    """[(hour start epoch, temperature F, rain %)] for the next 24 hours, from cfg's source."""
    if cfg.get("source", "nws") == "open-meteo":
        temps = await forecast.open_meteo_hours(http, cfg, "temperature_2m")
        rains = await forecast.open_meteo_hours(http, cfg, "precipitation_probability")
        first = forecast.hour_start(time.time())
        return [(first + 3600 * i, t, r) for i, (t, r) in enumerate(zip(temps, rains))]
    out = []
    for p in await forecast.nws_periods(http, cfg):
        try:
            start = datetime.datetime.fromisoformat(p["startTime"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        temp = p.get("temperature")
        if p.get("temperatureUnit") == "C" and isinstance(temp, (int, float)):
            temp = temp * 9 / 5 + 32
        rain = p.get("probabilityOfPrecipitation")
        out.append((start, temp, rain.get("value") if isinstance(rain, dict) else rain))
    return out


# --- the feed ----------------------------------------------------------------------------------------------------
class Feed:
    """One clock's feeds, looked at every STEP_S by zclock.ZClock.rings_loop while a 0.14 clock is linked."""

    def __init__(self, clock, sessions=None):
        self.clock = clock
        self.agenda = Agenda()
        self.sessions = sessions or Sessions()
        self.lights_sent, self.lights_at = None, 0.0
        self.start_sent = None
        self.clocked_in, self.clock_in_at = 0, 0.0
        self.hours, self.hours_at = [], 0.0
        self.painted, self.painted_at = None, 0.0
        self.todo_retry_at = 0.0
        self.todo_painted, self.todo_at = None, 0.0  # the to-do ring: (mode, colours) last painted, and when
        self.paint_retry_at = 0.0
        self.failed = {}  # what -> the last reason logged, so a lasting fault is logged once

    def reset(self):
        """A new link: the clock kept none of it (agenda.c), or it's stale: everything is sent again."""
        self.agenda.reset()
        self.lights_sent = self.start_sent = self.painted = None
        # a ring painted before the link dropped is still painted (rings.c keeps it 30 minutes): unknown until looked at
        self.todo_painted = UNKNOWN if getattr(self.clock, "version", ()) >= TODO_FROM else None
        self.paint_retry_at = self.todo_retry_at = 0.0

    def json(self):
        """For the panel's /status: what the feeds last sent."""
        return {"agenda": len(self.agenda.sent), "lights": [[m, n] for m, n in self.lights_sent or []],
                "how_long": self.start_sent, "weather": self.painted is not None,
                "todo": isinstance(self.todo_painted, tuple), "failing": sorted(self.failed)}

    def problem(self, what, e):
        why = str(e) or type(e).__name__
        if self.failed.get(what) != why:
            log.warning("%s: %s not sent: %s", self.clock.name, what, why)
        self.failed[what] = why

    def ok(self, what):
        self.failed.pop(what, None)

    async def on_link(self):
        self.reset()
        await self.clock._write(AGENDA_CHR, bytes([2, 0]))  # a bridge restart may have left old entries
        await self.step(time.time())

    async def step(self, now, http=None):
        write = self.clock._write
        try:
            await self.agenda.sync(write, self.agenda.wanted(agenda_entries(self.clock, now)))
            self.ok("agenda")
        except Exception as e:
            self.problem("agenda", e)
        try:
            lights = await asyncio.to_thread(self.sessions.lights, now)
            if lights != self.lights_sent or now - self.lights_at >= LIGHTS_RESEND_S:
                await write(SESSIONS_CHR, lights_bytes(lights))
                self.lights_sent, self.lights_at = lights, now
            self.ok("session lights")
        except Exception as e:
            self.problem("session lights", e)
        for what, part in (("how long", self.how_long), ("weather ring", self.weather), ("to-do ring", self.todo_ring)):
            try:
                await part(now, http)
            except ConnectionError:
                raise
            except Exception as e:  # something odd in the data: the other parts go on
                self.problem(what, e)

    async def how_long(self, now, http=None):
        url = getattr(self.clock, "shop_url", None)
        if url and now - self.clock_in_at >= CLOCK_IN_EVERY_S:
            self.clock_in_at = now
            try:
                status, data = await shopapp.call(url, "GET", "/api/clock")
                if status == 200:  # anything else: kept as it was, the shop app may be restarting
                    self.clocked_in = clock_in_start(data, now)
            except shopapp.ERRORS:
                pass
        start = how_long_start(self.clock, self.clocked_in)
        if start != self.start_sent:
            try:
                await self.clock._write(RINGS_CHR, struct.pack("<BI", 2, start))
                self.start_sent = start
                self.ok("how long")
            except Exception as e:
                self.problem("how long", e)

    async def weather(self, now, http=None):
        cfg = getattr(self.clock, "forecast_cfg", None)
        if not cfg:
            return
        if now - self.hours_at >= forecast.REFRESH_S:
            self.hours_at = now
            try:
                if http is None:
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                        self.hours = await fetch_hours(session, cfg)
                else:
                    self.hours = await fetch_hours(http, cfg)
                self.ok("weather forecast")
            except Exception as e:  # kept from the last fetch; the ring goes back to dark once it's stale
                self.hours_at = now - forecast.REFRESH_S + FORECAST_RETRY_S
                self.problem("weather forecast", e)
        if not self.hours or now < self.paint_retry_at:
            return
        leds = weather_ring(self.hours, now)
        if leds != self.painted or now - self.painted_at >= PAINT_EVERY_S:
            mtu = link_mtu(self.clock.client)
            if mtu < PAINT_MTU:  # looked at again each time: BlueZ may give the exchanged MTU late
                self.problem("weather ring", f"the link's MTU is {mtu}; a paint needs {PAINT_MTU}")
                return
            try:
                await self.clock._write(RINGS_CHR, paint_bytes(WEATHER_RING, leds))
                self.painted, self.painted_at = leds, now
                self.ok("weather ring")
            except ConnectionError:
                raise
            except Exception as e:
                self.paint_retry_at = now + PAINT_RETRY_S
                self.problem("weather ring", e)

    def todo_wanted(self, now):
        """(mode, 48 colours) for the to-do ring now, or None when it should be dark: before 0.20 (it can't paint under
        a ring's job), in quiet hours, on battery, or with no to-do on the matrix."""
        clock = self.clock
        if getattr(clock, "version", ()) < TODO_FROM or not getattr(clock, "gtd", False):
            return None
        if clock.in_quiet_hours(now) or getattr(clock, "power", None) == "battery":
            return None
        item = clock.gtd_current(now)
        if item is None or clock.is_hidden(clock.gtd_item(now)):  # a pressed item is off the matrix: off the ring too
            return None
        return todo.ring_paint(item, todo.today_of(now), getattr(clock, "todo_cfg", None))

    async def todo_ring(self, now, http=None):
        """The to-do ring: the outer ring painted under the agenda and the seconds dot (PAINT_UNDER), in the colour of
        the GTD item on the matrix and a mode for its urgency (todo.py). Painted again when the item changes and
        before the firmware gives the ring back; given back (mode 0) once nothing is wanted. On a firmware before
        0.20 nothing is sent at all."""
        want = self.todo_wanted(now)
        if want is None and self.todo_painted is None:
            return
        if now < self.todo_retry_at:
            return
        if want == self.todo_painted and now - self.todo_at < PAINT_EVERY_S:
            return
        if want is not None:  # giving the ring back is 3 bytes: no long write
            mtu = link_mtu(self.clock.client)
            if mtu < PAINT_MTU:
                self.problem("to-do ring", f"the link's MTU is {mtu}; a paint needs {PAINT_MTU}")
                return
        try:
            if want is None:
                await self.clock._write(RINGS_CHR, bytes([1, todo.TODO_RING, 0]))
            else:
                await self.clock._write(RINGS_CHR, paint_bytes(todo.TODO_RING, want[1], want[0] | todo.UNDER))
            self.todo_painted, self.todo_at = want, now
            self.ok("to-do ring")
        except ConnectionError:
            raise
        except Exception as e:
            self.todo_retry_at = now + PAINT_RETRY_S
            self.problem("to-do ring", e)
