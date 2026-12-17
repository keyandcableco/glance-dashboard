"""Packages coming to the shop, from the carrier's emails in the inbox mailwatch reads ([clocks.<name>.mail]
deliveries = true; Greg, 2026-12-16: "Shop inbox, UPS first"). A clock on our firmware only.

UPS emails each package's tracking number with what's new: shipped or cleared customs (often with an estimated window,
"between 11:45 AM - 2:45 PM"), "Scheduled Delivery Date: Friday, 11/27/2026", arriving tomorrow, arriving today, and
delivered. Once its day is known a package is an unread item of kind "delivery": on the clock from midnight of that day
(zclock's WAIT_KINDS) as "UPS 11:45-2:45" (or "UPS PACKAGE" with no window), and with a window, on the agenda ring
that day too (zrings). Delivered, it says "UPS DELIVERED" in green until a press clears it; the day over, an undelivered
one goes (a new email brings it back). No sounds, and its message doesn't hold back the light shows (zshows): a package
isn't urgent. A "delivered" email for a package never given a day shows nothing (it may be one the shop sent). On
firmware 0.19 its message and agenda entry carry the truck.
"""
import datetime
import email.header
import email.utils
import html
import logging
import re
import time

log = logging.getLogger("glanced.deliveries")

KIND = SOURCE = "delivery"
ID_PREFIX = "delivery:"  # an item's id: the prefix and its tracking number (zshows lets its message be)
COLOR, DONE_COLOR = "DarkOrange", "LimeGreen"
TRACKING = re.compile(r"\b1Z[0-9A-Z]{16}\b")
WINDOW = re.compile(r"between\s+(\d{1,2}):(\d{2})\s*([AP]M)\s*-\s*(\d{1,2}):(\d{2})\s*([AP]M)", re.I)
SCHEDULED = re.compile(r"Scheduled Delivery Date:\s*\w+,\s*(\d{1,2})/(\d{1,2})/(\d{4})")


def decode(value):
    try:
        return str(email.header.make_header(email.header.decode_header(value or "")))
    except Exception:
        return value or ""


def body_text(msg):
    """The email's words: its plain text, else its HTML with the tags taken out."""
    plain, rich = [], []
    for part in msg.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        raw = part.get_payload(decode=True) or b""
        words = raw.decode(part.get_content_charset() or "utf-8", "replace")
        (plain if kind == "text/plain" else rich).append(words)
    if plain:
        return "\n".join(plain)
    return html.unescape(re.sub(r"<[^>]+>", "\n", "\n".join(rich)))


def clock_minutes(h, m, half):
    return (int(h) % 12 + (12 if half.upper() == "PM" else 0)) * 60 + int(m)


def read(msg):
    """What a UPS email says: {tracking, state ("delivered", "day" or "window"), day (a date or None), window
    ((start, end) minutes of the day, or None)}; None for any other email."""
    address = email.utils.parseaddr(decode(msg["From"]))[1].lower()
    if not re.search(r"(^|[@.])ups\.com$", address):
        return None
    subject = " ".join(decode(msg["Subject"]).split())
    text = " ".join(body_text(msg).split())
    found = TRACKING.search(subject) or TRACKING.search(text)
    if not found:
        return None
    try:
        sent = email.utils.parsedate_to_datetime(msg["Date"]).astimezone().date()
    except (TypeError, ValueError):
        sent = datetime.date.today()
    w = WINDOW.search(text)
    window = (clock_minutes(*w.groups()[:3]), clock_minutes(*w.groups()[3:])) if w else None
    if window and window[1] <= window[0]:  # past midnight, or misread: no window rather than a wrong one
        window = None
    if re.search(r"package (was |has been )?delivered", subject, re.I) or \
            re.search(r"\b(was|has been) delivered\b", text, re.I):
        return {"tracking": found[0], "state": "delivered", "day": sent, "window": None}
    day = None
    if re.search(r"arriving today|coming today|out for delivery", f"{subject} {text}", re.I):
        day = sent
    elif re.search(r"arriving tomorrow|delivery tomorrow", f"{subject} {text}", re.I):
        day = sent + datetime.timedelta(days=1)
    elif s := SCHEDULED.search(text):
        try:
            day = datetime.date(int(s[3]), int(s[1]), int(s[2]))
        except ValueError:
            day = None
    return {"tracking": found[0], "state": "day" if day else "window", "day": day, "window": window}


def hhmm(minutes):
    h, m = divmod(minutes, 60)
    return f"{h % 12 or 12}:{m:02d}"


def words(window):
    return f"UPS {hhmm(window[0])}-{hhmm(window[1])}" if window else "UPS PACKAGE"


def midnight(day):
    return datetime.datetime.combine(day, datetime.time()).timestamp()


def note(clock, info):
    """Put what an email said on the clock's unread list. True if anything changed."""
    items = clock.unread.items
    item = next((i for i in items if i.get("kind") == KIND and i.get("tracking") == info["tracking"]), None)
    if info["state"] == "delivered":
        if item is None or item.get("delivered"):
            return False
        item.update(delivered=True, text="UPS DELIVERED", color=DONE_COLOR, due=min(item["due"], time.time()))
    elif item is None:
        if info["state"] != "day":
            return False  # no day yet: the email that gives one brings it
        item = clock.unread.add({"text": words(info["window"]), "color": COLOR}, SOURCE)
        item.update(id=ID_PREFIX + info["tracking"], kind=KIND, tracking=info["tracking"], day=info["day"].isoformat(),
                    due=midnight(info["day"]),
                    window=list(info["window"]) if info["window"] else None)
    else:
        if item.get("delivered"):
            return False
        if info["day"]:
            if info["day"].isoformat() != item.get("day") and not info["window"]:
                item["window"] = None  # moved to another day: the old window no longer holds
            item.update(day=info["day"].isoformat(), due=midnight(info["day"]))
        if info["window"]:
            item["window"] = list(info["window"])
        item["text"] = words(item.get("window"))
    clock.unread._save()
    log.info("%s: delivery %s: %s on %s", clock.name, info["tracking"][-4:], item["text"], item["day"])
    return True


def expire(clock, today=None):
    """Packages whose day is over leave the list (one not delivered comes back with the carrier's next email). True
    if any went."""
    today = (today or datetime.date.today()).isoformat()
    gone = [i for i in clock.unread.items if i.get("kind") == KIND and str(i.get("day", "")) < today]
    if not gone:
        return False
    clock.unread.items[:] = [i for i in clock.unread.items if i not in gone]
    clock.unread._save()
    return True


def agenda_window(item, now):
    """A package's window as (start epoch, end epoch) when its day is today, or None (another day, none given, or
    delivered)."""
    if item.get("kind") != KIND or item.get("delivered") or not item.get("window"):
        return None
    try:
        day = datetime.date.fromisoformat(item["day"])
    except (KeyError, TypeError, ValueError):
        return None
    if day != datetime.date.fromtimestamp(now):
        return None
    start, end = item["window"]
    return midnight(day) + start * 60, midnight(day) + end * 60
