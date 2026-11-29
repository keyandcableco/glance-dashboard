"""Started markers and the time log (Greg, 2026-11-29: "I just want to be able to put a marker on the clock for
something that has started, because that's mostly what I do with you anyway. I'll come back to you and report
that I've started a given test so that there's a log."). They replace the stopwatch: the clock can't count up by
itself, and a text screen rewritten every second doesn't show, so the clock's own minute hand does the counting.

    hey glance, started the burn-in on the Juno     (or "... ten minutes ago", "... at 9:15")
    hey glance, how long since I started the Juno burn-in?
    hey glance, the Juno burn-in is done            (or "... finished ten minutes ago")
    hey glance, cancel the burn-in                  (started by mistake: off the log too)
    hey glance, what did I start today?
    hey glance, start a stopwatch / stop the stopwatch   (the stopwatch's words: a marker named STOPWATCH)

or the panel's Started box (POST /marker, GET /timelog), or a pop-up's Done on the laptop (desktop.py).

On the clock a start plays START_SOUND and shows "JUNO BURN-IN STARTED" once; done shows "JUNO BURN-IN DONE
2:25:13" once, silently. While it runs a marker is an unread item (kind "marker"): it has its segment on the
status ring's outer ring and its words in the five-minute replay ("JUNO BURN-IN 23 MIN"), and a clear-all leaves
it alone. The first two running on a clock (lanes 0 and 1) are drawn on the status ring, each on its own ring in
its own colour (LANES): lights from where the minute hand stood at the start up to just behind it, one every
LED_S and at least one, so the mark shows at once; past an hour they start again from the mark, and each whole
hour is a pip on the other lane's ring in this one's colour (drawing). A marker keeps its lane while it runs; one
started while both are taken is on the list and in the replay only. A text screen gives the newest one's minutes
("23 MIN", "1H 05M": screen). It shares the clock: the other screens and alerts go on as before (Greg's pick,
2026-11-29; the stopwatch took the clock over).

Done, a marker leaves the clock at once and stays in the log with how long it ran. One left running MAX_HOURS
ends itself, logged as not marked done. The log (TimeLog, timelog.json) holds every marker across the clocks:
what, which clock, when it started and when it was done.
"""
import asyncio
import calendar
import datetime
import json
import logging
import re
import struct
import time
from pathlib import Path

import desktop
import pickups
from glance import clock_text, pb

HERE = Path(__file__).parent
KIND = SOURCE = "marker"
LABEL = "MARKER"  # one started with no name
STOPWATCH = "STOPWATCH"  # one started with the stopwatch's words and no name
ANIM = "Wheel"
LANES = (("Google26", 1), ("Google5", 2))  # the two drawn, (colour, ring): pale gold, then plum (colours.md)
MORE_COLORS = ("Google9", "Google27")  # past them, on the outer ring and the lists only: sage, pale pink
SHOWN = {"sound": "NoneSound", "priority": "critical"}  # like the other spoken confirmations
START_SOUND = "Rise"  # but the start sounds: Rise is short, and a timer plays it when it's set
SWITCH_S = 12  # the screens' wait after a notice of up to 14 characters, then 0.6 s more a character (quiet_for)
MAX_HOURS = 72  # one left running ends itself
MAX_AGO_H = 24  # how long ago a start or a finish can be said to be
CHECK_S = 20
LEDS = 48
LED_S = 3600 // LEDS  # 75 s a light: a full ring an hour
HOUR_PX, HOUR_GAP, MAX_HOUR_PIPS = 2, 2, 12
NAME_CHARS = 24
FILLER = {"the", "a", "an", "my", "our", "this", "that", "for", "on", "of", "in", "one", "is", "it"}  # name no marker
SCREEN_SLOT = 9  # the minutes' text screen while one runs; bench scripts mustn't use it
FORECAST, TEXT_ONLY = 7, 16  # a ForecastScene drawn as text only: "OPEN" showed so over the status ring (2026-11-05)
SCREEN_PRIORITY = 16  # as the other screens (statusring.PRIORITY): it waits for its turn
SCREEN_RGB = 0xEFD29B  # pale gold; a ForecastScene's colours are RGB, for a graph text only lacks
LOG_PATH = HERE / "timelog.json"
MAX_LOG = 2000  # entries kept, the oldest dropped first

log = logging.getLogger("glanced.marker")
book = None  # the TimeLog, made on first use (logbook); tests set their own


def running(item):
    """A marker on the clock, kept through a clear-all. One without a start time (a damaged file) isn't."""
    return item.get("kind") == KIND and isinstance(item.get("start"), (int, float))


def markers(clock):
    return [i for i in clock.unread.items if running(i)]


def newest(items):
    """The newest running marker, the one the text screen gives; None when none runs."""
    return max((i for i in items if running(i)), key=lambda i: i["start"], default=None)


def elapsed(item, now):
    return max(0.0, now - item["start"])


def label(item):
    return item.get("name") or LABEL


def color_of(lane):
    return LANES[lane][0] if lane < len(LANES) else MORE_COLORS[(lane - len(LANES)) % len(MORE_COLORS)]


def free_lane(clock):
    """The lowest lane no running marker on this clock has: 0 and 1 are drawn."""
    taken = {i.get("lane") for i in markers(clock)}
    return next(n for n in range(len(taken) + 1) if n not in taken)


def minutes(seconds):
    """'JUST STARTED', '23 MIN', '1 HR', '1 HR 5 MIN': the list's and the replay's words, in whole minutes."""
    m = int(seconds // 60)
    if m < 1:
        return "JUST STARTED"
    if m < 60:
        return f"{m} MIN"
    h, m = divmod(m, 60)
    return f"{h} HR {m} MIN" if m else f"{h} HR"


def readout(seconds):
    """'0:00', '23:41', '1:05:12': the time to the second, for a check's and a finish's notice."""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def spoken(seconds):
    """'45 seconds', '23 minutes 41 seconds', '1 hour 5 minutes' (no seconds past an hour), for the reply."""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)

    def n(value, unit):
        return f"{value} {unit}{'' if value == 1 else 's'}"
    if h:
        return " ".join([n(h, "hour")] + ([n(m, "minute")] if m else []))
    if m:
        return " ".join([n(m, "minute")] + ([n(s, "second")] if s else []))
    return n(s, "second")


def text_of(item, now):
    """The list's words: what it is and how long it has gone, in minutes."""
    return f"{label(item)} {minutes(elapsed(item, now))}"


def called(item):
    """'the juno burn-in' or 'the marker', for replies; item: a marker or a log entry."""
    name = item.get("name") or ""
    return f"the {name.lower()}" if name and name != LABEL else "the marker"


def hhmm(epoch):
    return pickups.clock_time(epoch)


def clean_name(name):
    """What it is, as the clock shows it: capitals the clock can draw, without the words STOPWATCH or MARKER or a
    leading THE, A or MY. The stopwatch's words alone ("the stopwatch") name it STOPWATCH."""
    upper = clock_text(str(name or "")).upper()
    stopwatch = re.search(r"\bSTOP\s*-?\s*WATCH", upper)
    name = re.sub(r"\bSTOP\s*-?\s*WATCH(?:ES)?\b|\bMARKERS?\b", " ", upper)
    name = re.sub(r"^\s*(?:(?:THE|AN|A|MY)\b\s*)+", "", name)
    name = " ".join(name.split())[:NAME_CHARS].strip(" -")
    return name or (STOPWATCH if stopwatch else "")


def tokens(name):
    return re.findall(r"[a-z0-9]+", str(name).lower().replace("'", ""))


def words_of(name):
    """The words that name a marker: 'the burn-in on the Juno' -> ['burn', 'juno']."""
    return [w for w in tokens(name) if w not in FILLER]


def has_words(name_on_it, name):
    """Whether a marker's name has every word of name: one of its words, two or three of them run together
    (dictation's 'burnin' for BURN-IN), or, 3 letters or more, the start of one ('cap' for CAPACITOR). Never a
    piece from inside a word ('heat' isn't PREHEAT), so a loose word doesn't finish the wrong marker."""
    have = tokens(name_on_it)
    runs = {"".join(have[i:j]) for i in range(len(have)) for j in range(i + 1, min(len(have), i + 3) + 1)}
    return all(w in runs or (len(w) >= 3 and any(r.startswith(w) for r in runs)) for w in words_of(name))


def find(clocks, name="", item_id=""):
    """[(clock, item)] for the running markers meant, newest first: by its unread id; with no name, all of them;
    else those whose name has all its words. Never a guess past the name: "stop the stopwatch" said twice mustn't
    finish another marker (the voice hands one that names none to Haiku: meant)."""
    every = sorted(((c, i) for c in clocks for i in markers(c)), key=lambda ci: ci[1]["start"], reverse=True)
    if item_id:
        return [ci for ci in every if ci[1]["id"] == item_id]
    if not words_of(name):
        return every
    return [ci for ci in every if has_words(label(ci[1]), name)]


def meant(clocks, args):
    """Whether words the voice patterns took for a marker command are about one: a start or the list always; a
    check, done or cancel only when there's a marker by that name (a check: one in the log will do). Else they go
    to Haiku, so "the dishes are done" isn't taken for one."""
    if args.get("action") in ("start", "list"):
        return True
    name = clean_name(args.get("name", ""))
    if find(clocks, name):
        return True
    return args.get("action") == "check" and bool(words_of(name)) and logbook().last(name) is not None


def minutes_ago(ago=0, at="", now=None):
    """How long ago a start (or a finish) was said to be, in minutes: ago as given, or from a clock time at
    ('9:15', '9:15pm', '21:15', '9'): the latest such time not ahead of now. ValueError past MAX_AGO_H, or for a
    time it can't read."""
    now = time.time() if now is None else now
    if at:
        m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(?:([ap])\.?\s*m\.?)?", str(at).strip().lower())
        if not m or int(m[1]) > 23 or int(m[2] or 0) > 59 or (m[3] and not 1 <= int(m[1]) <= 12):
            raise ValueError(f"I didn't catch the time {at}")
        hour, minute = int(m[1]), int(m[2] or 0)
        if m[3]:
            hours = [hour % 12 + (12 if m[3] == "p" else 0)]
        elif hour == 0 or hour > 12:
            hours = [hour]
        else:  # 9:15: this morning's or this evening's; 12:30: half past noon or half past midnight
            hours = [hour % 12, hour % 12 + 12]
        base = datetime.datetime.fromtimestamp(now)
        times = [(base - datetime.timedelta(days=d)).replace(hour=h, minute=minute, second=0, microsecond=0).timestamp()
                 for d in (0, 1) for h in hours]
        ago = max(0.0, (now - max(t for t in times if t <= now + 60)) / 60)
    try:
        ago = float(ago or 0)
    except (TypeError, ValueError):
        raise ValueError(f"I didn't catch how long ago: {ago!r}") from None
    if not 0 <= ago <= MAX_AGO_H * 60:
        raise ValueError(f"that can be at most {MAX_AGO_H} hours ago")
    return ago


class TimeLog:
    """Every marker's start and finish, across the clocks, in timelog.json: {"entries": [{id, name, clock, start,
    done, end}]}, oldest first; id is its unread item's. end: "done" (said done, or Done or Clear on the panel or a
    pop-up), "limit" (it ended itself after MAX_HOURS), "gone" (it left the clock some other way), or None while it
    runs; done is when it was done, for "done" only."""

    def __init__(self, path=LOG_PATH):
        self.path = Path(path)
        try:
            entries = json.loads(self.path.read_text()).get("entries", [])
            self.entries = [e for e in entries if isinstance(e, dict) and isinstance(e.get("start"), (int, float))]
        except (OSError, ValueError, AttributeError, TypeError):
            self.entries = []

    def save(self):
        """Best effort: a log that can't be saved mustn't stop the marker on the clock."""
        del self.entries[:-MAX_LOG]
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"entries": self.entries}, indent=1))
            tmp.replace(self.path)
        except OSError as e:
            log.warning("couldn't save the time log: %s", e)

    def entry(self, item_id):
        return next((e for e in self.entries if e.get("id") == item_id), None)

    def started(self, item, clock_name):
        """A marker started (or its start moved to the sound): its entry, open."""
        entry = self.entry(item["id"])
        if entry is None:
            entry = {"id": item["id"]}
            self.entries.append(entry)
        entry.update(name=label(item), clock=clock_name, start=item["start"], done=None, end=None)
        self.save()

    def ended(self, item, clock_name, when, end="done"):
        entry = self.entry(item["id"])
        if entry is None:  # a log lost or cut short: what the marker says
            entry = {"id": item["id"], "name": label(item), "clock": clock_name}
            self.entries.append(entry)
        entry.update(start=item["start"], done=when if end == "done" else None, end=end)
        self.save()

    def drop(self, item_id):
        self.entries = [e for e in self.entries if e.get("id") != item_id]
        self.save()

    def last(self, name):
        """The newest finished entry whose name has every word of name, or None."""
        if not words_of(name):
            return None
        return next((e for e in reversed(self.entries) if e.get("end") and has_words(e.get("name", ""), name)), None)

    def close_lost(self, clock_name, on_clock):
        """Close the entries still open for this clock whose marker isn't on it (on_clock: the ids that are): ended
        as "gone". Returns them."""
        lost = [e for e in self.entries if e.get("clock") == clock_name and not e.get("end") and e.get("id") not in on_clock]
        for e in lost:
            e.update(end="gone", done=None)
        if lost:
            self.save()
        return lost


def logbook():
    global book
    if book is None:
        book = TimeLog()
    return book


def quiet_for(text):
    """How long the screens wait after a notice with this text (Clock.notify): about as long as the clock shows
    it, as the text scrolls, with a margin. "TEST 0:00" showed 6 s and "STOPWATCH 5:44" 8.7 s (2026-11-27)."""
    return SWITCH_S + 0.6 * max(0, len(text) - 14)


async def tell(clock, text, item, sound=SHOWN["sound"]):
    """text on the clock once, in the marker's colour, silent unless given a sound. Best effort: the reply says
    it anyway. True if the clock took it."""
    text = text[:120]
    try:
        await clock.notify(text=text, color=item.get("color") or LANES[0][0], anim=ANIM, sound=sound,
                           priority=SHOWN["priority"], quiet=quiet_for(text))
    except Exception as e:
        log.warning("marker notice failed: %s", e)
        return False
    return True


async def start(clock, name="", now=None, ago=0.0):
    """A new marker on this clock, logged, and shown with START_SOUND. Said now, it starts when the clock took
    that notice, so the sound marks it (the write can wait for the link and take a second); said to be ago
    minutes back, or given a now (tests), it starts then. With the clock out of reach, when it was asked."""
    fixed = now is not None or bool(ago)
    now = time.time() if now is None else now
    lane = free_lane(clock)
    item = clock.unread.add({"text": "", "color": color_of(lane), "anim": ANIM}, SOURCE)
    item.update(kind=KIND, name=name, start=now - ago * 60, lane=lane)
    item["text"] = text_of(item, now)
    clock.unread._save()
    logbook().started(item, clock.name)
    log.info("started: %s", label(item))
    shown = await tell(clock, f"{label(item)} STARTED", item, START_SOUND)
    if not any(i is item for i in clock.unread.items):  # done or cancelled while the notice went: left as it is
        return item
    if shown and not fixed:
        item["start"] = time.time()
        clock.unread._save()
        logbook().started(item, clock.name)
    desktop.show(clock, item)  # its Done button on the laptop
    return item


async def finish(clock, item, when=None, quiet=False):
    """Done: off the clock, its time kept in the log, and shown once. quiet: no notice (the list's Clear on the
    panel), so the screens look again at once. when: when it was done, if earlier than now."""
    when = time.time() if when is None else when
    clock.unread.clear(item["id"])
    logbook().ended(item, clock.name, when)
    log.info("done: %s after %s", label(item), readout(elapsed(item, when)))
    if quiet or not await tell(clock, f"{label(item)} DONE {readout(elapsed(item, when))}", item):
        clock.wake()
    return item


def cancel(clock, item):
    """Started by mistake: off the clock and out of the log."""
    clock.unread.clear(item["id"])
    logbook().drop(item["id"])
    clock.wake()  # no notice to wait out
    log.info("cancelled: %s", label(item))


def since(item, now):
    return f"started at {hhmm(item['start'])}, {spoken(elapsed(item, now))} ago"


def what_of(name):
    return name.lower() if name else "marker"


def listed(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


async def command(clocks, clock, action, name="", item_id="", now=None, ago=0, at=""):
    """A spoken or panel marker command: "start", "check", "done" (or "stop"), "cancel" or "list". Returns the
    reply to say. clocks: every clock, searched for the one meant; clock: where a new one starts. item_id (the
    panel, a pop-up) picks one by its unread id. ago (minutes) or at (a clock time): a start or a finish said to be
    earlier. now: a fixed time (tests); a new one then starts at it rather than at the clock's sound."""
    given = now
    now = time.time() if now is None else now
    action = "done" if action == "stop" else action
    name = clean_name(name)
    if action == "list":
        return today(clocks, now)
    if action not in ("start", "check", "done", "cancel"):
        raise ValueError(f"a marker can start, check, be done, cancel or list, not {action!r}")
    back = minutes_ago(ago, at, now) if action in ("start", "done") else 0.0
    if action == "start":
        # no await between this look and start's add, so two starts of one name at once can't both get by it
        same = [i for _c, i in find(clocks) if (i.get("name") or "") == name]
        if same:  # said twice, or one already going: one per name
            return f"{called(same[0]).capitalize()} is already going: {since(same[0], now)}."
        item = await start(clock, name, given, back)
        if back:
            return f"Marked {called(item)} as started at {hhmm(item['start'])}."
        return f"Started {called(item)}."
    going = find(clocks, name, item_id)
    if action == "check":
        if not going:
            entry = logbook().last(name)
            if entry is None:
                return f"There's no {what_of(name)} running."
            if entry.get("end") == "done":
                return (f"{called(entry).capitalize()} ran {spoken(entry['done'] - entry['start'])}, "
                        f"from {hhmm(entry['start'])} to {hhmm(entry['done'])}.")
            return f"{called(entry).capitalize()} started at {hhmm(entry['start'])} and wasn't marked done."
        for c in {id(c): c for c, _i in going}.values():  # each clock shows its own
            mine = [i for cc, i in going if cc is c]
            await tell(c, "  ".join(f"{label(i)} {readout(elapsed(i, now))}" for i in mine), mine[0])
        if len(going) == 1:
            return f"{called(going[0][1]).capitalize()} {since(going[0][1], now)}."
        return " ".join(f"{called(i).capitalize()}, {spoken(elapsed(i, now))}." for _c, i in going)
    if not going:
        entry = logbook().last(name) if action == "done" else None
        if entry is not None and entry.get("end") == "done":
            return f"{called(entry).capitalize()} is already done: it ran {spoken(entry['done'] - entry['start'])}."
        return f"There's no {what_of(name)} running."
    if len(going) > 1 and not item_id:  # never a guess: the log would keep the wrong one's time
        return f"There are {len(going)} going: {listed([called(i) for _c, i in going])}. Say which one."
    c, item = going[0]
    if action == "cancel":
        cancel(c, item)
        return f"Cancelled {called(item)}. It's off the log too."
    when = now - back * 60
    if when < item["start"]:
        raise ValueError(f"{called(item)} started at {hhmm(item['start'])}, after that")
    await finish(c, item, when)
    return f"{called(item).capitalize()} is done: {spoken(elapsed(item, when))}, from {hhmm(item['start'])}."



def today(clocks, now):
    """What was started today, and what's still going from before, for "what did I start today?"."""
    midnight = datetime.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    going = {i["id"] for c in clocks for i in markers(c)}
    entries = [e for e in logbook().entries if e["start"] >= midnight or e.get("id") in going]
    if not entries:
        return "Nothing started today."
    parts = []
    for e in entries:
        day = "" if e["start"] >= midnight else "yesterday " if e["start"] >= midnight - 86400 else \
            datetime.datetime.fromtimestamp(e["start"]).strftime("%A ")
        said = f"{called(e)} {day}at {hhmm(e['start'])}"  # "the glue at 2:10", "the bread yesterday at 5:00"
        if e.get("id") in going:
            parts.append(f"{said}, going for {spoken(now - e['start'])}")
        elif e.get("end") == "done":
            parts.append(f"{said}, done after {spoken(e['done'] - e['start'])}")
        else:
            parts.append(f"{said}, not marked done")
    return "Started today: " + "; ".join(parts) + "."


def mark(start):
    """The LED where the minute hand stood at start (LED 0 is 12 o'clock)."""
    t = time.localtime(start)
    return int((t.tm_min + t.tm_sec / 60) * LEDS / 60) % LEDS


def wrap(first, lights):
    """[(first LED, lights)], split where the run passes 12 o'clock."""
    first %= LEDS
    if first + lights <= LEDS:
        return [(first, lights)]
    return [(first, LEDS - first), (0, first + lights - LEDS)]


def drawing(items, now):
    """[(ring, first LED, lights, colour)] for the drawn markers (lanes 0 and 1): each one's lights on its lane's
    ring, clockwise from its mark, one every LED_S and at least one, so they end just behind the minute hand; then
    each one's whole hours, a pip each on the other lane's ring from its mark, drawn last so they show over the
    other one's lights."""
    arcs, pips = [], []
    drawn = [i for i in items if running(i) and isinstance(i.get("lane"), int) and 0 <= i["lane"] < len(LANES)]
    for item in sorted(drawn, key=lambda i: i["lane"]):
        color, ring = LANES[item["lane"]]
        other = LANES[1 - item["lane"]][1]
        zero = mark(item["start"])
        hours, within = divmod(elapsed(item, now), 3600)
        arcs += [(ring, first, lights, color) for first, lights in wrap(zero, max(1, int(within // LED_S)))]
        for k in range(min(int(hours), MAX_HOUR_PIPS)):
            pips += [(other, first, lights, color) for first, lights in wrap(zero + k * (HOUR_PX + HOUR_GAP), HOUR_PX)]
    return arcs + pips


def screen_words(seconds):
    """'0 MIN', '23 MIN', '1H 05M', '14 HRS': the text screen's words. Six characters or fewer, since longer text
    scrolls on the clock; the name stays off for the same reason."""
    m = int(seconds // 60)
    if m < 60:
        return f"{m} MIN"
    h, m = divmod(m, 60)
    return f"{h}H {m:02d}M" if h < 10 else f"{h} HRS"


def screen(clock, now):
    """The text screen's picture for statusring.watch: (words,) for the newest running marker, () when none runs,
    which deletes the slot."""
    item = newest(clock.unread.items)
    return (screen_words(elapsed(item, now)),) if item else ()


def screen_bytes(picture):
    """The words as a ForecastScene in text-only mode in SCREEN_SLOT. Its template is plain ASCII (the clock
    reads 0x08 as the hour's value and 0xC2 as an icon; the words have neither); the hourly values go unshown."""
    words, = picture
    hour = datetime.datetime.now().replace(minute=0, second=0, microsecond=0)
    scene = pb.ForecastScene(timestamp=calendar.timegm(hour.timetuple()),  # local wall time as if UTC, as forecast.py
                             minColor=SCREEN_RGB, maxColor=SCREEN_RGB, min=0, max=1,
                             values=struct.pack("<24h", *[0] * 24), template=words.encode("ascii"))
    return bytes([FORECAST, SCREEN_PRIORITY, TEXT_ONLY, SCREEN_SLOT]) + scene.SerializeToString()


def tick(clock, now):
    """Keep each marker's words up to date, end one left running MAX_HOURS, and close the log's entries whose
    marker left this clock some other way."""
    changed = False
    for item in markers(clock):
        if elapsed(item, now) >= MAX_HOURS * 3600:  # even when the bridge was down then
            clock.unread.clear(item["id"])
            logbook().ended(item, clock.name, now, "limit")
            log.info("ended itself after %d hours: %s", MAX_HOURS, label(item))
            clock.wake()  # no notice: the ring loses it at once
            continue
        text = text_of(item, now)
        if text != item.get("text"):
            item["text"], changed = text, True
    if changed:
        clock.unread._save()
    for entry in logbook().close_lost(clock.name, {i["id"] for i in markers(clock)}):
        log.info("left the clock without a done: %s", entry.get("name"))


def adopt(clock, now):
    """Stopwatches left from before the markers (kind "stopwatch"): a running one goes on as a marker, logged
    from its start; a stopped one leaves."""
    for item in [i for i in clock.unread.items if i.get("kind") == "stopwatch"]:
        if item.get("stopped") or not isinstance(item.get("start"), (int, float)):
            clock.unread.clear(item["id"])
            continue
        lane = free_lane(clock)
        item.update(kind=KIND, source=SOURCE, name=item.get("name") or STOPWATCH, lane=lane, color=color_of(lane),
                    anim=ANIM)
        item["text"] = text_of(item, now)
        clock.unread._save()
        logbook().started(item, clock.name)
        log.info("a stopwatch goes on as a marker: %s", label(item))


async def watch(clock):
    adopt(clock, time.time())
    while True:
        tick(clock, time.time())
        await asyncio.sleep(CHECK_S)
