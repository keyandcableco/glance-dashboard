"""Lost time: a clock that has lost its time and can't read ours, caught and fixed without anyone asking.

A clock that restarts comes back with a wrong time (most likely 2026-11-24 15:30). When that time falls in
its recurring quiet hours (23:00-04:00 on the shop clock) it holds every screen back and shows only critical
notices, so it looks frozen. It reads our time (glanced.on_read) on connecting and then hourly, but each
glanced restart that came while it was reading stopped that (three in November 2026; one plain drop did
too), and plain reconnects brought it back once in nine. What did, both times it was tried (2026-11-16
10:01, 2026-11-24 18:29): restarting glanced, then dropping the link once 10-25 s after it was back. The
clock read the time on the reconnect and hourly after.

watch() reads the clock's State every CHECK_S. DND_BIT on (do-not-disturb in effect) with permanentDND off,
while our time is MARGIN_MIN or more outside its recurring quiet hours (taken to run to the end of
tillHour's hour), means its time is wrong. Seen on
STREAK checks in a row on one link, and not while an alert or countdown might be cut off, it writes a marker
to STATE and has systemd restart glanced. The new glanced's watch() finds the marker and drops that clock's
link DROP_AFTER_S after it's back, once, unless a time read came first. Fixes are MIN_GAP_S apart and at
most MAX_A_DAY in 24 h, in case the clock doesn't come back or the bit means more than is known; each drop
is a small risk (on 2026-11-10 the shop clock switched itself off a minute after one).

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
DROP_AFTER_S = 10  # after the restart, the link is dropped this long after it's back (10 and 25 s both worked)
PENDING_S = 10 * 60  # a marker older than this is left over from a restart that never came: dropped unused
READ_WAIT_S = 60  # the clock read the time 9 and 16 s after the drop
POLL_S = 1  # how often finish() looks for the link and the read
MIN_GAP_S = 2 * 3600
MAX_A_DAY = 3
DAY_S = 24 * 3600
UNIT = "glanced.service"

log = logging.getLogger("glanced.losttime")

last_read = 0.0  # when a clock last read our time: glanced.on_read calls time_read()
_state = None  # shared by every clock's watch(), loaded once
watched = []  # every clock with a watch(): a restart cuts off all of them


def time_read():
    global last_read
    last_read = time.time()


def local_now():
    return datetime.datetime.now()


def state():
    """{"tries": [when each fix restarted glanced], "pending": {clock name: {"at", "dropped"}}}."""
    global _state
    if _state is None:
        now = time.time()
        try:
            data = json.loads(STATE.read_text())
            _state = {"tries": [float(t) for t in data.get("tries", []) if now - float(t) < DAY_S],
                      "pending": {str(k): dict(v) for k, v in (data.get("pending") or {}).items()
                                  if 0 <= now - float(v.get("at", 0)) < PENDING_S}}
        except (OSError, ValueError, TypeError, AttributeError):
            _state = {"tries": [], "pending": {}}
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


async def restart():
    """Have systemd restart glanced, which ends this process. False if that can't be done."""
    if not os.environ.get("INVOCATION_ID"):  # systemd sets it; a glanced run by hand has nobody to start it again
        log.warning("glanced isn't running under systemd: restart it by hand, then drop the link once")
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


async def finish(clock):
    """The second half of a fix, in the glanced the restart started: drop the clock's link once,
    DROP_AFTER_S after it's back, unless the clock has read the time since the restart."""
    st = state()
    pending = st["pending"].get(clock.name)
    if not pending:
        return
    at = float(pending.get("at", 0))
    if pending.get("dropped") or not 0 <= time.time() - at < PENDING_S:
        st["pending"].pop(clock.name, None)
        save()
        return
    while not clock.connected:
        if time.time() - at >= PENDING_S:
            log.warning("%s: the clock didn't link after the restart for its lost time; the checks carry on", clock.name)
            st["pending"].pop(clock.name, None)
            save()
            return
        await asyncio.sleep(POLL_S)
    await asyncio.sleep(DROP_AFTER_S)
    if last_read <= at and clock.connected:
        pending["dropped"] = True
        save()  # first: a glanced that dies just after the drop mustn't drop it again
        log.info("%s: dropping the link once so the clock reads the time (after the restart for its lost time)",
                 clock.name)
        try:
            await asyncio.wait_for(clock.client.disconnect(), 30)
        except Exception as e:
            log.warning("%s: dropping the link failed: %s", clock.name, str(e) or type(e).__name__)
    began = time.time()
    while last_read <= at and time.time() - began < READ_WAIT_S:
        await asyncio.sleep(POLL_S)
    if last_read > at:
        log.info("%s: the clock read the time again", clock.name)
    else:
        log.warning("%s: no time read within %d s of the drop; the checks carry on", clock.name, READ_WAIT_S)
    st["pending"].pop(clock.name, None)
    save()


async def watch(clock, restart=restart):
    """Finish a fix the last glanced started, then check the clock's State every CHECK_S (module docstring)."""
    if clock not in watched:
        watched.append(clock)
    await finish(clock)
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
        wait = too_soon(now)
        if wait:
            if not held:
                log.warning("%s: not fixing the clock's time yet: %s", clock.name, wait)
                held = True
            continue
        st = state()
        st["tries"] = [t for t in st["tries"] if now - t < DAY_S] + [now]
        st["pending"][clock.name] = {"at": now, "dropped": False}
        if not save():  # without the marker the new glanced wouldn't drop the link, and the restart alone doesn't do it
            st["pending"].pop(clock.name, None)
            continue
        log.warning("%s: the clock seems to have lost its time; restarting glanced, then dropping the link once "
                    "so it reads ours", clock.name)
        if not await restart():
            st["pending"].pop(clock.name, None)
            save()
