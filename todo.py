"""The GTD item on the matrix, and what the rings make of it.

Three things hang off the item that is on the matrix now (zclock.ZClock.gtd_current, the same turn formula as the
message): its message colour follows its project; zshows plays a light show that fits it in the show slot; and on
firmware 0.20 zrings paints the outer ring under the agenda in the project's colour, in a mode that says how urgent
it is. The project names and their colours, shows and keywords are Greg's own and live in config.toml
([clocks.<name>.todo], see config.example.toml), never here: with no table the item keeps GTD_COLOR, the show round
is the plain one, and the ring shows urgency alone in that colour.

[clocks.shop.todo]
colors = { Repairs = "DarkOrange", Business = "Indigo" }     # project -> a stock colour name (zclock.COLORS)
shows = { Repairs = "fire", Business = "ripple" }            # project -> one of zshows.ROUND
keywords = { comets = ["ship", "pickup"], ripple = ["pay"] } # show -> words in the title or a `where` tag, before the project
overdue_color = "MediumVioletRed"                            # optional; the ring's warning, not red
urgent_show = "fire"                                         # the show for an overdue or 1-Now item; "" for none
urgent_when = ["overdue", "1-now"]                           # which of the two count (1-Now is common: "overdue" alone)
dim = 0.33                                                   # the ring's strength against full (the agenda stays brighter)
"""
import datetime
import logging
import re

log = logging.getLogger("glance.todo")

KEEP = ("id", "title", "what", "when_tag", "on_day", "where", "note")  # what of a GTD item the clock keeps
STEP_RE = re.compile(r"\bstep\s+(\d+)\s+of\s+(\d+)", re.I)
OVERDUE_COLOR = "MediumVioletRed"  # a warning that isn't the seconds dot's red or an agenda kind's colour
URGENT_SHOW = "fire"
URGENT_WHEN = ("overdue", "1-now")  # what makes an item urgent for the show
DIM = 0.33
TODO_RING = 0
UNDER = 0x80                       # added to the mode: the paint goes under the ring's own job (0.20)
STEADY, BREATHING, PULSING, MOVING = 1, 2, 3, 4
TAIL = 14                          # the moving mode: a bright head and this many fading lights behind it
BASE = 0.3                         # ... on a ring kept this strong, so the project's colour still reads


def entry(item):
    """The part of a GTD today item the clock keeps."""
    out = {k: item.get(k) for k in KEEP}
    for key in ("what", "where"):
        out[key] = [str(t) for t in out[key]] if isinstance(out[key], list) else []
    for key in ("title", "when_tag", "on_day", "note", "id"):
        out[key] = out[key] if isinstance(out[key], str) else ""
    return out


def settings(cfg):
    """A clock's [todo] table, or {} if it isn't one."""
    return cfg if isinstance(cfg, dict) else {}


def _lower(table):
    return {str(k).lower(): v for k, v in table.items()} if isinstance(table, dict) else {}


def known(name):
    """Whether a stock colour name is one the clock draws (zclock.COLORS)."""
    import zclock  # at call time: zclock imports this module
    return str(name).lower() in zclock.COLORS


def project_of(item, cfg):
    """The item's project: its first `what` tag that config.toml has a colour or a show for, else its first tag."""
    cfg = settings(cfg)
    names = {*_lower(cfg.get("colors")), *_lower(cfg.get("shows"))}
    tags = item.get("what") or []
    return next((t for t in tags if t.lower() in names), tags[0] if tags else None)


def color_name(item, cfg, default):
    """The message colour (a stock colour name) for the item's project."""
    cfg = settings(cfg)
    name = _lower(cfg.get("colors")).get((project_of(item, cfg) or "").lower())
    return name if name and known(name) else default


def urgency(item, today):
    """"overdue" (its day has passed), "now" (1-Now, or its day is today), "going" (a step K of N note: under
    way), else "calm"."""
    day = item.get("on_day") or ""
    if day and day < today.isoformat():
        return "overdue"
    if (item.get("when_tag") or "").startswith("1-") or day == today.isoformat():
        return "now"
    if STEP_RE.search(item.get("note") or ""):
        return "going"
    return "calm"


def show_for(item, today, cfg):
    """One of the show round for the item, or None (then the round's own pick plays): an overdue or 1-Now item's
    urgent show; else the show whose keywords are in the title or the project's show."""
    cfg = settings(cfg)
    urgent = cfg.get("urgent_show", URGENT_SHOW)
    when = cfg.get("urgent_when", URGENT_WHEN)
    when = [str(w).lower() for w in when] if isinstance(when, (list, tuple)) else list(URGENT_WHEN)
    if urgent and (("overdue" in when and urgency(item, today) == "overdue") or
                   ("1-now" in when and (item.get("when_tag") or "").lower().startswith("1-"))):
        return str(urgent).lower()
    text = " ".join([item.get("title") or "", *(item.get("where") or [])]).lower()  # "Errands" counts as a word
    for show, words in _lower(cfg.get("keywords")).items():
        if isinstance(words, (list, tuple)) and any(str(w).lower() in text for w in words):
            return str(show).lower()
    show = _lower(cfg.get("shows")).get((project_of(item, cfg) or "").lower())
    return show.lower() if isinstance(show, str) else None


def ring_look(item, today, cfg):
    """(mode, base colour RGB at full strength) for the to-do ring, or None for nothing to paint. Overdue is the
    warning colour pulsing; else the project's colour, breathing when calm, pulsing when due or 1-Now, moving
    when under way."""
    import zclock
    cfg = settings(cfg)
    state = urgency(item, today)
    if state == "overdue":
        name = cfg.get("overdue_color", OVERDUE_COLOR)
        name = name if known(name) else OVERDUE_COLOR
        return PULSING, zclock.rgb(name)
    name = color_name(item, cfg, None)
    rgb = zclock.rgb(name) if name else zclock.rgb(zclock.GTD_COLOR)
    return {"calm": BREATHING, "now": PULSING, "going": MOVING}[state], rgb


def ring_leds(mode, rgb, dim=DIM):
    """The 48 colours to paint: the colour at dim strength all round; for the moving mode a bright head with a tail
    fading behind it (the firmware turns them once round a minute) over a ring kept at BASE of that."""
    scale = lambda k: tuple(int(round(c * dim * k)) for c in rgb)  # noqa: E731
    if mode != MOVING:
        return [scale(1)] * 48
    # the firmware turns the paint towards higher lights, so the tail trails behind the head at light 0 (47, 46 ...)
    return [scale(max(BASE, 1 - ((48 - i) % 48) / TAIL)) for i in range(48)]


def ring_paint(item, today, cfg):
    """(mode, 48 colours) to paint on the to-do ring for the item, from config.toml's [todo]."""
    cfg = settings(cfg)
    dim = cfg.get("dim", DIM)
    dim = dim if isinstance(dim, (int, float)) and not isinstance(dim, bool) and 0 < dim <= 1 else DIM
    mode, rgb = ring_look(item, today, cfg)
    return mode, ring_leds(mode, rgb, dim)


def today_of(now):
    return datetime.date.fromtimestamp(now)
