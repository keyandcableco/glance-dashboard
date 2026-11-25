"""Lost time: the clock kept reading our time after every glanced start, and a clock that has lost its time
caught and fixed without anyone asking.

A clock that restarts comes back with a wrong time (most likely 2026-11-24 15:30). When that time falls in
its recurring quiet hours (23:00-04:00 on the shop clock) it holds every screen back and shows only critical
notices, so it looks frozen. It reads our time (glanced.on_read) on connecting and then hourly, but each
glanced restart that came while it was reading stopped that (three in November 2026; one plain drop did
too), and plain reconnects brought it back once in nine. What did, each time it was tried (2026-11-16 10:01,
2026-11-24 18:29, 2026-11-25 18:07): restarting glanced, then dropping the link once 10-25 s after it was
back. The clock read the time on the reconnect and hourly after.

after_start() makes that drop after every glanced start: DROP_AFTER_S after the clock is linked, unless it
has read the time since the start. Not while an alert or countdown might be cut off, and at most
MAX_DROPS_AN_HOUR in an hour and MAX_DROPS_A_DAY in 24 h per clock, so a glanced that keeps crashing and
starting again can't drop the link every half minute (each drop is a small risk: on 2026-11-10 the shop
clock switched itself off a minute after one); a drop held back waits its turn. Reads stopped by a plain
drop wait for the next start.

watch() reads the clock's State every CHECK_S. DND_BIT on (do-not-disturb in effect) with permanentDND off,
while our time is MARGIN_MIN or more outside its recurring quiet hours (taken to run to the end of
tillHour's hour), means its time is wrong. Seen on STREAK checks in a row on one link, once after_start() is
done, and not while an alert or countdown might be cut off, it has systemd restart glanced, and the new
glanced's after_start() makes the drop. Fixes are MIN_GAP_S apart and at most MAX_A_DAY in 24 h, in case
the clock doesn't come back or the bit means more than is known.

Not seen: a wrong time outside the quiet hours (the clock reports no time of its own). A time read counts
from any clock (bless doesn't say which), so with two clocks linked another's read could pass for this one's.
"""
import asyncio
import datetime
import json
import logging
import os
import time
from pathlib import Path

import statusring

HERE = Path(__file__).parent
STATE = HERE / "losttime.json"
STATE_CHAR = "5075fc78-1e0e-11e7-93ae-92361f002671"  # State: 16 flag bits, little-endian (PROTOCOL.md)
DND_BIT = 0x0010  # do-not-disturb in effect: permanentDND, or the recurring quiet hours by the clock's own time
CHECK_S = 5 * 60
STREAK = 2  # checks in a row that find the time wrong; a new link's first check doesn't count
MARGIN_MIN = 15  # our time this far outside the quiet hours, so a clock a little slow or fast is outside too
DROP_AFTER_S = 10  # the link is dropped this long after it's up (10 and 25 s after a restart both worked)
READ_WAIT_S = 60  # the clock read the time 9, 13 and 16 s after the drop
POLL_S = 1  # how often after_start() looks at the link and for a read
MAX_DROPS_AN_HOUR = 3
MAX_DROPS_A_DAY = 8  # glanced started at most 4 times a day in November 2026
HOUR_S = 3600
MIN_GAP_S = 2 * 3600
MAX_A_DAY = 3
DAY_S = 24 * 3600
UNIT = "glanced.service"

log = logging.getLogger("glanced.losttime")

# both on the monotonic clock, which a time step at boot can't move
started = time.monotonic()  # this glanced's start (the import): a time read after it means the clock is reading
last_read = 0.0  # when a clock last read our time: glanced.on_read calls time_read()
_state = None  # shared by every clock's watch() and after_start(), loaded once
watched = []  # every clock with a watch(): a restart cuts off all of them
settled = set()  # clocks whose after_start() is done in this glanced: it dropped the link, or the clock read the time


def time_read():
    global last_read
    last_read = time.monotonic()


def local_now():
    return datetime.datetime.now()


def state():
    """{"tries": [when each fix restarted glanced], "drops": {clock name: [when after_start() dropped its link]}},
    the last day of each."""
    global _state
    if _state is None:
        now = time.time()
        try:
            data = json.loads(STATE.read_text())
            _state = {"tries": [float(t) for t in data.get("tries", []) if now - float(t) < DAY_S],
                      "drops": {str(k): [float(t) for t in v if now - float(t) < DAY_S]
                                for k, v in (data.get("drops") or {}).items()}}
        except (OSError, ValueError, TypeError, AttributeError):
            _state = {"tries": [], "drops": {}}
    return _state


def save():
    try:
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state()))
        tmp.replace(STATE)
        return True
    except OSError as e:
        log.warning("couldn't save %s: %s", STATE.name, e)
        return False


def quiet(minute, from_hour, till_hour, margin=0):
    """Whether minute of the day is in the quiet hours from_hour -> till_hour (which may run past
    midnight), widened by margin minutes at each end. from == till counts as quiet all day: what the
    clock makes of it isn't known, and a wrong guess would restart glanced for nothing."""
    length = (till_hour - from_hour) % 24 * 60
    if not length:
        return True
    return (minute - (from_hour % 24 * 60 - margin)) % 1440 < length + 2 * margin


def lost(bits, settings, now):
    """Why the clock's time looks wrong, or None. bits: its State; settings: its Settings; now: our local time.
    The quiet hours are taken to run to the end of tillHour's hour: whether the clock ends them at
    tillHour:00 or an hour later isn't known, and a wrong guess would restart glanced every night."""
    if not bits & DND_BIT or settings.permanentDND or not settings.dnd.recurring:
        return None
    minute = now.hour * 60 + now.minute
    windows = [settings.dnd] + ([settings.silent] if settings.HasField("silent") and settings.silent.recurring else [])
    for w in windows:
        if w.fromHour % 24 == w.tillHour % 24 or quiet(minute, w.fromHour, w.tillHour + 1, MARGIN_MIN):
            return None
    return f"its quiet hours are on at {now:%H:%M}, outside {settings.dnd.fromHour}:00-{settings.dnd.tillHour}:00"


def too_soon(now):
    """None if a fix may run now, else why not."""
    tries = [t for t in state()["tries"] if now - t < DAY_S]
    if tries and now - max(tries) < MIN_GAP_S:
        return f"the last fix was {round((now - max(tries)) / 60)} min ago"
    if len(tries) >= MAX_A_DAY:
        return f"{len(tries)} fixes in the last 24 h already"
    return None


def drops_held(name, now):
    """None if after_start() may drop the clock's link now, else why not."""
    drops = [t for t in state()["drops"].get(name, []) if now - t < DAY_S]
    if sum(now - t < HOUR_S for t in drops) >= MAX_DROPS_AN_HOUR:
        return f"{MAX_DROPS_AN_HOUR} drops in the last hour already"
    if len(drops) >= MAX_DROPS_A_DAY:
        return f"{MAX_DROPS_A_DAY} drops in the last 24 h already"
    return None


async def restart():
    """Have systemd restart glanced, which ends this process. False if that can't be done."""
    if not os.environ.get("INVOCATION_ID"):  # systemd sets it; a glanced run by hand has nobody to start it again
        log.warning("glanced isn't running under systemd: restart it by hand")
        return False
    try:
        proc = await asyncio.create_subprocess_exec("systemctl", "--user", "--no-block", "restart", UNIT,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
    except OSError as e:
        log.warning("couldn't run systemctl: %s", e)
        return False
    if proc.returncode:
        log.warning("systemctl restart failed: %s", err.decode(errors="replace").strip())
        return False
    return True


async def after_start(clock):
    """Drop the clock's link once after this glanced's start, DROP_AFTER_S after it's linked, unless the
    clock has read the time since: a restart over a link that stays up stops its hourly reads (module
    docstring). Waits for the link, for any alert or countdown to end, and for the drop limits."""
    client, linked_at, said = None, 0.0, set()
    while clock.name not in settled:  # settled already: supervised() started this again after a crash
        await asyncio.sleep(POLL_S)
        if last_read > started:
            settled.add(clock.name)  # it's reading: nothing to do
            return
        if not clock.connected:
            client = None
            continue
        if clock.client is not client:  # a new link: the clock gets DROP_AFTER_S to read the time (it reads within 1 s)
            client, linked_at = clock.client, time.monotonic()
            continue
        if time.monotonic() - linked_at < DROP_AFTER_S:
            continue
        now = time.time()
        busy = statusring.busy(clock, now) or statusring.counting_down(clock, now)
        why = "an alert or countdown is on" if busy else drops_held(clock.name, now)
        if why:
            if why not in said:
                log.info("%s: the link drop after glanced's start waits: %s", clock.name, why)
                said.add(why)
            continue
        drops = state()["drops"]
        drops[clock.name] = [t for t in drops.get(clock.name, []) if now - t < DAY_S] + [now]
        settled.add(clock.name)  # from here on, once: a crash mustn't bring a second drop
        if not save():  # unsaved, a glanced that keeps starting again could drop the link every time
            drops[clock.name].pop()
            log.warning("%s: not dropping the link after glanced's start: the drop couldn't be saved", clock.name)
            return
        log.info("%s: dropping the link once so the clock reads the time (none since glanced started)", clock.name)
        try:
            await asyncio.wait_for(clock.client.disconnect(), 30)
        except Exception as e:
            log.warning("%s: dropping the link failed: %s", clock.name, str(e) or type(e).__name__)
        began = time.monotonic()
        while last_read <= started and time.monotonic() - began < READ_WAIT_S:
            await asyncio.sleep(POLL_S)
        if last_read > started:
            log.info("%s: the clock read the time again", clock.name)
        else:
            log.warning("%s: no time read within %d s of the drop; the State checks carry on", clock.name, READ_WAIT_S)


async def watch(clock, restart=restart):
    """Check the clock's State every CHECK_S, and fix a lost time (module docstring)."""
    if clock not in watched:
        watched.append(clock)
    client, streak, held = None, 0, False
    while True:
        await asyncio.sleep(CHECK_S)
        if not clock.connected:
            continue
        if clock.client is not client:  # a new link: its first State isn't trusted, and the count starts again
            client, streak, held = clock.client, 0, False
            continue
        try:
            bits = await clock.read_state()
            why = lost(bits, await clock.read_settings(), local_now()) if bits & DND_BIT else None
        except Exception as e:  # BLE errors come in many types; the next check tries again, counting from one
            log.debug("%s: State check failed: %s", clock.name, e)
            streak = 0
            continue
        if not why:
            streak, held = 0, False
            continue
        streak += 1
        if streak <= STREAK:
            log.info("%s: the clock's time looks wrong: %s (State 0x%04x), check %d of %d",
                     clock.name, why, bits, streak, STREAK)
        if streak < STREAK:
            continue
        now = time.time()
        if any(statusring.busy(c, now) or statusring.counting_down(c, now) for c in watched):
            continue  # the restart could cut off an alert or countdown on any clock: the next check
        # a restart before this start's drop is made would bring no drop either
        wait = too_soon(now) or (None if clock.name in settled else "the link drop after glanced's start is still to come")
        if wait:
            if not held:
                log.warning("%s: not fixing the clock's time yet: %s", clock.name, wait)
                held = True
            continue
        st = state()
        st["tries"] = [t for t in st["tries"] if now - t < DAY_S] + [now]
        if not save():  # unsaved, a glanced that keeps finding the time wrong could restart every few minutes
            continue
        log.warning("%s: the clock seems to have lost its time; restarting glanced, which then drops the link "
                    "once so it reads ours", clock.name)
        await restart()
