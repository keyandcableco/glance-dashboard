"""Light shows and words round the rings on a clock on our own firmware (app 0.9.0+, firmware/zephyr
shows.c): stock's Screensaver and Words screens, done the firmware's way.

Every TURN_S something goes on the rings: one of the firmware's light shows for SHOW_S, or words scrolling
across the top half of the rings PASSES times; with both on they take turns, so words every 2 minutes. A
mirror follows the panel's Screensaver and Words switches of the clock it shows; a clock of its own, its own.

The words (Greg, 2026-12-17: "more often", and "context dependent"): what was typed on the panel, alone while
it lasts; else the lines that fit the moment, taking turns, each short enough to read in a second or two:
- the next pickup, drop-off, hard stop or calendar event due within DUE_AHEAD_S: BOB 6PM;
- past JOB_LINE_S on the newest running started marker, else on the shop app's clocked-in job: 2H HARTLEY;
- rain or snow coming before midnight (NWS's hourly short forecast, or Open-Meteo's code): RAIN AT 3PM;
- website orders waiting to ship (the shop app's /api/orders): 2 TO SHIP;
- with no job running (no marker, no shop app job), the first repair booked on the bench today (/api/schedule):
  NEXT HARTLEY.
The words source's (the GTD Today item) stays on the matrix in the middle and is no longer on the rings. The shows go round rainbow, fire, party, aurora, comets and ripple. Rain and snow play
only while it rains or snows where the [forecast] section says (NWS's hourly short forecast, or
Open-Meteo's weather code, read every WEATHER_EVERY_S while the screensaver is on): then every other show.
With the GTD item on the matrix, the plain round's show is the item's own (todo.py: its project, words, urgency).

Days and words of their own (slice 1e): on a holiday (with the panel's Animation switch on, as stock's holiday
animation) its show takes the place of the round, and its greeting joins the words; in the shop's open hours
([clocks.<name>.open] hours = "10-6", days = ["Tue", ...]) "OPEN 10-6" plays once when the shop opens (within
OPENING_S; it took turns all day until 2026-12-17); with the panel's Forecast switch on, a forecast line ("34F CLOUDY - SNOW AT
3PM", NWS only) joins them too. All of those are words: only with the Words switch on. The words that take turns
go round one by one.

Cues come ahead of all that, whatever the switches say: the sale bell (a party show when an email rule with
bell = true rings, zclock.ZClock.alert) and the hyperfocus nudge (Greg, 2026-12-16: on the newest running started
marker, at 1 hour the aurora show then STRETCH in amber, at 2 hours the aurora then WATER in red, in step with ring
1's own amber and red). A cue waits only for quiet hours, the battery, a countdown ringing, the top of the hour and
whatever the rings play already; not for a message, so an email left unread can't hold it back for hours. One that
can't play within its keep (CUE_KEEP_S) is dropped.

The rings are left alone while the clock has more to say: a message other than the GTD item or one of
Claude's questions, which can wait for hours (a check-in, a pickup, a passing alert...), a countdown on its timer (or one that rang within RANG_S), its quiet
hours, and round the top of the hour (the firmware's own little show). Once the clock is free again they
wait GAP_S before playing. A message or a countdown that comes while the rings play stops them
(zclock.ZClock.stop_rings), so its breathing ring or its arc shows at once.
"""
import asyncio
import datetime
import logging
import re
import time

import aiohttp

import deliveries
import forecast
import marker
import pickups
import ringwords
import todo
import zclock
import zrings

log = logging.getLogger("glanced.zshows")

TURN_S = 60            # shows and words take turns: each every 2 minutes (words every 4 until 2026-12-17)
SHOW_S = 20
PASSES = 2
GAP_S = 20             # at least this long between one thing on the rings, or a busy clock, and the next
RANG_S = 10 * 60
TOP_OF_HOUR_S = 10     # the firmware's own show plays the first 4 s of the hour, 8:00 to 21:00:
BEFORE_HOUR_S = 75     # nothing starts so late that it runs into it (the longest words take about 65 s)
LOOK_S = 5
WEATHER_EVERY_S = 30 * 60
TEXT_LEN = 64          # shows.c keeps this many letters
NUDGES = ((3600, "STRETCH", (255, 130, 0)), (7200, "WATER", (255, 30, 0)))  # ring 1 turns amber at 1 h, red at 2 h
NUDGE_LATE_S = 15 * 60  # a nudge more than this past its time (its marker wasn't the newest then) isn't played
COL_MS, WINDOW = 110, 25  # shows.c: the words move a column every 110 ms through 25 across the top half
SHOWS = ("rainbow", "fire", "rain", "snow", "party", "aurora", "comets", "ripple")  # the firmware's 1..8
ROUND = ("rainbow", "fire", "party", "aurora", "comets", "ripple")
SNOW_WORDS = ("snow", "flurr", "sleet", "ice pellets", "wintry")
RAIN_WORDS = ("rain", "shower", "drizzle", "thunder", "storm")
HOLIDAYS = {  # (month, day): (show, greeting, colour); colours at amber or below (yellow shows green, white blue)
    (1, 1): ("party", "HAPPY NEW YEAR", "DarkGoldenRod"),
    (2, 14): ("ripple", "HAPPY VALENTINES DAY <3", "MediumVioletRed"),
    (3, 17): ("aurora", "HAPPY ST PATRICKS DAY", "LimeGreen"),
    (7, 4): ("comets", "HAPPY 4TH OF JULY", "Red"),
    (10, 31): ("fire", "HAPPY HALLOWEEN", "DarkOrange"),
    (12, 24): ("snow", "MERRY CHRISTMAS", "Red"),
    (12, 25): ("snow", "MERRY CHRISTMAS", "Red"),
    (12, 31): ("party", "HAPPY NEW YEAR", "DarkGoldenRod"),
}
THANKSGIVING = ("fire", "HAPPY THANKSGIVING", "DarkGoldenRod")  # the fourth Thursday of November
OPEN_COLOR = "Lime"
OPENING_S = 30 * 60    # the sign plays at once when the shop opens; held up longer than this, it waits its turn
FORECAST_COLOR = "CornflowerBlue"
FORECAST_AHEAD_H = 12  # how far ahead the forecast line looks for rain or snow
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DUE_AHEAD_S = 2 * 3600  # the next timed thing shows from this long before it
DUE_KINDS = ("pickup", "dropoff", "stop")
NAME_COLS = 36          # a name in the lines: about 9 letters, a word or two, read as it scrolls past
JOB_LINE_S = 3600       # time on the job shows from an hour on it
JOB_RGB = (0xEF, 0xD2, 0x9B)  # marker.SCREEN_RGB, the started markers' pale gold
SHIP_COLOR = "Lime"
BENCH_COLOR = "Turquoise"
BENCH_READY = ("preliminary check", "in progress")  # the shop app's bench_schedule.BENCH_READY; a blank is the first
SHOP_EVERY_S = 120      # the shop app is asked this often (while the words are on)
SHOP_TIMEOUT_S = 10
SHOP_STALE_S = 15 * 60  # what it last said is used this long; past it, those lines go
SHOP_PATHS = {"clock": "/api/clock", "orders": "/api/orders", "schedule": "/api/schedule"}


def holiday(day):
    """(show, greeting, colour) for this date, or None."""
    if day.month == 11 and day.weekday() == 3 and 22 <= day.day <= 28:
        return THANKSGIVING
    return HOLIDAYS.get((day.month, day.day))


def opening_hours(cfg):
    """[clocks.<name>.open] as (from minute, till minute, days as weekday numbers or None for every day, the
    sign's text), or None when it isn't set. hours = "10-6" (a morning start's till at or before it is
    afternoon),
    "10:30-18:00"; days = ["Tue", "Sat"] (empty or left out: every day). ValueError on what it can't read."""
    if not cfg:
        return None
    if not isinstance(cfg, dict):
        raise ValueError("open should be a table with hours (and days)")
    m = re.fullmatch(r"\s*(\d{1,2})(?::(\d\d))?\s*-\s*(\d{1,2})(?::(\d\d))?\s*", str(cfg.get("hours", "")))
    if not m:
        raise ValueError(f"open hours {cfg.get('hours')!r} should be like \"10-6\"")
    start = int(m[1]) * 60 + int(m[2] or 0)
    end = int(m[3]) * 60 + int(m[4] or 0)
    if end <= start and int(m[3]) < 12 and start <= 12 * 60:  # "10-6", "12-5": the till is afternoon
        end += 12 * 60
    if not 0 <= start < end <= 24 * 60:
        raise ValueError(f"open hours {cfg.get('hours')!r} don't make a day")
    days = cfg.get("days") or []
    try:
        numbers = sorted({DAY_NAMES.index(str(d).strip().lower()[:3]) for d in days})
    except ValueError:
        raise ValueError(f"open days {days!r} should be names like \"Tue\"") from None
    sign = ring_ascii("OPEN " + re.sub(r"\s+", "", str(cfg["hours"])).upper())[:TEXT_LEN]
    return start, end, numbers or None, sign


def is_open(hours, now):
    if hours is None:
        return False
    start, end, days, _ = hours
    t = datetime.datetime.fromtimestamp(now)
    return (days is None or t.weekday() in days) and start <= t.hour * 60 + t.minute < end


def ring_ascii(text):
    """Only what the ring font can draw (ringwords.FONT, "~" the heart); the rest as spaces, runs of them as one."""
    return " ".join("".join(c if c in ringwords.FONT or c == "~" else " " for c in text).split())


def hour_name(epoch):
    t = time.localtime(epoch)
    return {0: "MIDNIGHT", 12: "NOON"}.get(t.tm_hour, f"{t.tm_hour % 12}{'AM' if t.tm_hour < 12 else 'PM'}")


def forecast_line(shorts, temps, now):
    """The forecast as one line for the rings, from NWS's hourly short forecasts and temperatures (from this hour
    on): "34F MOSTLY CLOUDY", and "- SNOW AT 3PM" when rain or snow starts within FORECAST_AHEAD_H; or None."""
    if not shorts or not isinstance(shorts[0], str) or not shorts[0].strip():
        return None
    sky = shorts[0].split(" then ")[0].upper()
    temp = temps[0] if temps and isinstance(temps[0], (int, float)) and not isinstance(temps[0], bool) else None
    line = (f"{round(temp)}F " if temp is not None else "") + sky
    if not wet_nws(shorts[0]):
        hour = forecast.hour_start(now)
        for i, short in enumerate(shorts[1:FORECAST_AHEAD_H + 1], 1):
            wet = wet_nws(short) if isinstance(short, str) else None
            if wet:
                line += f" - {wet.upper()} AT {hour_name(hour + i * 3600)}"
                break
    return ring_ascii(line)[:TEXT_LEN] or None


def wet_nws(short):
    """'rain', 'snow' or None for an NWS hourly short forecast ("Light Snow", "Rain Showers Likely"). A
    "Chance" or "Slight Chance" of it doesn't count: it's for what's falling, now (before any "then")."""
    text = str(short or "").lower().split(" then ")[0]
    if text.startswith(("chance", "slight chance", "isolated", "scattered")):
        return None
    if any(w in text for w in SNOW_WORDS):
        return "snow"
    if any(w in text for w in RAIN_WORDS):
        return "rain"
    return None


def wet_wmo(code):
    """'rain', 'snow' or None for a WMO weather code (Open-Meteo's weather_code)."""
    try:
        code = int(code)
    except (TypeError, ValueError):
        return None
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if 51 <= code <= 67 or 80 <= code <= 82 or code >= 95:
        return "rain"
    return None


def pick(turn, shows_on, words, wet=None, round_show=None):
    """What the rings play on the turn-th TURN_S: ("show", name) or ("words",), or None. Shows on even turns
    and the words on odd ones, each every 2 minutes whatever the other has; while it's wet, every other show is
    the weather. round_show (a holiday's) plays in place of the round."""
    if turn % 2:
        return ("words",) if words else None
    if not shows_on:
        return None
    turn //= 2
    if wet:
        if turn % 2 == 0:
            return ("show", wet)
        turn //= 2
    return ("show", round_show or ROUND[turn % len(ROUND)])


def ring_text(top, bottom):
    """The two lines as one line in the firmware's ring font: "<3" is its "~"."""
    return " ".join(w for w in (top, bottom) if w).upper().replace("<3", "~")[:TEXT_LEN]


def text_seconds(text, passes=PASSES):
    """How long the firmware scrolls the words: each letter its width and a dark column, in from the right
    and off the left, passes times; and a second, so the rings never look free while they still play."""
    width = sum((5 if c == "~" else len(ringwords.FONT.get(c.upper(), ringwords.FONT[" "])[0])) + 1 for c in text)
    return (width + WINDOW) * COL_MS * passes / 1000 + 1


def show_bytes(name, seconds=SHOW_S):
    return bytes([6, SHOWS.index(name) + 1, seconds])


def words_bytes(text, rgb, passes=PASSES):
    return bytes([7, passes, *rgb]) + text.encode("ascii", "ignore")[:TEXT_LEN]


def typed_words(source, now):
    """(text, rgb) for the words typed on `source`'s panel while they last, or None."""
    message = getattr(source, "message", None)
    if message is None:
        return None
    message.words(now, None)  # typed words whose minutes are up go
    t = message.typed
    if not t:
        return None
    text = ring_ascii(ring_text(t["top"], t["bottom"]))
    return (text, zclock.rgb(t["top_color"])) if text else None


def short_name(text):
    """A name cut to NAME_COLS (about 9 letters: HARTLEY, OKAFOR), less a dangling - & or : ("Sam - Juno" is SAM);
    "" if nothing's left."""
    words = ringwords.fill(ringwords.plain(text).split(), NAME_COLS)[0].split()
    while words and not words[-1].strip("-&:"):
        words.pop()
    return " ".join(words)


def at_time(epoch):
    """6PM, NOON on the hour; 6:30 otherwise (within 2 hours, which half of the day is plain)."""
    t = time.localtime(epoch)
    return hour_name(epoch) if t.tm_min == 0 else f"{(t.tm_hour - 1) % 12 + 1}:{t.tm_min:02d}"


def due_line(clock, now, events=None):
    """(text, rgb) for the next pickup, drop-off or hard stop due within DUE_AHEAD_S (or up to ringwords.LATE_S
    late, one still to come first), or calendar event starting within it (events, else the clock's: a mirror's
    are its owner's): BOB 6PM; or None."""
    near = []
    for item in clock.unread.items:
        due = item.get("due")
        if (item.get("kind") in DUE_KINDS and isinstance(due, (int, float)) and not isinstance(due, bool)
                and not item.get("done") and -ringwords.LATE_S <= due - now <= DUE_AHEAD_S):
            name = short_name(item.get("name")) or pickups.KINDS[item["kind"]]["label"]
            near.append((due < now, due, name, item["kind"]))
    for event in (getattr(clock, "events", None) if events is None else events) or []:
        try:
            _, start, title, _ = event
        except (TypeError, ValueError):
            continue
        if isinstance(start, (int, float)) and now <= start <= now + DUE_AHEAD_S:
            near.append((False, start, short_name(title) or "EVENT", "calendar"))
    if not near:
        return None
    _, due, name, kind = min(near)
    return ring_ascii(f"{name} {at_time(due)}"), zrings.KINDS[kind][0]


def job_name(label):
    """The shop app's job label as a name: the customer's last name ("Dana A Hartley's Rhodes Mark I" is
    HARTLEY), SHOP for shop time, else JOB."""
    label = str(label or "")
    owner, mark, _ = label.partition("'s ")
    if not mark:
        owner, mark, _ = label.partition("' ")  # "Chris Jones' Fender"
    if mark and owner.split():
        return short_name(owner.split()[-1]) or "JOB"
    return "SHOP" if label.lower().startswith("shop") else "JOB"


def job_line(clock, job, now):
    """(text, rgb) for the time on the job once it's past JOB_LINE_S: the newest running started marker (as ring
    1's how-long), else the shop app's job ({"label", "minutes", "at": when read}); whole hours: 2H HARTLEY."""
    newest = marker.newest(clock.unread.items)
    if newest:
        seconds, name = marker.elapsed(newest, now), short_name(marker.label(newest)) or marker.LABEL
    elif job:
        seconds, name = job["minutes"] * 60 + max(0.0, now - job["at"]), job_name(job["label"])
    else:
        return None
    if seconds < JOB_LINE_S:
        return None
    return f"{int(seconds // 3600)}H {name}", JOB_RGB


def wet_line(values, fetched, now, nws=True):
    """(text, rgb) when rain or snow is falling or coming before midnight: RAIN NOW, SNOW AT 3PM; or None. values:
    NWS's hourly short forecasts (nws), else Open-Meteo's weather codes, from the hour fetched."""
    ahead = forecast.from_hour(values, fetched, now) if values else []
    hour, left = forecast.hour_start(now), 24 - time.localtime(now).tm_hour
    for i, value in enumerate(ahead[:left]):
        wet = (wet_nws if nws else wet_wmo)(value)
        if wet:
            when = "NOW" if i == 0 else f"AT {hour_name(hour + i * 3600)}"
            return f"{wet.upper()} {when}", zclock.rgb(FORECAST_COLOR)
    return None


def ship_line(orders):
    """(text, rgb) for the website orders waiting to ship (/api/orders' counts), or None: 2 TO SHIP."""
    counts = orders.get("counts") if isinstance(orders, dict) else None
    n = counts.get("to_ship") if isinstance(counts, dict) else None
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        return None
    return f"{n} TO SHIP", zclock.rgb(SHIP_COLOR)


def bench_line(schedule):
    """(text, rgb) for the first repair booked on the bench today (/api/schedule) with bench work to do now (not
    waiting on the customer or parts; a finished one leaves the schedule), or None: NEXT HARTLEY."""
    if not isinstance(schedule, dict):
        return None
    for day in schedule.get("days") or []:
        if isinstance(day, dict) and day.get("day") == schedule.get("today"):
            for repair in day.get("repairs") or []:
                ready = isinstance(repair, dict) and " ".join(str(repair.get("status") or "").lower().split()) in BENCH_READY
                words = str(repair.get("customer") or "").split() if ready else []
                name = short_name(words[-1]) if words else ""
                if name:
                    return f"NEXT {name}", zclock.rgb(BENCH_COLOR)
    return None


def why_not(clock, now, cue=False):
    """Why the rings are left alone now, or None. A cue (the sale bell, a nudge) doesn't wait for a message, nor for
    a countdown that's only running, but does for one ringing."""
    if not (clock.ready and clock.connected):
        return "not linked"
    if clock.in_quiet_hours(now):
        return "quiet hours"
    if getattr(clock, "power", None) == "battery":  # the battery's for the time and the alert
        return "on battery"
    if clock.ring_unknown or (clock.ring and clock.ring[0] > now - RANG_S and not (cue and clock.ring[0] > now)):
        return "a countdown"
    if not cue and any(entry[0] != "gtd" and not str(entry[0]).startswith(("claude:", deliveries.ID_PREFIX))
                       for entry in clock.shown.values()):
        return "a message"
    if not TOP_OF_HOUR_S <= now % 3600 <= 3600 - BEFORE_HOUR_S:  # local hours start on the UTC hour here
        return "the top of the hour"
    return None


class Rings:
    """What one clock's rings play, turn by turn."""

    def __init__(self, clock, weather=None, hours=None):
        self.clock = clock
        self.hours = hours                   # opening_hours(): the open sign's
        self.was_open = None                 # at the last look (None: not looked yet)
        self.open_pending = False            # the shop just opened: the sign plays next
        self.opened_at = 0.0                 # when it was seen opening
        self.words_turn = 0                  # which of the words in turn is next
        self.temps = []                      # NWS's hourly temperatures, beside self.values
        self.source = clock.owner or clock   # whose switches and words
        self.weather_cfg = weather if isinstance(weather, dict) and "latitude" in weather and "longitude" in weather else None
        if weather and self.weather_cfg is None:
            log.warning("%s: the [forecast] section needs latitude and longitude: no rain or snow shows", clock.name)
        self.nws = (self.weather_cfg or {}).get("source", "nws") != "open-meteo"
        self.values, self.fetched, self.next_fetch = [], 0.0, 0.0
        self.wet_was, self.failed = None, None
        self.last_turn = None
        self.busy_at = 0.0                   # monotonic time the clock was last seen busy
        self.nudged = set()                  # (marker id, seconds) of the nudges already cued
        self.first_seen = {}                 # marker id -> when this run first saw it running
        self.shop = {}                       # SHOP_PATHS key -> (the shop app's JSON, when it was read)
        self.shop_next, self.shop_failed = 0.0, None

    def switches(self):
        screens = getattr(self.source, "screens", None)
        if screens is None:
            return False, False
        return bool(screens.on("screensaver")), bool(screens.on("words"))

    def switch(self, name):
        screens = getattr(self.source, "screens", None)
        return bool(screens is not None and screens.on(name))

    def wanted_weather(self):
        shows_on, words_on = self.switches()
        return shows_on or words_on  # the words say when rain or snow is coming

    def open_sign(self, now, words_on=True):
        """(text, rgb) while the shop is open, else None; notes the shop opening (open_pending), when the words
        are on."""
        open_now = is_open(self.hours, now)
        if open_now and self.was_open is False and words_on:
            self.open_pending, self.opened_at = True, now
        if not (open_now and words_on) or now - self.opened_at > OPENING_S:
            self.open_pending = False
        self.was_open = open_now
        return (self.hours[3], zclock.rgb(OPEN_COLOR)) if open_now else None

    def shop_said(self, key, now):
        """What the shop app last said at SHOP_PATHS[key], if read within SHOP_STALE_S; else None."""
        data, at = self.shop.get(key, (None, 0.0))
        return data if now - at < SHOP_STALE_S else None

    def shop_job(self, now):
        """The shop app's clocked-in job as {"label", "minutes", "at"}, or None."""
        data = self.shop_said("clock", now)
        job = data.get("job") if isinstance(data, dict) and data.get("clocked_in") else None
        minutes = job.get("minutes") if isinstance(job, dict) else None
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
            return None
        return {"label": job.get("label"), "minutes": minutes, "at": self.shop["clock"][1]}

    def words_in_turn(self, now, words_on):
        """The words that take turns now, all with the Words switch on: typed words alone while they last; else
        the lines that fit the moment (the next timed thing, time on the job, rain or snow, orders to ship, the next
        repair on the bench with no job running), a holiday's greeting (with the Animation switch on too) and the
        forecast (with the Forecast switch on too). The open sign plays only at opening (step)."""
        self.open_sign(now, words_on)
        if not words_on:
            return []
        typed = typed_words(self.source, now)
        if typed:
            return [typed]
        job = self.shop_job(now)
        said = [due_line(self.clock, now, getattr(self.source, "events", None)), job_line(self.clock, job, now)]
        full_forecast = self.switch("forecast") and self.nws and self.values
        if not full_forecast:  # the full line says when rain or snow comes already
            said.append(wet_line(self.values, self.fetched, now, self.nws))
        said.append(ship_line(self.shop_said("orders", now)))
        if not job and not marker.newest(self.clock.unread.items):
            said.append(bench_line(self.shop_said("schedule", now)))
        day = holiday(datetime.date.fromtimestamp(now)) if self.switch("animation") else None
        if day:
            said.append((ring_ascii(ring_text(day[1], "")), zclock.rgb(day[2])))
        if full_forecast:
            ahead = forecast.from_hour(self.values, self.fetched, now)
            line = forecast_line(ahead, forecast.from_hour(self.temps, self.fetched, now), now)
            said.append((line, zclock.rgb(FORECAST_COLOR)) if line else None)
        return [s for s in said if s]

    def todo_show(self, now):
        """The show that fits the GTD item on the matrix now (todo.show_for: its project, keywords, urgency), or None
        when none is on it or config.toml's [todo] has nothing for it."""
        clock = self.clock
        item = clock.gtd_current(now) if getattr(clock, "gtd", False) else None
        if item is None or clock.is_hidden(clock.gtd_item(now)):
            return None
        show = todo.show_for(item, todo.today_of(now), getattr(clock, "todo_cfg", None))
        return show if show in ROUND else None

    async def fetch_shop(self, http, now):
        """Read the shop app's clock, orders and schedule every SHOP_EVERY_S, if the clock has one ([shop_app] url).
        One it can't reach isn't asked the rest this time round. watch runs it beside the steps, never holding them."""
        url = getattr(self.clock, "shop_url", None) or getattr(self.source, "shop_url", None)
        if not url or now < self.shop_next:
            return
        self.shop_next = now + SHOP_EVERY_S
        failed = None
        for key, path in SHOP_PATHS.items():
            try:
                async with http.get(url.rstrip("/") + path, timeout=aiohttp.ClientTimeout(total=SHOP_TIMEOUT_S)) as r:
                    data = await r.json(content_type=None) if r.status == 200 else None
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                failed = f"unreachable: {str(e) or type(e).__name__}"
                break
            except ValueError:
                data = None
            except Exception as e:  # a bad url in config.toml...: logged, and the words go on without it
                failed = f"{type(e).__name__}: {e}"
                break
            if isinstance(data, dict):
                self.shop[key] = (data, now)
            else:
                failed = failed or f"{path} gave nothing to read"
        if failed and failed != self.shop_failed:
            log.warning("%s: the shop app for the ring words: %s", self.clock.name, failed)
        elif self.shop_failed and not failed:
            log.info("%s: the shop app answers the ring words again", self.clock.name)
        self.shop_failed = failed

    def wet(self, now):
        ahead = forecast.from_hour(self.values, self.fetched, now) if self.values else []
        wet = (wet_nws if self.nws else wet_wmo)(ahead[0]) if ahead else None
        if wet != self.wet_was:
            log.info("%s: %s", self.clock.name, f"{wet} outside: {wet} joins the light shows" if wet else "dry outside")
            self.wet_was = wet
        return wet

    async def fetch_weather(self, http, now):
        if self.weather_cfg is None or now < self.next_fetch:
            return
        try:
            temps = []
            if self.nws:
                periods = await forecast.nws_periods(http, self.weather_cfg)
                got = [p.get("shortForecast") or "" for p in periods]
                temps = [p.get("temperature") for p in periods]
            else:
                got = await forecast.open_meteo_hours(http, self.weather_cfg, "weather_code")
            if not got:
                raise ValueError("no hourly forecast")
            self.values, self.temps, self.fetched, self.next_fetch = got, temps, now, now + WEATHER_EVERY_S
            self.failed = None
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as e:
            self.next_fetch = now + 5 * 60  # meanwhile the last forecast, if any
            why = str(e) or type(e).__name__
            if why != self.failed:
                log.warning("%s: weather for the light shows: %s", self.clock.name, why)
            self.failed = why

    def watch_focus(self, now):
        """Cue the hyperfocus nudges (NUDGES) on the newest running started marker as it passes 1 and 2 hours: only
        one this run saw running before that time, so a glanced restart doesn't play one again, and a marker started
        "an hour ago" doesn't nudge at once."""
        running = [i for i in self.clock.unread.items if marker.running(i)]
        for item in running:
            self.first_seen.setdefault(item.get("id"), now)
        newest = marker.newest(running)
        if not newest:
            return
        for after, word, rgb in NUDGES:
            key = (newest.get("id"), after)
            due = newest["start"] + after
            if now >= due and key not in self.nudged:
                self.nudged.add(key)
                if self.first_seen[newest.get("id")] < due and now - due <= NUDGE_LATE_S:
                    self.clock.cue(f"{word.lower()} at {after // 3600} h", [("show", "aurora"), ("words", (word, rgb))], now)

    async def play_cue(self, now, mono):
        """The next step of the oldest cue, if the clock can take one now; what was played, or None."""
        cues = self.clock.cues
        cues[:] = [c for c in cues if c["until"] > now and c["steps"]]
        if not cues or why_not(self.clock, now, cue=True) or mono < self.clock.rings_until:
            return None
        cue = cues[0]
        kind, what = cue["steps"][0]
        if kind == "show":
            data, seconds, name = show_bytes(what), SHOW_S, what
        else:
            data, seconds, name = words_bytes(*what), text_seconds(what[0]), what[0]
        await self.clock._write(zclock.MSG_CHR, data)
        cue["steps"].pop(0)  # only once it's on the clock: a write that failed is tried again next look
        self.clock.rings_until = mono + seconds
        self.clock.rings_playing = (name, now + seconds)
        log.info("%s: rings: %s (%s)", self.clock.name, name, cue["why"])
        return ("cue", name)

    async def step(self, now):
        """Play a cue's next step, or this turn's show or words if it's their turn and the clock is free; what was
        played, or None."""
        turn, mono = int(now // TURN_S), time.monotonic()
        self.watch_focus(now)
        played = await self.play_cue(now, mono)
        if played:
            return played
        shows_on, words_on = self.switches()
        said = self.words_in_turn(now, words_on)
        why = why_not(self.clock, now)
        self.clock.rings_paused = why if (shows_on or said) else "switched off"  # for the panel
        if turn == self.last_turn and not self.open_pending:
            return None
        if why:
            self.busy_at = mono
            return None
        if mono < max(self.clock.rings_until, self.busy_at) + GAP_S:
            return None
        if self.open_pending:  # the shop just opened: its sign now, whatever turn it is
            what, words = ("words",), (self.hours[3], zclock.rgb(OPEN_COLOR))
            self.open_pending = False
        else:
            day = holiday(datetime.date.fromtimestamp(now)) if self.switch("animation") else None
            what = pick(turn, shows_on, bool(said), self.wet(now) if shows_on else None, day and day[0])
            if what and what[0] == "show" and what[1] in ROUND and not day:  # the plain round's slot, not the weather's or a holiday's
                what = ("show", self.todo_show(now) or what[1])
            words = said[self.words_turn % len(said)] if what == ("words",) else None
            if words:
                self.words_turn += 1
        self.last_turn = turn
        if what is None:
            return None
        if what[0] == "show":
            data, seconds = show_bytes(what[1]), SHOW_S
        else:
            data, seconds = words_bytes(*words), text_seconds(words[0])
        await self.clock._write(zclock.MSG_CHR, data)
        self.clock.rings_until = mono + seconds
        self.clock.rings_playing = (what[1] if what[0] == "show" else words[0], now + seconds)
        log.debug("%s: rings: %s", self.clock.name, what[1] if what[0] == "show" else words[0])
        return what


async def watch(clock, weather=None, open_cfg=None):
    """Keep the rings going on a clock on our firmware; weather is a [forecast] section (its place), open_cfg
    the clock's [open] (its open sign's hours)."""
    try:
        hours = opening_hours(open_cfg)
    except ValueError as e:
        log.warning("%s: %s: no open sign", clock.name, e)
        hours = None
    rings = Rings(clock, weather, hours)
    failed = None
    shop = None  # the shop app's read, beside the steps: a slow shop app can't hold up a cue
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
        try:
            while True:
                await asyncio.sleep(LOOK_S)
                now = time.time()
                if rings.wanted_weather():
                    await rings.fetch_weather(http, now)
                if rings.switches()[1] and (shop is None or shop.done()):
                    shop = asyncio.create_task(rings.fetch_shop(http, now))
                try:
                    await rings.step(now)
                    failed = None
                except ConnectionError:
                    pass
                except Exception as e:  # an app older than 0.9.0 refuses the shows
                    why = str(e) or type(e).__name__
                    if why != failed:
                        log.warning("%s: light show not played: %s", clock.name, why)
                    failed = why
        finally:
            if shop is not None:
                shop.cancel()  # before its session closes
