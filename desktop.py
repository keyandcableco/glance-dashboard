"""Laptop pop-ups: what comes to a clock also pops up on this computer's desktop, with buttons, so one click
takes it off the clock or does what it asks (Greg, 2026-11-29: "I want an on-screen notifier for when something
pops up on the Glance so I can dismiss it or act on it with a button-click on my laptop").

Each unread item that alerts gets one desktop notification (org.freedesktop.Notifications on the session bus;
xfce4-notifyd here), kept up until it's clicked: a pickup's 10-minute warning and then its NOW update the same
pop-up. Its buttons do what the panel's do (glanced.make_app's act):

    pickup               Picked up, once it's due (cleared before its time, it's cancelled in the shop app)
    drop-off             Arrived
    check-in (meds)      Took it, Skip
    timer, staged timer  Cancel, then Done once it rang
    hard stop            Cancel, then Done once it's due
    calendar event       Dismiss (its next warning still comes)
    mail, follow-up      Dismiss
    started marker       Done (logged, as the panel's Done)
    nudge                Snooze 1 h, Off today

Dismiss, Done, Picked up and Cancel take the item off the clock's unread list, as the panel's Clear does, so the replay
and its place on the status ring stop. The pop-up's own close (its x, or a click on it) only closes it on the
laptop. A button's answer (what the panel would say) shows for a few seconds after. A pop-up closes by itself
when its item leaves the clock some other way (voice, the panel, a timer clearing itself, a check-in done on
another clock) or gets a new time; a nudge's after NUDGE_MINUTES.

Nothing pops up for the replays, for answers to what was just said or done (a timer or pickup just set, NOTED,
CLEARED, DONE), for texts (the browser's own pop-up is already there, and reading it clears the clock:
textwatch.py) or for Claude sessions' alerts (the Claude app has its own). A marker started on the clock pops
up, so its Done is a click away. An item that alerts while there's no notification server (a bridge started at
boot, before the login) pops up once one comes, if it's still on its clock.

The pop-ups go out as APP, which textwatch.py never takes for a text, and textwatch skips our ids (ours()), so
none can come back as one. Their ids are kept in desktop.json with the notification server's run (this boot,
its bus name, its pid), so after a bridge restart the pop-ups still up keep working, or close if their item has
gone. Ids from another server run (a new login, a restarted server, the next boot, where the bus names start
over) are never used: by then they can belong to another program's pop-ups. Off with [desktop] popups = false
in config.toml. Without a desktop (a Pi) nothing pops up, and the bus isn't asked to start a notification
server (NO_AUTOSTART).

A clock with no link for LINK_WARN_MINUTES gets a pop-up of its own (watch_link), up until the link is back, when
it closes and a short "back" note shows. Why (Greg, 2026-12-07): the shop clock hung and dropped at 00:28, and
nothing said so until he saw it dark at 5:30; its only sign was the panel's "Clock not connected".
"""
import asyncio
import contextlib
import html
import json
import logging
import re
import time
from pathlib import Path

from dbus_fast import Message, MessageFlag, MessageType, Variant
from dbus_fast.aio import MessageBus

import marker
import pickups
import unread

HERE = Path(__file__).parent
STATE = HERE / "desktop.json"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")  # new at every boot
APP = "Glance Clock"  # the app name on every pop-up; textwatch.APPS mustn't match it (tests)
ICON = "alarm-clock"
SERVER = "org.freedesktop.Notifications"  # its bus name, object path (with / for .) and interface
PATH = "/org/freedesktop/Notifications"
DBUS = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
SYNC_S = 2  # how often the pop-ups are checked against the clocks' lists
CALL_S = 5  # a bus call not answered in this long fails: a hung server mustn't stall the pop-ups
RETRY_S = 60  # no session bus yet (a bridge started at boot), or it went away
ANSWER_MS = 6000  # how long a button's answer shows
NUDGE_MINUTES = 30  # a nudge's pop-up closes by itself after this
KEEP_IDS = 500  # our newest ids, for ours()
MAX_MISSED = 100  # items that alerted with no server there, put up when one comes
DISMISSED = {"mail": "Shop mail", "followup": "Shop app follow-up",  # kept alerts with a Dismiss: source -> what it is
             "power": "Clock unplugged"}
LINK_WARN_MINUTES = 15  # a clock with no link this long gets its pop-up (watch_link)
LINK_CHECK_S = 30
BACK_MS = 60000  # how long the "back" note shows

log = logging.getLogger("glanced.desktop")
desk = None  # the bridge's Desk, once main() has made one; without it nothing pops up (tests, the CLIs)


def show(clock, item, urgent=False):
    """Put up this unread item's pop-up (None: nothing), or bring it up to date. urgent: it's due now (the light
    flash on the clock)."""
    if desk is not None and item is not None:
        desk.show(clock, item, urgent)


def show_kept(clock, source, text):
    """The pop-up of the item an alert was kept as (Clock.alert with keep): the newest with that source and text."""
    item = next((i for i in reversed(clock.unread.items) if i.get("source") == source and i.get("text") == text), None)
    if item is not None:
        show(clock, item)


def note(text):
    """A short note that goes by itself (BACK_MS), like the link's "connected again"."""
    if desk is not None and desk.ready():
        desk.spawn(desk.back(text))


def nudge(clock, text):
    """A nudge's pop-up (nudges.say), with its snooze buttons."""
    if desk is not None:
        desk.nudge(clock, text)


async def watch_link(clock, now=time.time):
    """Warn on the laptop when a clock has had no link for LINK_WARN_MINUTES (from when this first saw it down, so
    from the bridge's start for one that never linked), once an outage; the pop-up closes when the link is back
    (Desk.sync) and a "back" note follows. Put up again on a new notification server run if the link is still down."""
    link = LinkWatch(clock)
    while True:
        link.check(now(), time.monotonic())
        await asyncio.sleep(LINK_CHECK_S)


class LinkWatch:
    """watch_link's state for one clock: check() is one look. The outage is timed on the monotonic clock (mono),
    which stands still while the laptop sleeps, so a sleep or a step of the wall clock doesn't count as link down;
    t, the wall time, is only for "No link since 00:28"."""

    def __init__(self, clock):
        self.clock = clock
        self.down_since = self.down_mono = None
        self.shown_on = None  # the server run the warning was seen up on; None: not up yet this outage

    def check(self, t, mono=None):
        clock, mono = self.clock, t if mono is None else mono
        key = f"link|{clock.name}"
        if clock.connected:
            warned = self.shown_on is not None or (desk is not None and key in desk.shown)
            if desk is not None:
                desk.closed_by_hand.pop(key, None)
            if self.down_mono is not None and warned:  # back after a warning that was up
                log.info("%s: link back after %s", clock.name, span(mono - self.down_mono))
                if desk is not None:
                    desk.link_back(clock, mono - self.down_mono)
            self.down_since = self.down_mono = self.shown_on = None
            return
        if self.down_mono is None:
            self.down_since, self.down_mono = t, mono
        down_s = mono - self.down_mono
        if down_s < LINK_WARN_MINUTES * 60 or desk is None or not desk.ready():
            return
        if desk.shown.get(key, {}).get("server") == desk.server or desk.closed_by_hand.get(key) == desk.server:
            self.shown_on = desk.server  # up on this server run, or closed there by hand: it stays closed
        else:  # not up yet (or its put failed: tried again), or its server run went
            if self.shown_on is None:
                log.warning("%s: no link for %s; warning on the laptop", clock.name, span(down_s))
            desk.link_down(clock, self.down_since, down_s)


def ours(notification_id):
    """Whether this notification id is one of our pop-ups' (this server run): textwatch.py leaves those alone."""
    return desk is not None and notification_id in desk.made


def plain(text):
    """The clock's words without its {icon} names."""
    return " ".join(re.sub(r"\{[a-z0-9_]+\}", " ", str(text)).split())


def span(seconds):
    """'1 min', '25 min', '2 h', '1 h 5 min'."""
    h, m = divmod(max(1, round(seconds / 60)), 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def at(epoch):
    return pickups.clock_time(epoch)


def when(due, now, ahead="At", past="Due at"):
    """'At 3:30, in 10 min', 'Now (3:30)', 'Due at 3:30, 20 min ago'."""
    if now < due:
        return f"{ahead} {at(due)}, in {span(due - now)}"
    if now - due < 90:
        return f"Now ({at(due)})"
    return f"{past} {at(due)}, {span(now - due)} ago"


def describe(item, now):
    """(title, body, [(action, button)]) of an unread item's pop-up, or None for one that doesn't pop up here
    (texts, answers to what was said or done)."""
    kind, name = item.get("kind"), item.get("name") or ""
    called = f": {name}" if name else ""
    rang = item.get("done")  # its time came (pickups.next_stage)
    if kind == "pickup":
        return f"Pickup{called}", when(item["due"], now), [("clear", "Picked up")] if rang else []
    if kind == "dropoff":
        return f"Drop-off{called}", when(item["due"], now), [("arrived", "Arrived")]
    if kind == "checkin":
        return item.get("say") or name or "Check-in", when(item["due"], now), [("took", "Took it"), ("skip", "Skip")]
    if kind in ("timer", "stages"):
        title = ("Timer" if kind == "timer" else "Staged timer") + called
        return title, when(item["due"], now, "Rings at", "Rang at"), [("clear", "Done")] if rang else [("cancel", "Cancel")]
    # before they're due, timers and stops get Cancel (Greg, 2026-11-29: "Yes, add Cancel"): they're on the clock
    # only, so a clear is just a cancel, where a pickup's would cancel it in the shop app
    if kind == "stop":
        return f"Hard stop{called}", when(item["due"], now), [("clear", "Done")] if rang else [("cancel", "Cancel")]
    if kind == marker.KIND:
        if not marker.running(item):
            return None
        return f"Started{called}", f"Since {at(item['start'])}", [("done", "Done")]
    if item.get("cal"):  # calwatch.py: "uid|start"
        start = float(item["cal"].rsplit("|", 1)[1])
        body = f"Starts at {at(start)}, in {span(start - now)}" if now < start else \
            f"Starting now ({at(start)})" if now - start < 90 else f"Started at {at(start)}"
        return item.get("title") or plain(item["text"]), body, [("clear", "Dismiss")]
    if item.get("source") in DISMISSED:
        return plain(unread.shown(item)), f"{DISMISSED[item['source']]}, {at(item.get('time', now))}", [("clear", "Dismiss")]
    return None


def key_of(clock, item):
    """An item's pop-up: a check-in is an item on each of its clocks, confirmed on all at once, so it has one."""
    return f"checkin|{item['checkin']}" if item.get("checkin") else f"item|{clock.name}|{item['id']}"


def boot_id():
    try:
        return BOOT_ID.read_text().strip()
    except OSError:
        return ""


class Desk:
    """The pop-ups on this desktop: put up, kept in step with the clocks' lists, and their buttons answered."""

    def __init__(self, clocks, path=STATE, address=None):
        self.clocks = clocks  # name -> Clock
        self.linked = dict(clocks)  # name -> clock whose link is watched (watch_link): these, and the mirrors (zclock.py)
        self.path = path
        self.address = address  # the bus's; None: the session bus (DBUS_SESSION_BUS_ADDRESS)
        self.bus = None
        self.owner = None  # the notification server's unique bus name, once it's known which run it is
        self.server = None  # that run: "boot|bus name|pid" (identify)
        self.changes = 0  # NameOwnerChanged signals seen, so a slow identify can't undo a newer one
        self.shown = {}  # pop-up key -> {"id", "server", "clock", and "item", "checkin", "due" or "until"}
        self.made = set()  # the ids of our pop-ups in this server run (ours)
        self.missed = {}  # pop-up key -> (clock name, item id): alerted while no server was there
        self.act = None  # (clock, item or None, action) -> the answer to show; set by glanced.make_app
        self.lock = asyncio.Lock()  # one change to the pop-ups at a time: two shows of one item make one pop-up
        self.tasks = set()
        self.closed_by_hand = {}  # "link|<clock>" -> the server run its no-link warning was closed on by hand
        self.warned = False
        try:
            saved = json.loads(self.path.read_text())
            self.shown = {str(k): dict(e) for k, e in saved.get("shown", {}).items() if isinstance(e.get("id"), int)}
        except (OSError, ValueError, AttributeError, TypeError):
            self.shown = {}

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"shown": self.shown}, indent=1))
            tmp.replace(self.path)
        except OSError as e:  # the pop-ups still work; only a restart forgets them
            log.warning("couldn't save %s: %s", self.path.name, e)

    def ready(self):
        return self.bus is not None and self.bus.connected and self.owner is not None

    def spawn(self, coro):
        """Run it beside the caller, so a slow or missing desktop never holds up the clock."""
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def show(self, clock, item, urgent=False):
        """Never raises: a pop-up mustn't break the alert it comes with."""
        try:
            key = key_of(clock, item)
            if not self.ready():  # put up when a server comes (catch_up), if it's still on its clock
                self.miss(key, clock.name, item["id"])
                return
            described = describe(item, time.time())
            if described is None:
                return
            entry = {"clock": clock.name, "item": item["id"], "checkin": item.get("checkin"), "due": item.get("due")}
            self.spawn(self.put(key, entry, *described, urgent=urgent))
        except Exception as e:
            log.warning("no pop-up for %r: %s", item.get("text"), e)

    def nudge(self, clock, text):
        if not self.ready():
            return  # stale by the time a server comes
        try:
            self.spawn(self.put(f"nudge|{clock.name}", {"clock": clock.name, "until": time.time() + NUDGE_MINUTES * 60},
                                plain(text), "", [("snooze", "Snooze 1 h"), ("today", "Off today")]))
        except Exception as e:
            log.warning("no pop-up for the nudge %r: %s", text, e)

    def link_down(self, clock, since, down_s):
        """The no-link warning (watch_link), up until the link is back (stale)."""
        try:
            self.spawn(self.put(f"link|{clock.name}", {"clock": clock.name, "link": since},
                                f"{clock.name.capitalize()} clock not connected",
                                f"No link since {at(since)} ({span(down_s)}). If it's dark, hold its side button "
                                "to restart it; the bridge keeps trying every 5 minutes.", [], urgent=True))
        except Exception as e:
            log.warning("no pop-up for %s's lost link: %s", clock.name, e)

    def link_back(self, clock, down_s):
        if self.ready():
            self.spawn(self.back(f"{clock.name.capitalize()} clock connected again after {span(down_s)}."))

    async def back(self, text):
        try:
            await self.notify(APP, text, expire=BACK_MS)
        except Exception as e:
            log.warning("pop-up %r failed: %s", text, str(e) or type(e).__name__)

    def miss(self, key, name, item_id):
        self.missed.pop(key, None)
        self.missed[key] = (name, item_id)
        while len(self.missed) > MAX_MISSED:
            del self.missed[next(iter(self.missed))]

    def catch_up(self):
        """Put up what alerted while there was no server, or was up on a server run that's gone, if it's still on
        its clock."""
        missed, self.missed = self.missed, {}
        for name, item_id in missed.values():
            clock = self.clocks.get(name)
            item = next((i for i in clock.unread.items if i["id"] == item_id), None) if clock else None
            if item is not None:
                self.show(clock, item)

    async def put(self, key, entry, title, body, buttons, urgent=False):
        """Put up the pop-up for this key, in place of the one already up for it."""
        async with self.lock:
            if self.stale(entry, time.time()):  # its item went while this waited
                return
            old = self.shown.get(key)
            try:
                nid = await self.notify(title, body, buttons, urgent, replaces=old["id"] if old else 0)
            except Exception as e:
                log.warning("pop-up %r failed: %s", title, str(e) or type(e).__name__)
                return
            # kept even when a click or its x came while this was sent: the pop-up up now is this one, and a click
            # that cleared its item has it closed by the next sync
            self.shown[key] = {**entry, "id": nid, "server": self.server}
            self.save()

    async def notify(self, title, body, buttons=(), urgent=False, replaces=0, expire=0):
        """A Notify call; returns the pop-up's id. expire 0: up until it's clicked or closed."""
        server = self.server
        body = html.escape(body[:400], quote=False)  # the server reads the body as markup
        (nid,) = await self.call(SERVER, PATH, SERVER, "Notify", "susssasa{sv}i",
                                 [APP, replaces, ICON, title[:120], body, [s for pair in buttons for s in pair],
                                  {"urgency": Variant("y", 2 if urgent else 1)}, expire])
        if server != self.server:  # the server went or changed while this was sent: not its id to keep
            raise RuntimeError("the notification server changed")
        self.made.add(nid)
        if len(self.made) > KEEP_IDS:
            self.made = set(sorted(self.made)[-KEEP_IDS:])  # ids only go up in a server run
        return nid

    async def close(self, key):
        async with self.lock:
            entry = self.shown.pop(key, None)
            if entry is None:
                return
            self.save()
            if entry.get("server") == self.server and self.ready():
                with contextlib.suppress(Exception):  # closed already (a click, its x): nothing to do
                    await self.call(SERVER, PATH, SERVER, "CloseNotification", "u", [entry["id"]])

    async def call(self, destination, path, interface, member, signature="", body=()):
        """A method call on the bus, with a time limit; its reply's values. RuntimeError for an error reply."""
        reply = await asyncio.wait_for(self.bus.call(Message(
            destination=destination, path=path, interface=interface, member=member, signature=signature,
            body=list(body), flags=MessageFlag.NO_AUTOSTART)), CALL_S)
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(f"{reply.error_name}: {reply.body[0] if reply.body else ''}")
        return reply.body

    def item_of(self, entry):
        """The unread item a pop-up is about, or None once it's gone; a check-in's on whichever clock has it."""
        if entry.get("checkin"):
            return next((i for c in self.clocks.values() for i in c.unread.items if i.get("checkin") == entry["checkin"]), None)
        clock = self.clocks.get(entry.get("clock"))
        if clock is None or not entry.get("item"):
            return None
        return next((i for i in clock.unread.items if i["id"] == entry["item"]), None)

    def stale(self, entry, now):
        """Whether a pop-up no longer belongs up: its item is gone (a marker's once it's done) or has a new time."""
        if entry.get("until"):
            return now >= entry["until"]
        if entry.get("link"):  # the no-link warning: until the link is back
            clock = self.linked.get(entry.get("clock"))
            return clock is None or clock.connected
        item = self.item_of(entry)
        return item is None or item.get("due") != entry.get("due")

    async def sync(self, now=None):
        now = time.time() if now is None else now
        for key in [k for k, e in self.shown.items() if self.stale(e, now)]:
            await self.close(key)

    def on_message(self, msg):
        """Every message the bus sends us: the server's signals about our pop-ups, and the server coming and going."""
        if msg.message_type != MessageType.SIGNAL:
            return None
        if msg.member == "NameOwnerChanged" and msg.sender == DBUS[0] and msg.body and msg.body[0] == SERVER:
            self.changes += 1
            self.server_changed(None, None)  # the old server's pop-ups went with it, and its ids mean nothing now
            if msg.body[2]:
                self.spawn(self.follow(msg.body[2], self.changes))
        elif msg.interface == SERVER and self.owner and msg.sender == self.owner and len(msg.body) >= 2:
            if msg.member == "ActionInvoked":
                self.clicked(msg.body[0], str(msg.body[1]))
            elif msg.member == "NotificationClosed":
                self.closed(msg.body[0])
        return None

    async def identify(self, owner):
        """The server's run, as boot|bus name|pid: a bus name comes round again on the next boot's bus (":1.41"
        then ":1.41"), a pid after a while; the three together don't."""
        try:
            (pid,) = await self.call(*DBUS, "GetConnectionUnixProcessID", "s", [owner])
        except Exception:
            pid = "?"
        return f"{boot_id()}|{owner}|{pid}"

    async def follow(self, owner, change):
        """A new server on the bus: pop-ups go up once it's known which run it is."""
        server = await self.identify(owner)
        if change == self.changes:  # no newer change since
            self.server_changed(owner, server)

    def server_changed(self, owner, server):
        """Now this server run (or none): only pop-ups put up on this very run are kept. The others went with their
        server (a new login, a restart, the last boot) and go up again on this one, with what was missed."""
        if owner != self.owner:
            log.info("laptop pop-ups %s", f"on (notification server {owner})" if owner else "off: no notification server")
        self.owner, self.server = owner, server
        kept = {k: e for k, e in self.shown.items() if server and e.get("server") == server}
        if kept != self.shown:
            for key, entry in self.shown.items():
                if key not in kept and entry.get("item"):
                    self.miss(key, entry.get("clock"), entry["item"])
            self.shown = kept
            self.save()
        self.made = {e["id"] for e in kept.values()}
        if owner:
            self.catch_up()

    def find(self, notification_id):
        return next((k for k, e in self.shown.items() if e["id"] == notification_id), None)

    def closed(self, notification_id):
        key = self.find(notification_id)
        if key is not None:
            entry = self.shown.pop(key)
            self.save()
            if entry.get("link"):  # the no-link warning closed by hand: not put up again this outage (LinkWatch)
                self.closed_by_hand[key] = entry.get("server")

    def clicked(self, notification_id, action):
        key = self.find(notification_id)
        if key is None:
            return
        entry = self.shown.pop(key)  # the server takes the pop-up down after a button
        self.save()
        self.spawn(self.answer(entry, action))

    async def answer(self, entry, action):
        """Do what the button says (glanced's act) and show the answer for a few seconds."""
        clock = self.clocks.get(entry.get("clock"))
        try:
            if clock is None or self.act is None:
                say = "The bridge can't do that right now."
            else:
                say = await self.act(clock, None if entry.get("until") else self.item_of(entry), action)
        except Exception as e:
            log.exception("pop-up button %r failed", action)
            say = f"That didn't work: {e}"
        log.info("%s: pop-up button %s: %s", entry.get("clock"), action, say)
        if say and self.ready():
            try:
                await self.notify(APP, say, expire=ANSWER_MS)
            except Exception as e:
                log.warning("pop-up answer failed: %s", str(e) or type(e).__name__)

    async def connect(self):
        self.bus = await MessageBus(bus_address=self.address).connect()  # set first, so drop() can always close it
        self.bus.add_message_handler(self.on_message)
        for rule in (f"type='signal',sender='{SERVER}',interface='{SERVER}'",
                     f"type='signal',sender='{DBUS[0]}',interface='{DBUS[2]}',member='NameOwnerChanged',arg0='{SERVER}'"):
            await self.call(*DBUS, "AddMatch", "s", [rule])
        change = self.changes
        try:
            (owner,) = await self.call(*DBUS, "GetNameOwner", "s", [SERVER])
        except RuntimeError:  # NameHasNoOwner: no desktop logged in yet
            owner = None
        server = await self.identify(owner) if owner else None
        if change == self.changes:  # else a NameOwnerChanged since has it in hand
            self.server_changed(owner, server)

    async def run(self):
        """Follow the session bus and the notification server on it, and keep the pop-ups in step with the clocks.
        main() runs it under supervised()."""
        while True:
            try:
                await self.connect()
            except Exception as e:
                if not self.warned:
                    log.info("no session bus (%s); laptop pop-ups wait for one", str(e) or type(e).__name__)
                    self.warned = True
                self.drop()
                await asyncio.sleep(RETRY_S)
                continue
            self.warned = False
            try:
                while self.bus.connected:
                    await self.sync()
                    await asyncio.sleep(SYNC_S)
            finally:
                self.drop()
            log.warning("session bus gone; laptop pop-ups try again in %d s", RETRY_S)
            await asyncio.sleep(RETRY_S)

    def drop(self):
        """Off the bus. The pop-ups are kept: the same server run may still have them up when the bus is back."""
        if self.bus is not None:
            with contextlib.suppress(Exception):
                self.bus.disconnect()
        self.bus, self.owner, self.server = None, None, None
