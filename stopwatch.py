"""Stopwatch: counts up from when it's started until it's stopped. "Hey glance, start a stopwatch" (or
"stopwatch for the glue"), "how long's the stopwatch?", "stop the stopwatch", "cancel the stopwatch", or the
panel's Stopwatch box (POST /stopwatch).

The clock's own timer only counts down, and it's the only thing on the clock that counts by itself, so a
stopwatch can't tick its seconds there. A stopwatch is an unread item (kind "stopwatch") whose text says how
long it has run in whole minutes ("GLUE 23 MIN", "STOPWATCH 1 HR 5 MIN"), kept up to date by watch() for the
panel's list and Haiku. While it runs the status ring draws only arc(): lights behind the minute hand from
where it stood at the start, one every LED_S, a full ring an hour, and a pip on the next ring in for each
whole hour; a text screen gives its minutes. Started, asked about or stopped, the clock shows its time to the
second once ("GLUE 0:00", "GLUE 23:41"); the start with START_SOUND, and it counts from that sound. The panel
ticks it live.

A stopped one keeps its time on the list ("GLUE 23:41") and leaves it CLEAR_MINUTES after it stopped, like a
finished timer. A running one stays through a clear-all ("clear notifications": unread.Unread.clear) and
stops itself after MAX_HOURS. Several can run, one per name; the arc is the newest one's.

While one runs, the clock shows only it (Greg, 2026-11-27: "When there's a stopwatch running on the glance, I
want to just see the countdown. I don't want to see anything else until I say stop"); holding() says so:
- every other screen leaves the turn (statusring.shows, forecast.watch); the status ring draws only the arc,
  and a text screen in SCREEN_SLOT gives the minutes ("23 MIN": screen; in the go-live test it took no turn
  of its own, and whether it shows over the arc isn't seen yet). Its notices keep the screens waiting only
  about as long as they show (quiet_for), then wake them (Clock.notify's quiet), so a start or stop changes
  the clock within seconds, not after the usual wait after an alert (statusring.QUIET_AFTER_S);
- the replay waits (unread.replay), and so do the ring countdowns, but for a running staged timer, whose
  stage changes ring on the clock's own timer (Clock.refresh_ring);
- an alert marked waits is held unless it comes with the light flash, i.e. it's due now: a pickup, drop-off,
  timer, hard stop or check-in due, a calendar event starting (Clock.alert, Clock.notify). Unmarked, so they
  still show: texts from the people set up in [texts], the answers to what's said or done on the panel, and
  this stopwatch's own notices.
Stopping or cancelling it (or MAX_HOURS) brings everything back. A held alert that was kept (mail, a
follow-up, a /notify with keep) waits on the unread list for the replay; one that wasn't (a warning, a nudge, a
Claude session's alert) is skipped, as the calendar's and pickups' warnings are marked sent.
"""
import asyncio
import calendar
import datetime
import logging
import re
import struct
import time

import desktop
from glance import clock_text, pb

KIND = SOURCE = "stopwatch"
LABEL = "STOPWATCH"
LOOK = {"color": "Google26", "anim": "Wheel"}  # pale gold on the clock (colours.md); no other source uses it
SHOWN = {"sound": "NoneSound", "priority": "critical"}  # like the other spoken confirmations
START_SOUND = "Rise"  # but the start sounds, to mark 0:00 by ear (start); Rise is short, and a timer plays it when set
SWITCH_S = 12  # the screens' wait after a notice of up to 14 characters, then 0.6 s more a character (quiet_for)
CLEAR_MINUTES = 10  # as pickups.TIMER_CLEAR_MINUTES: at least one replay pass shows it stopped, then it goes
MAX_HOURS = 24  # one left running stops itself
CHECK_S = 20
LEDS = 48
LED_S = 3600 // LEDS  # 75 s a light: a full ring an hour
ARC_RING, HOUR_RING = 1, 2  # ring 0 has the unread items, ring 3 the focus stretch
HOUR_PX, HOUR_GAP, MAX_HOUR_PIPS = 2, 2, 12
NAME_CHARS = 24
IGNORED = {"stopwatch", "stop", "watch", "the", "a", "an", "my", "this", "that", "for", "on", "one", "timer"}
SCREEN_SLOT = 9  # the minutes' text screen while one runs; bench scripts mustn't use it
FORECAST, TEXT_ONLY = 7, 16  # a ForecastScene drawn as text only: "OPEN" showed so over the status ring (2026-11-05)
SCREEN_PRIORITY = 16  # as the other screens (statusring.PRIORITY): it waits for its turn
SCREEN_RGB = 0xEFD29B  # pale gold as on the panel; a ForecastScene's colours are RGB, for a graph text only lacks

log = logging.getLogger("glanced.stopwatch")


def running(item):
    """A stopwatch still going: kept through a clear-all. One without a start time (a damaged file) isn't."""
    return item.get("kind") == KIND and not item.get("stopped") and isinstance(item.get("start"), (int, float))


def holding(clock):
    """Whether a stopwatch runs on this clock, so that only it shows there (see the top)."""
    return any(running(i) for i in clock.unread.items)


def newest(items):
    """The newest running stopwatch, the one the arc and the text screen show; None when none runs."""
    return max((i for i in items if running(i)), key=lambda i: i["start"], default=None)


def elapsed(item, now):
    """Seconds it has run, to its stop for a stopped one."""
    return max(0.0, (item.get("stopped") or now) - item["start"])


def label(item):
    return item.get("name") or LABEL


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
    """'0:00', '23:41', '1:05:12': the time as a stopwatch shows it."""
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
    """The list's words: how long it has run in minutes, or its time to the second once it's stopped."""
    if item.get("stopped"):
        return f"{label(item)} {readout(elapsed(item, now))}"
    return f"{label(item)} {minutes(elapsed(item, now))}"


def called(item):
    """'the glue stopwatch' or 'the stopwatch', for replies."""
    return f"the {item['name'].lower()} stopwatch" if item.get("name") else "the stopwatch"


def clean_name(name):
    """What it's for, as the clock shows it: capitals the clock can draw, without the word STOPWATCH or a
    leading THE, A or MY ("the stopwatch" from Haiku's cancel is no name at all)."""
    name = re.sub(r"\bSTOP\s*-?\s*WATCH(?:ES)?\b", " ", clock_text(str(name or "")).upper())
    name = re.sub(r"^\s*(?:(?:THE|AN|A|MY)\b\s*)+", "", name)
    return " ".join(name.split())[:NAME_CHARS].strip(" -")


def find(clocks, words="", stopped_too=False):
    """[(clock, item)] for the stopwatches `words` mean, newest first; running ones only, unless stopped_too.
    With no words, all of them. Else the ones whose name has all the words, when any stopwatch's does (a
    stopped one too, so "stop the bread stopwatch" with BREAD already stopped doesn't stop GLUE); when none
    does, the only one there is (a misheard name), else none."""
    every = sorted(((c, i) for c in clocks for i in c.unread.items
                    if i.get("kind") == KIND and isinstance(i.get("start"), (int, float))),
                   key=lambda ci: ci[1]["start"], reverse=True)
    pool = every if stopped_too else [ci for ci in every if not ci[1].get("stopped")]
    want = [w for w in re.findall(r"[a-z0-9]+", str(words).lower()) if w not in IGNORED]
    if not want:
        return pool

    def named(ci):
        return all(w in (ci[1].get("name") or "").lower() for w in want)
    if any(named(ci) for ci in every):
        return [ci for ci in pool if named(ci)]
    return pool if len(pool) == 1 else []


def quiet_for(text):
    """How long the screens wait after a notice with this text (Clock.notify): about as long as the clock shows
    it, as the text scrolls, with a margin. "TEST 0:00" showed 6 s and "STOPWATCH 5:44" 8.7 s (2026-11-27)."""
    return SWITCH_S + 0.6 * max(0, len(text) - 14)


async def show(clock, items, now, sound=SHOWN["sound"]):
    """Their times to the second on the clock, once ("GLUE 23:41"), silent unless given a sound. Best effort:
    the reply says it anyway. True if the clock took it."""
    text = "  ".join(f"{label(i)} {readout(elapsed(i, now))}" for i in items)[:120]
    try:
        await clock.notify(text=text, **LOOK, **{**SHOWN, "sound": sound}, quiet=quiet_for(text))
    except Exception as e:
        log.warning("stopwatch notice failed: %s", e)
        return False
    return True


async def start(clock, name="", now=None):
    """A new running stopwatch on this clock, shown at 0:00 with START_SOUND. It starts when the clock took that
    notice, so the sound marks 0:00 (Greg, 2026-11-27: "if I'm tracking 30 seconds from an off switch, for
    example, I press off at the correct time"): the write can wait for the link and take a second. Given a now
    (tests), it starts then; with the clock out of reach, when it was asked."""
    fixed = now is not None
    now = time.time() if now is None else now
    item = clock.unread.add({"text": "", **LOOK}, SOURCE)
    item.update(kind=KIND, name=clean_name(name), start=now)
    item["text"] = text_of(item, now)
    clock.unread._save()
    log.info("started: %s", label(item))
    shown = await show(clock, [item], now, START_SOUND)
    # stopped or cancelled while the notice went (a busy link): left as it is, so its time isn't lost
    if shown and not fixed and not item.get("stopped") and any(i is item for i in clock.unread.items):
        item["start"] = time.time()
        clock.unread._save()
    if any(i is item for i in clock.unread.items):  # its Stop button on the laptop, while it runs
        desktop.show(clock, item)
    return item


async def stop(clock, item, now=None):
    """Stop it: its time stays on the list, to the second, until it clears itself."""
    now = time.time() if now is None else now
    item["stopped"] = now
    item["text"] = text_of(item, now)
    clock.unread._save()
    log.info("stopped: %s", item["text"])
    await show(clock, [item], now)
    return item


def says(item, now):
    return f"{(item.get('name') or 'stopwatch').lower().capitalize()}, {spoken(elapsed(item, now))}"


async def command(clocks, clock, action, name="", item_id="", now=None):
    """A spoken or panel stopwatch command: "start", "check", "stop" or "cancel". Returns the reply to say.
    clocks: every clock, searched for the one meant; clock: where a new one starts. item_id (the panel)
    picks one by its unread id instead of the name. now: a fixed time (tests); a new one then starts at it
    rather than at the clock's sound."""
    given = now
    now = time.time() if now is None else now
    name = clean_name(name)
    if action == "start":
        same = [i for _c, i in find(clocks) if (i.get("name") or "") == name]
        if same:  # said twice, or one already going: one per name
            return f"{called(same[0]).capitalize()} is already running: {spoken(elapsed(same[0], now))}."
        item = await start(clock, name, given)
        return f"Started {called(item)}."
    if action not in ("check", "stop", "cancel"):
        raise ValueError(f"a stopwatch can start, check, stop or cancel, not {action!r}")
    if item_id:
        every = [ci for ci in find(clocks, stopped_too=True) if ci[1]["id"] == item_id]
        going = [ci for ci in every if not ci[1].get("stopped")]
    else:
        going, every = find(clocks, name), find(clocks, name, stopped_too=True)
    what = f"{name.lower()} stopwatch" if name else "stopwatch"
    if action == "cancel":  # a running one first: a stopped one goes by itself soon
        if not (going or every):
            return f"There's no {what} to cancel."
        c, item = (going or every)[0]
        c.unread.clear(item["id"])
        c.wake()  # no notice to wait out: the other screens come back at once
        log.info("cancelled: %s", item["text"])
        return f"Cancelled {called(item)}."
    if not going:
        if not every:
            return f"There's no {what} running."
        done = every[0][1]
        if action == "check":
            await show(every[0][0], [done], now)
        return f"{called(done).capitalize()} {'already ' if action == 'stop' else ''}stopped at {spoken(elapsed(done, now))}."
    if action == "stop":
        c, item = going[0]
        await stop(c, item, now)
        return f"Stopped {called(item)} at {spoken(elapsed(item, now))}."
    for c in {id(c): c for c, _i in going}.values():  # check: each clock shows its own
        await show(c, [i for cc, i in going if cc is c], now)
    if len(going) == 1:
        return f"{called(going[0][1]).capitalize()} is at {spoken(elapsed(going[0][1], now))}."
    return ". ".join(says(i, now) for _c, i in going) + "."


def arc(items, now):
    """[(ring, first LED, lights)] for the newest running stopwatch, each run split where it passes 12
    o'clock; [] when none runs. On ARC_RING the lights run clockwise from where the minute hand stood at its
    start (LED 0 is 12 o'clock), one every LED_S and at least one, so the mark shows from the start: they end
    just behind the hand. Each whole hour is a pip on HOUR_RING, from that mark, and the arc starts over."""
    item = newest(items)
    if item is None:
        return []
    t = time.localtime(item["start"])
    zero = int((t.tm_min + t.tm_sec / 60) * LEDS / 60) % LEDS
    hours, within = divmod(elapsed(item, now), 3600)
    out = wrap(ARC_RING, zero, max(1, int(within // LED_S)))
    for k in range(min(int(hours), MAX_HOUR_PIPS)):
        out += wrap(HOUR_RING, zero + k * (HOUR_PX + HOUR_GAP), HOUR_PX)
    return out


def wrap(ring, first, lights):
    first %= LEDS
    if first + lights <= LEDS:
        return [(ring, first, lights)]
    return [(ring, first, LEDS - first), (ring, 0, first + lights - LEDS)]


def screen_words(seconds):
    """'0 MIN', '23 MIN', '1H 05M': the text screen's words. Six characters or fewer up to 10 hours, since
    longer text scrolls on the clock; the name stays off for the same reason."""
    m = int(seconds // 60)
    if m < 60:
        return f"{m} MIN"
    h, m = divmod(m, 60)
    return f"{h}H {m:02d}M"


def screen(clock, now):
    """The text screen's picture for statusring.watch: (words,) for the newest running stopwatch, () when none
    runs, which deletes the slot."""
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
    """Keep each running stopwatch's words up to date, stop one left running MAX_HOURS, and take a stopped
    one off the list CLEAR_MINUTES after it stopped."""
    changed = False
    for item in [i for i in clock.unread.items if i.get("kind") == KIND]:
        if not isinstance(item.get("start"), (int, float)):
            continue
        if item.get("stopped"):
            if now >= item["stopped"] + CLEAR_MINUTES * 60:
                clock.unread.clear(item["id"])
                log.info("cleared itself: %s", item["text"])
            continue
        if elapsed(item, now) >= MAX_HOURS * 3600:  # stopped at its limit, even when the bridge was down then
            item["stopped"] = item["start"] + MAX_HOURS * 3600
            log.info("stopped itself after %d hours: %s", MAX_HOURS, label(item))
            clock.wake()  # no notice: the other screens come back at once
        text = text_of(item, now)
        if text != item.get("text"):
            item["text"], changed = text, True
    if changed:
        clock.unread._save()


async def watch(clock):
    while True:
        await asyncio.sleep(CHECK_S)
        tick(clock, time.time())
