"""Light shows and words round the rings on a clock on our own firmware (app 0.9.0+, firmware/zephyr
shows.c): stock's Screensaver and Words screens, done the firmware's way.

Every TURN_S something goes on the rings: one of the firmware's light shows for SHOW_S, or the words the
Words screen says (ringwords: what was typed on the panel, else a pickup or hard stop due within the hour,
else the words source's) scrolling across the top half of the rings PASSES times; with both on they take
turns. A mirror follows the panel's Screensaver and Words switches of the clock it shows; a clock of its
own, its own. The shows go round rainbow, fire, party, aurora, comets and ripple. Rain and snow play
only while it rains or snows where the [forecast] section says (NWS's hourly short forecast, or
Open-Meteo's weather code, read every WEATHER_EVERY_S while the screensaver is on): then every other show.

The rings are left alone while the clock has more to say: a message other than the GTD item or one of
Claude's questions, which can wait for hours (a check-in, a pickup, a passing alert...), a countdown on its timer (or one that rang within RANG_S), its quiet
hours, and round the top of the hour (the firmware's own little show). Once the clock is free again they
wait GAP_S before playing. A message or a countdown that comes while the rings play stops them
(zclock.ZClock.stop_rings), so its breathing ring or its arc shows at once.
"""
import asyncio
import logging
import time

import aiohttp

import forecast
import ringwords
import zclock

log = logging.getLogger("glanced.zshows")

TURN_S = 120
SHOW_S = 20
PASSES = 2
GAP_S = 20             # at least this long between one thing on the rings, or a busy clock, and the next
RANG_S = 10 * 60
TOP_OF_HOUR_S = 10     # the firmware's own show plays the first 4 s of the hour, 8:00 to 21:00:
BEFORE_HOUR_S = 75     # nothing starts so late that it runs into it (the longest words take about 65 s)
LOOK_S = 5
WEATHER_EVERY_S = 30 * 60
TEXT_LEN = 64          # shows.c keeps this many letters
COL_MS, WINDOW = 110, 25  # shows.c: the words move a column every 110 ms through 25 across the top half
SHOWS = ("rainbow", "fire", "rain", "snow", "party", "aurora", "comets", "ripple")  # the firmware's 1..8
ROUND = ("rainbow", "fire", "party", "aurora", "comets", "ripple")
SNOW_WORDS = ("snow", "flurr", "sleet", "ice pellets", "wintry")
RAIN_WORDS = ("rain", "shower", "drizzle", "thunder", "storm")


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


def pick(turn, shows_on, words, wet=None):
    """What the rings play on the turn-th TURN_S: ("show", name) or ("words",), or None. With both on, shows
    on even turns and the words on odd ones; while it's wet, every other show is the weather."""
    if shows_on and words:
        if turn % 2:
            return ("words",)
        turn //= 2
    elif words:
        return ("words",)
    elif not shows_on:
        return None
    if wet:
        if turn % 2 == 0:
            return ("show", wet)
        turn //= 2
    return ("show", ROUND[turn % len(ROUND)])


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


def words_of(source, now):
    """(text, rgb) the Words screen says now on `source` (a stock clock, or this one), or None."""
    message = getattr(source, "message", None)
    if message is None:
        return None
    said = message.words(now, ringwords.soon(source, now))
    if not said:
        return None
    text = ring_text(said[0], said[1])
    return (text, zclock.rgb(said[2])) if text.strip() else None


def why_not(clock, now):
    """Why the rings are left alone now, or None."""
    if not (clock.ready and clock.connected):
        return "not linked"
    if clock.in_quiet_hours(now):
        return "quiet hours"
    if getattr(clock, "power", None) == "battery":  # the battery's for the time and the alert
        return "on battery"
    if clock.ring_unknown or (clock.ring and clock.ring[0] > now - RANG_S):
        return "a countdown"
    if any(entry[0] != "gtd" and not str(entry[0]).startswith("claude:") for entry in clock.shown.values()):
        return "a message"
    if not TOP_OF_HOUR_S <= now % 3600 <= 3600 - BEFORE_HOUR_S:  # local hours start on the UTC hour here
        return "the top of the hour"
    return None


class Rings:
    """What one clock's rings play, turn by turn."""

    def __init__(self, clock, weather=None):
        self.clock = clock
        self.source = clock.owner or clock   # whose switches and words
        self.weather_cfg = weather if isinstance(weather, dict) and "latitude" in weather and "longitude" in weather else None
        if weather and self.weather_cfg is None:
            log.warning("%s: the [forecast] section needs latitude and longitude: no rain or snow shows", clock.name)
        self.nws = (self.weather_cfg or {}).get("source", "nws") != "open-meteo"
        self.values, self.fetched, self.next_fetch = [], 0.0, 0.0
        self.wet_was, self.failed = None, None
        self.last_turn = None
        self.busy_at = 0.0                   # monotonic time the clock was last seen busy

    def switches(self):
        screens = getattr(self.source, "screens", None)
        if screens is None:
            return False, False
        return bool(screens.on("screensaver")), bool(screens.on("words"))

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
            if self.nws:
                got = await forecast.nws_hours(http, self.weather_cfg, "shortForecast")
            else:
                got = await forecast.open_meteo_hours(http, self.weather_cfg, "weather_code")
            if not got:
                raise ValueError("no hourly forecast")
            self.values, self.fetched, self.next_fetch = got, now, now + WEATHER_EVERY_S
            self.failed = None
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as e:
            self.next_fetch = now + 5 * 60  # meanwhile the last forecast, if any
            why = str(e) or type(e).__name__
            if why != self.failed:
                log.warning("%s: weather for the light shows: %s", self.clock.name, why)
            self.failed = why

    async def step(self, now):
        """Play this turn's show or words if it's their turn and the clock is free; what was played, or None."""
        turn, mono = int(now // TURN_S), time.monotonic()
        if turn == self.last_turn:
            return None
        if why_not(self.clock, now):
            self.busy_at = mono
            return None
        if mono < max(self.clock.rings_until, self.busy_at) + GAP_S:
            return None
        shows_on, words_on = self.switches()
        words = words_of(self.source, now) if words_on else None
        what = pick(turn, shows_on, words, self.wet(now) if shows_on else None)
        self.last_turn = turn
        if what is None:
            return None
        if what[0] == "show":
            data, seconds = show_bytes(what[1]), SHOW_S
        else:
            data, seconds = words_bytes(*words), text_seconds(words[0])
        await self.clock._write(zclock.MSG_CHR, data)
        self.clock.rings_until = mono + seconds
        log.debug("%s: rings: %s", self.clock.name, what[1] if what[0] == "show" else words[0])
        return what


async def watch(clock, weather=None):
    """Keep the rings going on a clock on our firmware; weather is a [forecast] section (its place)."""
    rings = Rings(clock, weather)
    failed = None
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
        while True:
            await asyncio.sleep(LOOK_S)
            now = time.time()
            if rings.switches()[0]:
                await rings.fetch_weather(http, now)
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
