"""Pickups, drop-offs, timers, hard stops and staged timers: "someone's coming in 40 minutes", "Sam's
dropping off a Rhodes at 3", "timer 30 minutes", "I need to stop at 6", "reform the caps: 50V 15, 75V
15...". Each is an unread item with a due time; clearing the item cancels it.

Each kind alerts when added, at its warnings (minutes before; one already passed is skipped), and
when due, with the light flash. A hard stop repeats after it's due, for half an hour unless cleared; a
drop-off, with its own look and sound, every 10 minutes for an hour until it's confirmed come in
(pickupsync.arrive) or cleared. The ring counts down
from ring_from minutes out (None: from the start). A staged timer runs its labelled stages back to
back on the clock's own multi-interval timer, and only alerts at the end. A timer or staged timer
comes off the unread list by itself TIMER_CLEAR_MINUTES after it rang; the others stay until cleared.
"""
import asyncio
import datetime
import logging
import math
import re
import time

import desktop
from glance import clock_text, encode_text, pb

KINDS = {
    "pickup": {"label": "PICKUP", "look": {"color": "DarkGoldenRod", "anim": "Wheel"}, "warn": (10,), "ring_from": 10},
    # someone bringing an instrument in: green blooming Flower and the Hello sound (pickups are gold Wheel, Rise)
    "dropoff": {"label": "DROP-OFF", "look": {"color": "LawnGreen", "anim": "Flower"}, "warn": (10,), "ring_from": 10,
                "sound": "Hello", "repeat_minutes": 10, "repeats": 6, "due_sound": "Hello"},
    "timer": {"label": "TIMER", "look": {"color": "Turquoise", "anim": "Fan"}, "warn": (10,), "ring_from": None},
    "stop": {"label": "STOP", "look": {"color": "Red", "anim": "Pulse"}, "warn": (30, 15, 5), "ring_from": 30,
             "repeat_minutes": 5, "repeats": 6, "due_sound": "Waves"},
    # a run of labelled stages on one native timer: cap reforming, glue-ups, burn-in, bench/admin rhythm
    "stages": {"label": "STAGES", "look": {"color": "Turquoise", "anim": "Wheel"}, "warn": (), "ring_from": None},
    # a daily check-in (checkins.py), put up when due: nags until it's confirmed, then sits in the unread list
    "checkin": {"label": "", "look": {"color": "SkyBlue", "anim": "Pulse"}, "warn": (), "ring_from": None,
                "repeat_minutes": 10, "repeats": 12, "due_sound": "Shine"},
}
# a finished timer stays this long after it rang (Greg, 2026-11-23: "five to ten minutes"), so at least
# one replay pass (every 5 min) shows it again, then it's gone; pickups, stops and check-ins stay
TIMER_CLEAR_MINUTES = 10
SELF_CLEARING = ("timer", "stages")
MAX_STAGES = 20  # the clock refuses a Timer with more intervals (0x87, firmware 1.6.7)
MAX_STAGE_S = MAX_RUN_S = 24 * 3600
MAX_TIMER_BYTES = 500  # one Bluetooth write carries at most 512
ALERT = {"sound": "Rise", "priority": "critical"}
DAY_START, DAY_END = 7, 21  # a bare "2:30" means the next one in these hours (14:30), not 2:30 at night

log = logging.getLogger("glanced.pickups")


def alert_of(kind):
    """The alert settings for this kind: its own sound when it has one (a drop-off), else ALERT's."""
    return {**ALERT, "sound": KINDS[kind].get("sound", ALERT["sound"])}


DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def day_of(day, now=None):
    """'today', 'tomorrow', a weekday ('friday': the next one, today if it's Friday) or 'YYYY-MM-DD' -> a date;
    None for ''. A day already past is refused."""
    now = now or datetime.datetime.now()
    d = str(day or "").strip().lower()
    if not d:
        return None
    if d in ("today", "tonight"):
        return now.date()
    if d == "tomorrow":
        return now.date() + datetime.timedelta(days=1)
    if d in DAYS:
        return now.date() + datetime.timedelta(days=(DAYS.index(d) - now.weekday()) % 7)
    try:
        date = datetime.date.fromisoformat(d)
    except ValueError:
        raise ValueError(f"I didn't catch the day {day!r}") from None
    if date < now.date():
        raise ValueError(f"{date:%A %B} {date.day} is already past")
    return date


def later_day(due, now=None):
    """True when epoch `due` falls on a day after today (local time)."""
    now = now or datetime.datetime.now()
    return datetime.datetime.fromtimestamp(due).date() > now.date()


def parse_when(when, now=None, day=None):
    """'40', '40m', '30s', '1h', '1h30', '1:30' (from now) or '2:30pm', '14:30', '3pm' (clock time) -> epoch seconds.
    With a day (a date, from day_of) a clock time is on that day; a time from now ignores it."""
    now = now or datetime.datetime.now()
    w = str(when).strip().lower().replace(" ", "")
    if m := re.fullmatch(r"(\d+)(?:m|min)?", w):
        return (now + datetime.timedelta(minutes=int(m[1]))).timestamp()
    if m := re.fullmatch(r"(\d+)(?:s|secs?|seconds?)", w):  # the clock's Timer counts seconds
        return (now + datetime.timedelta(seconds=int(m[1]))).timestamp()
    if m := re.fullmatch(r"(\d+)h(?:(\d+)m?)?", w):
        return (now + datetime.timedelta(hours=int(m[1]), minutes=int(m[2] or 0))).timestamp()
    if m := re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", w):
        hour, minute, ampm = int(m[1]), int(m[2] or 0), m[3]
        if hour > 23 or minute > 59 or (ampm and not 1 <= hour <= 12):
            raise ValueError(f"{when!r} isn't a time of day")
        if ampm:
            hours = [hour % 12 + (12 if ampm == "pm" else 0)]
        elif 1 <= hour <= 11:
            hours = [hour, hour + 12]  # "2:30" is whichever 2:30 comes next
        else:
            hours = [hour]
        if day is not None and day != now.date():  # "tomorrow around 5": 5 pm that day, not 5 am
            times = [datetime.datetime.combine(day, datetime.time(h, minute)) for h in hours]
            daytime = [t for t in times if DAY_START <= t.hour < DAY_END] if len(hours) > 1 else []
            return min(daytime or times).timestamp()
        times = [now.replace(hour=h, minute=minute, second=0, microsecond=0) + datetime.timedelta(days=d)
                 for d in (0, 1) for h in hours]
        upcoming = [t for t in times if t > now]
        daytime = [t for t in upcoming if DAY_START <= t.hour < DAY_END] if len(hours) > 1 else []
        return min(daytime or upcoming).timestamp()
    raise ValueError(f"don't understand time {when!r}")


def clock_time(epoch):
    return datetime.datetime.fromtimestamp(epoch).strftime("%I:%M").lstrip("0")


def text_of(item):  # a check-in may say something other than its name ("say")
    return " ".join(filter(None, (KINDS[item["kind"]]["label"], item.get("say") or item.get("name"), clock_time(item["due"]))))[:120]


def schedule(item, due):
    """Set (or move) an item's due time: text, warnings already passed, and countdown start afresh."""
    spec = KINDS[item["kind"]]
    left = due - time.time()
    item.update(due=due, text=text_of({**item, "due": due}),
                fired=[w for w in spec["warn"] if left <= (w + 1) * 60])
    for key in ("done", "done_at", "repeated", "ringing", "ring_due", "ring_text"):
        item.pop(key, None)


async def add(clock, name, when, kind="pickup", due=None, waits=False):
    """when as parse_when takes it, or due (epoch seconds) instead. waits: its "added" alert isn't an answer to
    something just said or done (a shop-app pickup coming onto the clock), so it waits while a stopwatch runs."""
    spec = KINDS[kind]
    due = parse_when(when) if due is None else due
    item = clock.unread.add({"text": "", **spec["look"]}, kind)
    item.update(kind=kind, name=name)
    schedule(item, due)
    clock.unread._save()
    log.info("%s added: %s", kind, item["text"])
    if waits:  # from the shop app: news on the laptop too, where one just said or typed isn't
        desktop.show(clock, item)
    await start_ring(clock, item)
    try:
        await clock.notify(text=item["text"], **spec["look"], **alert_of(kind), waits=waits)
    except Exception as e:
        log.warning("%s alert failed: %s", kind, e)
    return item


STOPWORDS = ("the", "a", "an", "my", "that", "it", "one", "reminder", "hard")


def matches(clock, what=""):
    """(clock, item) for each timer, pickup, drop-off, stop or staged timer on this clock whose text has
    all the words ("timer" also matches a staged timer: "the caps timer"; "dropoff" a drop-off)."""
    words = [w for w in re.findall(r"[a-z0-9]+", what.lower()) if w not in STOPWORDS]
    return [(clock, i) for i in clock.unread.items if i.get("due") and i.get("kind") in KINDS  # a check-in's name may not be in its text
            and all(w in f"{i['text']} {i.get('name', '')}".lower() or w == i["kind"] or (w == "timer" and i.get("stages"))
                    for w in words)]


def best(candidates):
    """The one meant: one going off (due in the last 15 minutes, latest first), else the newest set."""
    now = time.time()
    going_off = [c for c in candidates if 0 <= now - c[1]["due"] <= 15 * 60]
    if going_off:
        return max(going_off, key=lambda c: c[1]["due"])
    return max(candidates, key=lambda c: c[1].get("time", 0), default=None)


def stages_left(item, now):
    """For a staged timer: [(label, seconds)] still ahead, the current one shortened; else []."""
    if not item.get("stages"):
        return []
    out, t = [], item["start"]
    for label, seconds in item["stages"]:
        end = t + seconds
        if end > now:
            out.append((label, max(1, int(end - max(t, now)))))
        t = end
    return out


def timer_payload(stages, final_text):
    """The clock's Timer command for [(label, seconds)] stages, run back to back."""
    timer = pb.Timer()
    for label, seconds in stages:
        interval = timer.intervals.add(duration=int(seconds))
        if label:
            interval.text.add(text=encode_text(clock_text(label)[:24]))
    timer.finalText.add(text=encode_text(clock_text(final_text)[:24] or "TIME"))
    return bytes([3, 0, 0, 0]) + timer.SerializeToString()


def clean_stages(stages, name):
    """[(label, minutes)] -> [(LABEL, seconds)], checked: ValueError says what's wrong."""
    out = []
    for n, (label, minutes) in enumerate(stages, 1):
        minutes = float(minutes)
        if not math.isfinite(minutes):
            raise ValueError("a stage needs a length in minutes")
        seconds = round(minutes * 60)
        if seconds <= 0:
            continue  # a zero-length stage is left out
        if seconds > MAX_STAGE_S:
            raise ValueError("a stage can be 24 hours at most")
        out.append((clock_text(label).upper()[:24] or f"STEP {n}", seconds))
    if not out:
        raise ValueError("no stages with a length")
    if len(out) > MAX_STAGES:
        raise ValueError(f"that's {len(out)} stages; {MAX_STAGES} at most")
    if sum(s for _, s in out) > MAX_RUN_S:
        raise ValueError("a staged timer can run 24 hours at most")
    if len(timer_payload(out, name)) > MAX_TIMER_BYTES:
        raise ValueError("too many stages with long labels for the clock; shorten the labels")
    return out


async def add_stages(clock, name, stages):
    """A staged timer: stages = [(label, minutes)], run back to back on the clock's own timer.
    Everything is checked before anything is saved."""
    name = str(name).upper()[:40]
    stages = clean_stages(stages, name)
    spec = KINDS["stages"]
    now = time.time()
    item = clock.unread.add({"text": "", **spec["look"]}, "stages")
    item.update(kind="stages", name=name, stages=stages, start=now)
    schedule(item, now + sum(s for _, s in stages))
    clock.unread._save()
    log.info("stages added: %s (%s)", item["text"], ", ".join(f"{l} {s // 60}m" for l, s in stages))
    await start_ring(clock, item)
    try:
        await clock.notify(text=f"{item['text']}: {stages[0][0]} FIRST", **spec["look"], **ALERT)
    except Exception as e:
        log.warning("stages alert failed: %s", e)
    return item


def find(clock, what=""):
    """The item on this clock that `what` means (see best), or None."""
    found = best(matches(clock, what))
    return found[1] if found else None


async def change(clock, item, name=None, due=None):
    """Rename and/or reschedule an existing item, then put it back on the ring and show it.
    A rename alone keeps its warnings and nag state; a new time re-arms them."""
    if name is not None:
        item["name"] = name
        if item.get("ring_text"):
            item["ring_text"] = name[:24] or KINDS[item["kind"]]["label"]
    if due is not None:
        schedule(item, due)
    else:
        item["text"] = text_of(item)
    clock.unread._save()
    log.info("%s changed: %s", item["kind"], item["text"])
    await clock.refresh_ring()
    await start_ring(clock, item)
    try:
        await clock.notify(text=item["text"], **KINDS[item["kind"]]["look"], **alert_of(item["kind"]))
    except Exception as e:
        log.warning("%s alert failed: %s", item["kind"], e)
    return item


async def move(src, dst, item, name=None, due=None):
    """Move an item to another clock, optionally renamed or rescheduled there; it keeps when it
    was set. Added to the destination before it's removed from the source."""
    moved = dst.unread.add({"text": "", **KINDS[item["kind"]]["look"]}, item["kind"])
    moved.update(kind=item["kind"], name=item.get("name", ""), time=item.get("time", moved["time"]))
    if item.get("shop_id"):  # the same pickup in the shop app (pickupsync), not a new one
        moved["shop_id"] = item["shop_id"]
    result = await change(dst, moved, name=name, due=due if due is not None else item["due"])
    src.unread.clear(item["id"])
    await src.refresh_ring()
    return result


async def start_ring(clock, item):
    spec = KINDS[item["kind"]]
    if not item.get("ringing") and (spec["ring_from"] is None or item["due"] - time.time() <= spec["ring_from"] * 60):
        item["ringing"] = True
        await clock.countdown(item["due"], item["id"], item.get("name") or spec["label"])


def next_stage(item, spec, now):
    """The alert this item owes now, as (stage text, sound), updating its bookkeeping; or None."""
    due, fired = item["due"], item.setdefault("fired", [])
    if now < due:
        reached = [w for w in spec["warn"] if w not in fired and now >= due - w * 60]
        if not reached:
            return None
        fired.extend(reached)  # several reached at once (a late start): say only the nearest
        return f"{min(reached)} MIN", spec.get("sound", ALERT["sound"])
    if not item.get("done"):
        # come up late (the bridge was down): the repeats already missed are skipped, not fired in a burst
        every = spec.get("repeat_minutes")
        missed = min(spec.get("repeats", 0), int((now - due) // (every * 60))) if every else 0
        item["done"], item["done_at"], item["repeated"] = True, now, missed
        return "NOW", item.get("sound") or spec.get("due_sound", ALERT["sound"])
    every = spec.get("repeat_minutes")
    if every and item["repeated"] < spec["repeats"] and now >= due + (item["repeated"] + 1) * every * 60:
        item["repeated"] += 1
        return "NOW", item.get("sound") or spec.get("due_sound", ALERT["sound"])
    return None


def finished(item, now):
    """A timer or staged timer that rang TIMER_CLEAR_MINUTES ago: time it left the unread list. Timed from
    its ring, so one that rang late (the bridge was down) still stays the full while; one that rang
    before done_at was kept is timed from its due time."""
    return (item.get("kind") in SELF_CLEARING and item.get("done")
            and now >= item.get("done_at", item["due"]) + TIMER_CLEAR_MINUTES * 60)


def pause(clock, now):
    """Seconds to the next check: 20, or just after the next due time if that's sooner (a 30-second timer)."""
    dues = [i["due"] - now for i in clock.unread.items if i.get("due") and i.get("kind") in KINDS and not i.get("done")]
    return min([20.0] + [d + 0.2 for d in dues if d > 0])


async def watch(clock):
    while True:
        await asyncio.sleep(pause(clock, time.time()))
        await clock.refresh_ring()
        now = time.time()
        for item in list(clock.unread.items):
            if not item.get("due") or item.get("kind") not in KINDS:
                continue
            spec = KINDS[item["kind"]]
            if finished(item, now):  # off the list, so the replay stops showing it
                clock.unread.clear(item["id"])
                log.info("%s cleared itself: %s", spec["label"], item["text"])
                continue
            await start_ring(clock, item)
            owed = next_stage(item, spec, now)
            clock.unread._save()
            if not owed:
                continue
            stage, sound = owed
            desktop.show(clock, item, urgent=stage == "NOW")  # on the laptop too, even while a stopwatch holds the clock
            name = item.get("name", "")
            words = (spec["label"], stage, name) if spec["label"] else (item.get("say") or name, stage)  # "MEDS NOW"
            try:  # while a stopwatch runs only the flashed NOW gets through; a warning is skipped, not put off
                await clock.notify(text=" ".join(filter(None, words))[:120], **spec["look"], sound=sound,
                                   priority=ALERT["priority"], flash=stage == "NOW", waits=True)
                log.info("%s %s: %s", spec["label"], stage, name)
            except Exception as e:
                log.warning("%s alert failed: %s", spec["label"], e)
