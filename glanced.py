#!/usr/bin/env python3
"""Glance Clock bridge: holds the BLE links to the clocks in config.toml, serves them the time,
and takes alerts over HTTP. Every call takes an optional clock name; the first clock is the default.

  POST http://127.0.0.1:8740/notify  {"text": "{bell} ORDER", "color": "Red", "clock": "shop"}
  GET  http://127.0.0.1:8740/status
  GET  http://127.0.0.1:8740/  control panel
"""
import asyncio
import contextlib
import base64
import hmac
import datetime
import json
import logging
import os
import re
import time
from pathlib import Path

from aiohttp import web
from bleak import BleakClient
from bleak.backends.bluezdbus.manager import get_global_bluez_manager
from bleak.backends.device import BLEDevice
from bless import BlessServer, GATTAttributePermissions, GATTCharacteristicProperties

import animscreen
import claudeface
import brain
import calendars
import calwatch
import checkins
import forecast
import shopapp
import statusring
import clockvoice
import config
import desktop
import losttime
import mailwatch
import marker
import notes
import nudges
import pickups
import pickupsync
import ringwords
import schedulering
import screens
import screensaver
import textwatch
import claudeask
import zclock
import zshows
import unread
from glance import CHAR, NOTIFY, PRIORITIES, build_notice, clock_text, enum_value
import glance_pb2 as pb  # on sys.path via glance

PANEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel.html")
SOUND_SWITCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sound-switch.html")
# The pages that may show it in a frame: its own, and the sites named in config.toml's [sound_switch] framed_by
# (a dashboard). No other site's page can frame it, so none can trick a click on the switch.
FRAMER = re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?")


def framed_by(origins):
    """The Content-Security-Policy frame-ancestors list: 'self' and each origin that is one (scheme, host,
    optional port); anything else is left out with a warning, so config can't add to the header."""
    allowed = ["'self'"]
    if isinstance(origins, str):  # one site written without the list's brackets
        origins = [origins]
    if not isinstance(origins, (list, tuple)):
        if origins is not None:
            log.warning("[sound_switch] framed_by should be a list of origins, not %r; only its own page may frame it", origins)
        origins = []
    for origin in origins:
        if isinstance(origin, str) and FRAMER.fullmatch(origin):
            allowed.append(origin)
        else:
            log.warning("[sound_switch] framed_by: %r isn't an origin like https://host:port; left out", origin)
    return " ".join(allowed)
SETTINGS_CMD = bytes([5, 0, 0, 0])
TIMER, TIMER_STOP = 3, 10
FLASH_S = 3.5  # the light flash runs 3 s; its scene is deleted after
SOUND = 45  # [45, 0, 0, n] plays the clock's sound n, [45, 0, 0, 0] stops it
SOUND_S = 5  # a played sound is stopped after this, since not every sound may end by itself
RESYNC_AT, RESYNC_BY = datetime.time(3, 30), datetime.time(6)  # the night after a 2 am daylight-saving change
RETRY_S, RETRY_MAX_S = 5, 300  # reconnect tries: 5 s after a drop; a clock not reached waits twice as long each time, up to 5 min
PASSWORD_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel_password")
LOCAL = ("127.0.0.1", "::1")
CTS_SERVICE = "00001805-0000-1000-8000-00805f9b34fb"
CTS_CURRENT_TIME = "00002a2b-0000-1000-8000-00805f9b34fb"
CTS_LOCAL_TIME_INFO = "00002a0f-0000-1000-8000-00805f9b34fb"

log = logging.getLogger("glanced")


def current_time_bytes():
    now = datetime.datetime.now()
    return bytearray([
        now.year & 0xFF, now.year >> 8, now.month, now.day,
        now.hour, now.minute, now.second, now.isoweekday(),
        now.microsecond * 256 // 1_000_000, 0,
    ])


def utc_offset():
    """The local UTC offset now; it changes at a daylight-saving change. From time.localtime, which
    knows which pass of the repeated fall-back hour it is in (a naive datetime doesn't)."""
    return datetime.timedelta(seconds=time.localtime().tm_gmtoff)


def local_time_info_bytes():
    now = datetime.datetime.now().astimezone()
    offset = now.utcoffset() or datetime.timedelta(0)
    dst = now.dst() or datetime.timedelta(0)
    std_quarters = int((offset - dst).total_seconds() // 900)
    dst_code = 4 if dst else 0  # 4 = +1h daylight time
    return bytearray([std_quarters & 0xFF, dst_code])


def on_read(characteristic, **kwargs):
    uuid = str(characteristic.uuid).lower()
    if uuid == CTS_CURRENT_TIME:
        log.info("clock read the time")
        losttime.time_read()
        return current_time_bytes()
    if uuid == CTS_LOCAL_TIME_INFO:
        return local_time_info_bytes()
    return characteristic.value


def adapter():
    """The first Bluetooth adapter: after a reset it can come back as hci1, and bless looks only for hci0."""
    try:
        names = [n for n in os.listdir("/sys/class/bluetooth") if re.fullmatch(r"hci\d+", n)]
    except OSError:
        return None
    return min(names, key=lambda n: int(n[3:]), default=None)


async def known_device(addr):
    """A paired clock as BlueZ already lists it, so bleak connects to its D-Bus path at once instead of
    scanning for it first: a scan keeps the adapter discovering, for up to 30 s when the clock isn't
    there. BlueZ then waits for the clock's advertising itself. The path is built the way bleak builds
    it, on the adapter bleak would scan with. None if BlueZ doesn't have it paired."""
    try:
        manager = await get_global_bluez_manager()
        path = f"{manager.get_default_adapter()}/dev_{addr.upper().replace(':', '_')}"
        if manager.is_paired(path):
            return BLEDevice(addr, None, {"path": path})
    except Exception as e:  # no adapter powered, BlueZ restarting: bleak's scan says what's wrong
        log.debug("BlueZ lookup of %s failed: %s", addr, e)
    return None


async def start_time_server():
    server = BlessServer(name="glanced", adapter=adapter())
    server.read_request_func = on_read
    await server.add_new_service(CTS_SERVICE)
    for uuid, value in ((CTS_CURRENT_TIME, current_time_bytes()), (CTS_LOCAL_TIME_INFO, local_time_info_bytes())):
        await server.add_new_characteristic(
            CTS_SERVICE, uuid,
            GATTCharacteristicProperties.read | GATTCharacteristicProperties.notify,
            value, GATTAttributePermissions.readable,
        )
    try:
        await server.start()
    except Exception as e:
        # bless registers the GATT app before advertising; the clock reads CTS over the
        # link we open, so a failed advertisement doesn't matter
        log.warning("advertising failed (%s); time service still registered", e)
    log.info("Current Time Service up")
    return server


class Clock:
    def __init__(self, name, addr):
        self.name = name
        self.addr = addr
        self.mirrors = []  # clocks on our firmware that show what this one does (zclock.py)
        self.client = None
        self.lost = asyncio.Event()
        self.lock = asyncio.Lock()
        self.unread = unread.Unread(name)
        self.ring = None  # (due epoch, unread item id) of the countdown on the ring
        self.ring_unknown = True  # after a start the clock may still run a countdown we no longer know about
        self.last_alert = 0.0  # when an alert or countdown was last sent (the screens wait after it)
        self.woken = asyncio.Event()  # set by wake(): the screen loops stop their nap and look at once
        self.events = []  # calendar events (uid, start, title, end) in the next 24 h, from calwatch
        self.flashing = asyncio.Lock()  # one flash and its notice at a time: flashes share one slot
        self.sound_stop = None  # the task that stops a played sound
        self.sounding = asyncio.Lock()  # one play or stop at a time, so a stop never cuts the next sound short
        self.mute_path = Path(__file__).resolve().parent / f"mute-{name}.json"
        self.muted = self.load_muted()
        self.linked_offset = None  # the UTC offset when the link was made: the clock read the time then

    async def countdown(self, due, owner, text):
        """Ask for a ring countdown to `due` for unread item `owner`. The clock has one ring
        timer, so refresh_ring decides who has it (a running staged timer, else the soonest)."""
        for item in self.unread.items:
            if item["id"] == owner:
                item.update(ring_due=due, ring_text=clock_text(text)[:24] or "TIME")
        self.unread._save()
        await self.refresh_ring()

    async def refresh_ring(self):
        """Put the wanted countdown on the ring (a running staged timer first, else the soonest);
        stop it if none is left. Called on every change and every 20 s, so the next one takes over
        when one ends or is cleared."""
        now = time.time()
        wanted = [i for i in self.unread.items if i.get("ring_due", 0) > now]
        # a running staged timer first (its stage labels are the point), then the soonest due
        best = min(wanted, key=lambda i: (not i.get("stages"), i["ring_due"]), default=None)
        if best is None:
            if self.ring_unknown or (self.ring and self.ring[0] > now):  # cleared before it finished, or left from before a restart
                with contextlib.suppress(Exception):  # not connected yet: try again on the next check
                    await self.write(bytes([TIMER_STOP, 0, 0, 0]))
                    self.ring, self.ring_unknown = None, False
            return
        if self.ring == (best["ring_due"], best["id"]) and self.ring[0] > now:
            return
        try:
            # a staged timer sends the stages still ahead, each with its label; others one interval
            stages = pickups.stages_left(best, now) or [("", max(1, int(best["ring_due"] - now)))]
            await self.write(pickups.timer_payload(stages, best["ring_text"]))
            self.ring, self.ring_unknown = (best["ring_due"], best["id"]), False
        except Exception as e:
            log.warning("countdown failed: %s", e)

    async def write(self, data, quiet=None):
        """quiet, for a notice: the seconds the screens wait after it instead of statusring.QUIET_AFTER_S. An alert
        written before it keeps its own wait, one that took the link while this waited for it too."""
        if not self.connected:
            raise ConnectionError("clock not connected")
        async with self.lock:
            await self.client.write_gatt_char(CHAR, data, response=True)
        if data[:1] in (bytes([NOTIFY]), bytes([TIMER])):
            now = time.time()
            self.last_alert = now if quiet is None else max(self.last_alert, now - statusring.QUIET_AFTER_S + quiet)

    @property
    def connected(self):
        return bool(self.client and self.client.is_connected)

    async def paired(self):
        proc = await asyncio.create_subprocess_exec("bluetoothctl", "info", self.addr,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return b"Paired: yes" in out

    async def keep_connected(self):
        """Hold the link: retried 5 s after it drops, and a clock that can't be reached (out of range,
        switched off) after 5 s, 10, 20 ... then every 5 minutes, so it doesn't keep the adapter busy
        around the clock (an old adapter that's always looking is slow to pick up a mouse waking up)."""
        warned = False
        delay = RETRY_S
        while True:
            # connecting to an unpaired clock makes the desktop pop a Bluetooth notice every try
            if not await self.paired():
                if not warned:
                    log.warning("%s: %s isn't paired; waiting (checks every minute)", self.name, self.addr)
                    warned = True
                await asyncio.sleep(60)
                continue
            warned = False
            linked = False
            try:
                self.lost.clear()
                device = await known_device(self.addr) or self.addr  # not listed: bleak scans for it
                self.client = BleakClient(device, disconnected_callback=lambda _: self.lost.set())
                await self.client.connect()
                linked = True
                log.info("%s: connected to %s", self.name, self.addr)
                self.linked_offset = utc_offset()
                with contextlib.suppress(Exception):  # a flash cut off by a lost link would keep strobing
                    await self.write(bytes([statusring.SCENES_DELETE, 0, 0, statusring.FLASH_SLOT]))
                await self.lost.wait()
                log.warning("%s: disconnected", self.name)
            except Exception as e:  # BLE errors come in many types; just retry
                log.warning("%s: connect failed: %s; trying again in %d s", self.name,
                            str(e) or type(e).__name__, RETRY_S if linked else delay)
            if linked:  # a link that just dropped is retried quickly; one that can't be made, less and less often
                delay = RETRY_S
            await asyncio.sleep(delay)
            if not linked:
                delay = min(delay * 2, RETRY_MAX_S)

    async def resync(self):
        """After a daylight-saving change drop the link once, so the clock reconnects and reads the time
        again: it reads it only on a fresh connection, and the link can stay up for weeks. Only then,
        not every night: on 2026-11-10 the shop clock switched itself off within a minute of a nightly
        drop and stayed off until its button was held."""
        tried_on = None  # one drop a night at most, even one that failed or left the link up
        while True:
            await asyncio.sleep(60)
            now = datetime.datetime.now()
            if not RESYNC_AT <= now.time() < RESYNC_BY or not self.connected or tried_on == now.date():
                continue
            if self.linked_offset is None or self.linked_offset == utc_offset():
                continue  # the clock read the time at today's offset
            if statusring.busy(self, time.time()) or statusring.counting_down(self, time.time()):
                continue  # a countdown might not survive the drop: wait for it to end
            log.info("%s: dropping the link so the clock reads the time again after a daylight-saving change",
                     self.name)
            tried_on = now.date()
            try:
                await asyncio.wait_for(self.client.disconnect(), 30)
            except Exception as e:
                log.warning("%s: dropping the link failed: %s", self.name, str(e) or type(e).__name__)

    def notice(self, text, color="Lime", anim="Pulse", sound="Radar", mode="Repeat", priority="high", strict=False):
        """The bytes of a Notify command; raises ValueError (or KeyError for priority) on bad names. Muted, it has
        no sound (the name is still checked)."""
        if self.muted:
            enum_value(pb.Sound, sound)
            sound = "NoneSound"
        return bytes([NOTIFY, PRIORITIES[priority], 0, 0]) + build_notice(text, anim, sound, color, mode, strict)

    def load_muted(self):
        try:
            return json.loads(self.mute_path.read_text()).get("muted") is True
        except (OSError, ValueError, AttributeError):
            return False

    def set_muted(self, muted):
        """Mute: every notice goes out with no sound. The bridge does it, since the clock's own permanentMute
        doesn't silence it (2026-12-01: set and read back, a played sound and a notice's still rang). The
        clock's own sounds still ring: a countdown's end, an alarm, the hourly chime. Kept across restarts."""
        if not isinstance(muted, bool):
            raise ValueError("mute must be true or false")
        tmp = self.mute_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"muted": muted}))
        tmp.replace(self.mute_path)
        self.muted = muted

    async def flash(self):
        """The red light flash on all four rings, then its scene deleted, which is tried twice since a
        leftover keeps strobing (a reconnect deletes it too). Best effort: failures are only logged."""
        if not self.connected:
            return
        try:
            await self.write(statusring.flash_bytes())
            self.last_alert = time.time()  # the status ring waits, as after an alert
            await asyncio.sleep(FLASH_S)
        except Exception as e:
            log.warning("%s: flash failed: %s", self.name, e)
        finally:
            for attempt in (1, 2):
                try:
                    await self.write(bytes([statusring.SCENES_DELETE, 0, 0, statusring.FLASH_SLOT]))
                    break
                except Exception as e:
                    log.warning("%s: removing the flash failed (try %d): %s", self.name, attempt, e)

    async def show(self, data, flash=False, quiet=None):
        """Send a notice; with flash, the light flash first (for something due now). quiet: see write."""
        if not flash:
            return await self.write(data, quiet)
        async with self.flashing:
            await self.flash()
            await self.write(data, quiet)

    async def notify(self, flash=False, quiet=None, **fields):
        """Send a notice (see show). quiet: the seconds the screens wait after it (write), and then they're woken
        (a marker's notices: short, and a start or finish changes what the status ring draws). True once sent."""
        data = self.notice(**fields)  # bad names fail before anything is sent
        self.echo(fields)
        await self.show(data, flash, quiet)
        if quiet is not None:  # half a second after the wait ends, an earlier alert's longer one too
            ends_in = self.last_alert + statusring.QUIET_AFTER_S - time.time()
            asyncio.get_running_loop().call_later(max(0.0, ends_in) + 0.5, self.wake)
        return True

    def echo(self, fields):
        """The alert on the clocks that show this one's too (zclock.ZClock.echo: never waits, never fails)."""
        for mirror in self.mirrors:
            mirror.echo(fields)

    def wake(self):
        """End the screen loops' nap (statusring.nap), so they look at what belongs on the clock now."""
        woken, self.woken = self.woken, asyncio.Event()
        woken.set()

    async def play(self, sound):
        """Play one of the clock's sounds by name (NoneSound stops it) and stop it after SOUND_S."""
        n = enum_value(pb.Sound, sound)  # ValueError on a bad name, before anything is sent
        async with self.sounding:
            if self.sound_stop:
                self.sound_stop.cancel()
                self.sound_stop = None
            await self.write(bytes([SOUND, 0, 0, n]))
            if n:
                self.sound_stop = asyncio.create_task(self.stop_sound())

    async def stop_sound(self):
        await asyncio.sleep(SOUND_S)
        async with self.sounding:  # a play that got the lock first has cancelled this task
            self.sound_stop = None
            try:
                await self.write(bytes([SOUND, 0, 0, 0]))
            except Exception as e:
                log.warning("%s: stopping the sound failed: %s", self.name, e)

    async def read_settings(self):
        if not self.connected:
            raise ConnectionError("clock not connected")
        settings = pb.Settings()
        async with self.lock:
            settings.ParseFromString(await self.client.read_gatt_char(CHAR))
        return settings

    async def read_state(self):
        """The clock's State flags (PROTOCOL.md) as a number: 16 bits, little-endian."""
        if not self.connected:
            raise ConnectionError("clock not connected")
        async with self.lock:
            data = await self.client.read_gatt_char(losttime.STATE_CHAR)
        return int.from_bytes(bytes(data[:2]), "little")

    async def update_settings(self, brightness=None, night_mode=None, dnd=None, dnd_from=None, dnd_till=None):
        """Change only the given settings. brightness 0-255 is the low byte of displayBrightness (0 = auto)."""
        s = await self.read_settings()
        if brightness is not None:
            s.displayBrightness = (s.displayBrightness & ~0xFF) | max(0, min(255, int(brightness)))
        if night_mode is not None:
            s.nightModeEnabled = bool(night_mode)
        if dnd is not None:
            s.dnd.recurring = bool(dnd)
        if dnd_from is not None:
            s.dnd.fromHour = int(dnd_from) % 24
        if dnd_till is not None:
            s.dnd.tillHour = int(dnd_till) % 24
        async with self.lock:
            await self.client.write_gatt_char(CHAR, SETTINGS_CMD + s.SerializeToString(), response=True)
        return await self.read_settings()

    async def alert(self, source, keep=False, flash=False, **fields):
        """Show an alert (with flash, the light flash first); with keep, also add it to the unread list
        (even if the clock is offline). The same text again from the same source counts up the item
        already there, and shows the count. Bad names fail before anything is stored. True once shown."""
        data = self.notice(**fields)
        if keep:
            item = self.unread.add({k: v for k, v in fields.items() if k != "strict"}, source, merge=True)
            if item.get("count", 1) > 1:
                data = self.notice(**{**fields, "text": unread.shown(item)})
        self.echo({**fields, "text": unread.shown(item)} if keep else fields)
        await self.show(data, flash)
        return True


LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")


def same_site(request):
    """A browser page from another site (or a name rebound to 127.0.0.1) mustn't pass as this machine:
    the Host must be the bridge's own, and an Origin, which browsers send on cross-site posts,
    must match it. curl and scripts send no Origin."""
    host = request.host.rsplit(":", 1)[0] if not request.host.endswith("]") else request.host
    origin = request.headers.get("Origin")
    return host in LOCAL_HOSTS and (origin is None or origin == f"http://{request.host}")


def password_check():
    """Requests from this machine pass (see same_site); anything from the network needs HTTP Basic
    auth with the panel password (any username), and a browser's Origin, if sent, must be the panel's own
    page (a saved password mustn't let another site's page post). With no panel_password file, network requests are
    refused. A reverse proxy on this machine would make every request look local: don't put one in front."""
    try:
        password = open(PASSWORD_FILE).read().strip().encode()
    except OSError:
        password = None
        log.info("no panel_password file: the panel and API answer this machine only")

    @web.middleware
    async def check(request, handler):
        if request.remote in LOCAL:
            if not same_site(request):
                return web.Response(status=403, text="not from this machine's own pages")
            return await handler(request)
        origin = request.headers.get("Origin")
        if origin is not None and origin != f"http://{request.host}":  # another site's page using saved credentials
            return web.Response(status=403, text="not from the panel's own page")
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                given = base64.b64decode(auth[6:]).split(b":", 1)[1]
            except Exception:
                given = b""
            if password and hmac.compare_digest(given, password):
                return await handler(request)
        return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="Glance Clock"'})
    return check


async def read_body(request):
    """The request's JSON object, or a 400."""
    if not request.can_read_body:
        return {}
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="body must be JSON")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="body must be a JSON object")
    return body


def make_app(clocks, shop_url=None, checks=None, desk=None, framers=()):
    """The HTTP API and panel. desk (desktop.Desk): its pop-ups' buttons are answered here (act); framers: the
    other sites whose pages may frame /sound-switch."""
    frame_ancestors = f"frame-ancestors {framed_by(framers)}"
    default = next(iter(clocks.values()))

    def pick(request, body=None):
        """The clock named by ?clock= or the body's "clock"; the first clock if none."""
        name = (body or {}).get("clock") or request.query.get("clock")
        if name and name not in clocks:
            raise web.HTTPBadRequest(text=f"no clock named {name!r}; have {', '.join(clocks)}")
        return clocks[name] if name else default

    async def notify(request):
        body = await read_body(request)
        clock = pick(request, body)
        if not body.get("text"):
            return web.json_response({"error": "text required"}, status=400)
        fields = {k: body[k] for k in ("text", "color", "anim", "sound", "mode", "priority") if k in body}
        source = str(body.get("source", "api"))
        try:
            await clock.alert(source, keep=bool(body.get("keep")), flash=bool(body.get("flash")), strict=True, **fields)
        except ValueError as e:  # unknown icon, color, animation or sound name
            return web.json_response({"error": str(e)}, status=400)
        except (KeyError, TypeError) as e:
            return web.json_response({"error": f"bad field: {e}"}, status=400)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=503)
        log.info("%s: notify: %s", clock.name, fields)
        return web.json_response({"ok": True})

    async def play_sound(request):
        """{"sound": a name from /options}: play it on the clock for a few seconds; NoneSound stops it."""
        body = await read_body(request)
        clock = pick(request, body)
        try:
            await clock.play(str(body.get("sound", "")))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=503)
        return web.json_response({"ok": True, "seconds": SOUND_S})

    def clock_json(clock):
        focus = getattr(clock, "focus", None)  # nudges.py: (start of the active stretch, break length), drawn by the status ring
        return {"name": clock.name, "addr": clock.addr, "connected": clock.connected, "kind": getattr(clock, "kind", "glance"),
                "unread": len(clock.unread.items), "focus": {"since": focus[0], "break_s": focus[1]} if focus else None,
                "power": getattr(clock, "power", None), "volume": getattr(clock, "volume", None),  # our firmware's only
                **(clock.panel_json() if hasattr(clock, "panel_json") else {})}

    async def status(request):
        # the top level describes the chosen (default) clock, as before; "clocks" lists them all
        return web.json_response({**clock_json(pick(request)), "clocks": [clock_json(c) for c in clocks.values()]})

    async def list_unread(request):
        return web.json_response(pick(request).unread.items)

    async def clear_unread(request):
        body = await read_body(request)
        clock = pick(request, body)
        item = next((i for i in clock.unread.items if i["id"] == body.get("id")), None) if body.get("id") else None
        if item and item.get("checkin") and checks:  # clearing a check-in is confirming it, on every clock
            return web.json_response({"cleared": 1, "say": await checks.done(key=item["checkin"])})
        if item and marker.running(item):  # clearing a marker is its Done, quietly: logged with its time
            await marker.finish(clock, item, quiet=True)
            return web.json_response({"cleared": 1})
        cleared = clock.unread.clear(body.get("id"))
        clock.wake()  # the screens look again at once
        await clock.refresh_ring()
        return web.json_response({"cleared": cleared})

    def settings_json(s):
        return {"brightness": s.displayBrightness & 0xFF, "night_mode": s.nightModeEnabled,
                "dnd": s.dnd.recurring, "dnd_from": s.dnd.fromHour, "dnd_till": s.dnd.tillHour}

    async def get_settings(request):
        try:
            return web.json_response(settings_json(await pick(request).read_settings()))
        except Exception as e:
            return web.json_response({"error": str(e)}, status=503)

    async def set_settings(request):
        body = await read_body(request)
        keys = ("brightness", "night_mode", "dnd", "dnd_from", "dnd_till")
        clock = pick(request, body)
        try:
            s = await clock.update_settings(**{k: body[k] for k in keys if k in body})
        except (TypeError, ValueError) as e:
            return web.json_response({"error": f"bad value: {e}"}, status=400)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=503)
        log.info("%s: settings: %s", clock.name, body)
        return web.json_response(settings_json(s))

    async def get_mute(request):
        return web.json_response({"mute": pick(request).muted})

    async def set_mute(request):
        """{"mute": true or false}: alerts without sound, or with it again. Doesn't need the clock connected."""
        body = await read_body(request)
        clock = pick(request, body)
        try:
            clock.set_muted(body.get("mute"))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError as e:
            return web.json_response({"error": f"not saved: {e}"}, status=500)
        log.info("%s: %s", clock.name, "muted" if clock.muted else "sound on")
        return web.json_response({"mute": clock.muted})

    async def change_volume(clock, volume=None, step=None):
        """Our firmware's volume, 0..100: set outright, or stepped from where it is. ValueError on a stock clock."""
        if not hasattr(clock, "set_volume"):
            raise ValueError("this clock has no volume level (stock firmware)")
        if step is not None:
            if isinstance(step, bool) or not isinstance(step, int):
                raise ValueError("step must be a whole number")
            volume = max(0, min(100, (zclock.VOLUME_AT_FIRST if clock.volume is None else clock.volume) + step))
        return await clock.set_volume(volume)

    async def get_volume(request):
        clock = pick(request)
        if not hasattr(clock, "set_volume"):
            return web.json_response({"error": "this clock has no volume level (stock firmware)"}, status=400)
        return web.json_response({"volume": clock.volume})

    async def set_volume(request):
        """{"volume": 0..100} or {"step": +-n}: saved at once, and sent to the clock now or on its next link."""
        body = await read_body(request)
        clock = pick(request, body)
        try:
            volume = await change_volume(clock, body.get("volume"), body.get("step"))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError as e:
            return web.json_response({"error": f"not saved: {e}"}, status=500)
        return web.json_response({"volume": volume, "sent": clock.connected})

    async def add_stages(request):
        """{"name", "stages": [[label, minutes], ...] or [{"label", "minutes"}], "repeat"}"""
        body = await read_body(request)
        try:
            stages = [(s["label"], s["minutes"]) if isinstance(s, dict) else (s[0], s[1]) for s in body.get("stages", [])]
            stages = [(str(l), float(m)) for l, m in stages] * max(1, min(int(body.get("repeat") or 1), 12))
            item = await pickups.add_stages(pick(request, body), str(body.get("name", "")), stages)
        except (KeyError, IndexError, TypeError, ValueError, OverflowError) as e:
            return web.json_response({"error": f"bad stages: {e}"}, status=400)
        return web.json_response(item)

    async def book(clock, name, when, kind="pickup", day=""):
        """Add a timer, pickup, drop-off or stop. A pickup or drop-off on a later day ("tomorrow at 5")
        goes to the shop app's pickups, which puts it on the clock on its day (pickupsync), instead of
        today's clock: (None, the shop app's pickup). Anything else, or with the shop app out of reach:
        (the clock item, None). Raises ValueError for a time or day it can't read."""
        date = pickups.day_of(day)
        due = pickups.parse_when(when, day=date)
        if date == datetime.date.today() and pickups.later_day(due) and not re.fullmatch(r"\d+(?:m|s|h\d*m?)?", str(when)):
            raise ValueError(f"{when} today is already past")
        # only with a day said: a bare time already past today ("at 3", said at 3:30) stays on the clock as before
        if kind in pickupsync.SHARED and shop_url and date and pickups.later_day(due):
            body = {"name": name or ("Drop-off" if kind == "dropoff" else "Pickup"), "at": pickupsync.local_iso(due),
                    "kind": kind, "ref": f"voice-{round(due)}-{name}"[:64]}  # said twice: the same one, not two
            try:
                status, answer = await shopapp.call(shop_url, "POST", "/api/pickups", body)
            except shopapp.ERRORS as e:
                status, answer = None, {"say": str(e)}
            if status == 200 and isinstance(answer.get("pickup"), dict):
                log.info("%s for a later day, to the shop app: %s %s", kind, name, answer["pickup"].get("when"))
                return None, {**answer["pickup"], "due": due}
            log.warning("shop app didn't take the %s for a later day (HTTP %s %s): on the clock instead",
                        kind, status, answer.get("say", ""))
        return await pickups.add(clock, name, None, kind, due=due), None

    def later_reply(kind, shop):
        label = "Drop-off" if kind == "dropoff" else "Pickup"
        due = datetime.datetime.fromtimestamp(shop["due"])
        return (f"{label}, {shop['name']}, {due:%A} at {pickups.clock_time(shop['due'])}. "
                f"It's in the shop app and goes on the clock that day.")

    async def add_pickup(request):
        body = await read_body(request)
        kind = body.get("kind", "pickup")
        if (not body.get("when") or kind not in ("pickup", "dropoff", "timer", "stop")
                or (kind in ("pickup", "dropoff") and not str(body.get("name", "")).strip())):
            return web.json_response({"error": "when (and a name for pickups and drop-offs) required"}, status=400)
        try:
            item, shop = await book(pick(request, body), str(body.get("name", "")).strip(), body["when"], kind,
                                    str(body.get("day") or ""))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(item or {"shop_pickup": shop, "say": later_reply(kind, shop)})

    def find_dropoff(what="", clock_name="", item_id=""):
        """(clock, drop-off) meant: by its id on the named clock, else the one with the most of the
        words in its text (the one going off, else the soonest due; the named clock first); with words
        that match none, the only drop-off set. None if there's no telling."""
        named = clocks.get(clock_name or "")
        if item_id:
            for c in ([named] if named else clocks.values()):
                for i in c.unread.items:
                    if i["id"] == item_id and i.get("kind") == "dropoff":
                        return c, i
            return None
        now = time.time()
        words = {w for w in re.findall(r"[a-z0-9]+", what.lower()) if len(w) > 2 and w not in pickups.STOPWORDS}

        def mine(c):  # "Sam dropped off his Rhodes": the drop-offs with SAM and RHODES, else either
            found = [(c, i) for i in c.unread.items if i.get("kind") == "dropoff" and i.get("due")]
            score = {i["id"]: sum(w in f"{i['text']} {i.get('name', '')}".lower() for w in words) for _, i in found}
            best = max(score.values(), default=0)
            return [m for m in found if score[m[1]["id"]] == best] if best or not words else []

        def pick_one(found):  # one going off or overdue (latest first), else the soonest ahead
            due = [m for m in found if m[1]["due"] <= now + 15 * 60]
            return max(due, key=lambda m: m[1]["due"]) if due else min(found, key=lambda m: m[1]["due"], default=None)
        every = [m for c in clocks.values() for m in mine(c)]
        if not every and words:  # no name heard that matches: the only drop-off set is the one meant
            alone = [(c, i) for c in clocks.values() for i in c.unread.items if i.get("kind") == "dropoff" and i.get("due")]
            every = alone if len(alone) == 1 else []
        return (named and pick_one(mine(named))) or pick_one(every)

    async def dropoff_in(what="", clock_name="", item_id=""):
        """Confirm a drop-off has come in: off the clock, confirmed in the shop app. Returns the reply."""
        found = find_dropoff(what, clock_name, item_id)
        if not found:
            return "There's no drop-off like that on the clock."
        clock, item = found
        await pickupsync.arrive(clock, item)
        name = item.get("name") or "the drop-off"
        try:
            await clock.alert("voice", text=f"{{in}} IN: {name.upper()}"[:120], color=pickups.KINDS["dropoff"]["look"]["color"],
                              sound="NoneSound", priority="critical")
        except Exception as e:
            log.warning("drop-off confirm alert failed: %s", e)
        return f"Got it, {name.title()} is in." + (" Start the intake from the shop app's Today page." if shop_url else "")

    async def dropoff_arrived(request):
        """{"id"} (an unread item's) or {"what"} (words from its text): that drop-off has come in."""
        body = await read_body(request)
        say = await dropoff_in(str(body.get("what", "")), str(body.get("clock") or request.query.get("clock", "")),
                               str(body.get("id", "")))
        return web.json_response({"say": say}, status=200 if say.startswith("Got it") else 404)

    api = brain.client()
    notebook = notes.Notes()

    def from_haiku(name, args):
        """A Haiku tool call -> the same (path, body) shape clockvoice.parse returns."""
        minutes = args.get("minutes")  # a fraction for a timer in seconds
        when = (f"{int(minutes)}m" if minutes == int(minutes) else f"{round(minutes * 60)}s") if minutes else args.get("at")
        target = {"clock": args["clock"]} if args.get("clock") else {}
        if name in ("set_timer", "add_pickup", "add_dropoff") and when:
            kind = {"set_timer": "timer", "add_pickup": "pickup", "add_dropoff": "dropoff"}[name]
            label, day = args.get("label") or args.get("name") or "", "" if minutes else (args.get("date") or "")
            if kind != "timer":  # a day Haiku left in the name ("SCOTT - TOMORROW") is the day, not the name
                label, said = clockvoice.name_and_day(label)
                day = day or ("" if minutes else said)
            return "/pickup", {"kind": kind, "name": label, "when": when, **({"day": day} if day else {}), **target}
        if name == "confirm_dropoff":
            return "/dropoff/arrived", {"what": args.get("what", ""), **target}
        if name == "show_message":
            return "/notify", {"text": args["text"].upper()[:120], "color": "White", "sound": "NoneSound",
                               "priority": "critical", **target}
        if name == "set_hard_stop" and when:
            return "/pickup", {"kind": "stop", "name": args.get("label") or "", "when": when, **target}
        if name == "add_note":
            return "/note", {"text": args["text"], **target}
        if name == "cancel":
            return "/cancel", {"what": args.get("what", ""), **target}
        if name == "start_stages":
            stages = [(s.get("label", ""), s.get("minutes", 0)) for s in args.get("stages", [])]
            rounds = max(1, min(int(args.get("repeat") or 1), 12))
            stages = stages * rounds
            if rounds > 1 and stages and re.search(r"BREAK|REST|PAUSE", str(stages[-1][0]).upper()):
                stages = stages[:-1]  # repeated rounds end on the last work stage, not a break
            return "/stages", {"name": args.get("name", ""), "stages": stages, **target}
        if name == "change":
            return "/change", {k: args.get(k) for k in ("what", "new_label", "minutes", "at", "add_minutes", "move_to")} | target
        if name in ("clock_in", "clock_out"):
            return "/shopclock", {"in": name == "clock_in", "done": args.get("done", ""), **target}
        if name == "switch_job":
            return "/shopapi", {"path": "/api/clock/job", "body": {"text": args["text"]}, **target}
        if name == "wait_on_customer":
            body = {"text": args["text"], **({"days": args["days"]} if args.get("days") else {})}
            return "/shopapi", {"path": "/api/followups", "body": body, **target}
        if name == "customer_replied":
            return "/shopapi", {"path": "/api/followups/resolve", "body": {"text": args["text"]}, **target}
        if name == "clear_unread":
            return "/unread/clear", target
        if name == "confirm_checkin":
            return "/checkin", {"what": args.get("what", "")}
        if name == "marker":
            return "/marker", {"action": args.get("action", ""), "name": args.get("label", ""),
                               "ago": args.get("minutes_ago") or 0, **target}
        return None

    def set_now():
        """The timers, pickups, stops and started markers on every clock, for Haiku: the item's text (what `what`
        matches), and when it was set and for how long, so "the hour 37 timer" can be found."""
        lines, now = [], time.time()
        for clock in clocks.values():
            for i in clock.unread.items:
                if i.get("due") and i.get("kind") in pickups.KINDS and i["due"] > now - 3600:
                    set_time = i.get("time", i["due"])
                    minutes = max(0, round((i["due"] - set_time) / 60))
                    lines.append(f"- {i['text']} (on {clock.name}; due {datetime.datetime.fromtimestamp(i['due']):%H:%M}; "
                                 f"set {datetime.datetime.fromtimestamp(set_time):%H:%M} for {minutes // 60} h {minutes % 60} min)")
                elif marker.running(i):
                    lines.append(f"- {i['text']} (on {clock.name}; a started marker, started "
                                 f"{datetime.datetime.fromtimestamp(i['start']):%H:%M}, still going)")
        return "\n".join(lines)

    def locate(args):
        """(clock, item) that a change or cancel means, on whichever clock it is; the named clock first."""
        what = args.get("what") or ""
        named = clocks.get(args.get("clock") or "")
        # a check-in only when it's named ("cancel the meds"), so a bare "cancel" or "snooze" means a timer
        def mine(c):
            return [m for m in pickups.matches(c, what) if m[1].get("kind") != "checkin" or (checks and checks.said(what))]
        if named:
            found = pickups.best(mine(named))
            if found:
                return found
        return pickups.best([m for c in clocks.values() for m in mine(c)])

    async def cancel(args):
        """Clear the timer, pickup or stop meant (see locate). Returns the reply."""
        found = locate(args)
        if not found:
            what = marker.clean_name(args.get("what") or "")  # Haiku's cancel tool, for a marker it names
            if marker.words_of(what) and marker.find(list(clocks.values()), what):
                return await marker.command(list(clocks.values()), default, "cancel", what)
            return "There's nothing like that set."
        clock, item = found
        if item.get("checkin") and checks:  # off every clock, logged as skipped
            return await checks.done(key=item["checkin"], taken=False)
        clock.unread.clear(item["id"])
        await clock.refresh_ring()
        where = f" on the {clock.name} clock" if clock is not default else ""
        return f"Cancelled {item['text'].rsplit(' ', 1)[0].title()}{where}."

    async def change(args):
        """Rename, reschedule, snooze or move an existing timer, pickup or stop. Returns the reply."""
        found = locate(args)
        if not found:
            return "There's nothing like that set."
        clock, item = found
        if item["kind"] == "checkin":
            return "A check-in can only be done or skipped. It asks again every few minutes until then."
        now, due = time.time(), None
        if (args.get("add_minutes") or 0) > 0:  # "five more minutes": added, never "five minutes from now"
            base = now if item["due"] <= now else item["due"]  # going off: from now; still ahead: later
            due = base + int(args["add_minutes"]) * 60
        elif (args.get("minutes") or 0) > 0:
            due = now + int(args["minutes"]) * 60
        elif args.get("at"):
            if not re.fullmatch(r"\d{1,2}:\d{2}", args["at"].strip()):
                raise ValueError(f"I didn't catch the time {args['at']!r}")
            due = pickups.parse_when(args["at"])
        name = args["new_label"].upper()[:60] if args.get("new_label") else None
        target = clocks.get(args.get("move_to") or "")
        moving = target is not None and target is not clock
        if item["kind"] == "stages" and (due is not None or moving):
            return "A staged timer can only be renamed or cancelled. Cancel it and start it again."
        if due is None and name is None and not moving:
            return "What should I change about it?"
        if moving:
            item = await pickups.move(clock, target, item, name=name, due=due)
            return f"Moved to the {target.name} clock. {clockvoice.spoken_due(item)}"
        item = await pickups.change(clock, item, name=name, due=due)
        where = f"On the {clock.name} clock: " if clock is not default else ""
        return f"Changed. {where}{clockvoice.spoken_due(item)}"

    async def shop_clock(clock_in, done=""):
        """Clock in or out through the shop app's desk-button API (GET /api/clock, POST /api/clock/toggle).
        A clock-out with what was done goes to POST /api/clock/out {"text"}: the shop app logs it on the
        instrument's work log when the session was all on one, else keeps the words for its split page.
        It may wait on Haiku rewording the words, hence the longer wait. Either way the shop app's own
        "say" is spoken when it has one: since 2026-11-30 a clock-out logs its time at once and says where
        it went, or that it waits on the Today page. An older shop app's toggle has none, so its since and
        to_assign (every session still waiting to be split, not just this one) are put in words here."""
        if not clock_in and done.strip():
            try:
                status, answer = await shopapp.call(shop_url, "POST", "/api/clock/out", {"text": done.strip()},
                                                    timeout=40)
            except shopapp.ERRORS:
                return "I couldn't reach the shop app. Check the clock there before trying again."
            if 200 <= status < 300 and answer.get("say"):
                return str(answer["say"])
            if status != 404:  # an older shop app without it toggles below, without the words
                return "The shop app couldn't clock out."
        status, state = await shopapp.call(shop_url, "GET", "/api/clock")
        if status == 404:
            return "The shop app doesn't have the clock in and out feature yet."
        if status != 200 or "clocked_in" not in state:
            return "The shop app gave an answer I don't understand."
        if state["clocked_in"] == clock_in:
            since = f", since {state['since']}" if clock_in and state.get("since") else ""
            return f"You're already clocked {'in' if clock_in else 'out'}{since}."
        # a clock-out's toggle logs the session's time too, so it gets the same wait as /api/clock/out
        status, state = await shopapp.call(shop_url, "POST", "/api/clock/toggle", timeout=40)
        if not 200 <= status < 300:
            return "The shop app couldn't change the clock."
        say = state.get("say")
        if isinstance(say, str) and say.strip():  # "Clocked in.", or where this clock-out's time went
            return say.strip()
        if clock_in:  # an older shop app, without "say"
            return f"Clocked in at {state['since']}." if state.get("since") else "Clocked in."
        return "Clocked out. Split the time in the shop app." if state.get("to_assign") else "Clocked out."

    async def voice(request):
        """A spoken command: instant patterns first, Claude Haiku for anything looser. Replies
        with a sentence to say back."""
        body = await read_body(request)
        text = str(body.get("text", "")).strip()
        parsed, via = (checks and checks.parse(text)) or clockvoice.parse(text, list(clocks)), "pattern"
        if parsed and parsed[0] == "/marker" and not marker.meant(list(clocks.values()), parsed[1]):
            parsed = None  # "the dishes are done": no marker by that name, so it's Haiku's
        if parsed:
            path, args, reply = parsed
        else:
            via = "haiku"
            understood = await brain.understand(api, text, list(clocks), set_now(),
                                                [e["name"] for e in checks.entries] if checks else ())
            if understood is None:
                return web.json_response({"reply": "Sorry, I didn't get that clock command.", "via": "none"})
            if understood[0] == "reply":
                return web.json_response({"reply": understood[1], "via": via})
            log.info("haiku: %s %s", understood[1], understood[2])
            action = from_haiku(understood[1], understood[2])
            if not action:
                return web.json_response({"reply": "Sorry, I didn't catch when.", "via": via})
            (path, args), reply = action, None
        request_clock = args.get("clock") or ""  # change and cancel search every clock, this one first
        clock = pick(request, args)
        args.pop("clock", None)
        try:
            if path == "/shopclock":
                if not shop_url:
                    reply = "There's no shop app set up in the config."
                else:
                    reply = await shop_clock(args["in"], args.get("done", ""))
                    if reply.startswith("Clocked"):
                        await clock.alert("voice", text="{clock} " + ("CLOCKED IN" if args["in"] else "CLOCKED OUT"),
                                          color="White", sound="NoneSound", priority="critical")
            elif path == "/shopapi":
                if not shop_url:
                    reply = "There's no shop app set up in the config."
                else:
                    status, answer = await shopapp.call(shop_url, "POST", args["path"], args["body"])
                    ok = 200 <= status < 300 and answer.get("ok", True) is not False
                    if status == 404:
                        reply = "The shop app doesn't have that feature yet."
                    else:
                        reply = str(answer.get("say") or ("Done." if ok else "The shop app said no."))
                    if ok and args["path"] == "/api/followups/resolve":
                        due_now = await shopapp.due(shop_url)  # take the resolved nag off the clock now
                        if due_now is not None:
                            shopapp.prune(default, due_now)
            elif path == "/checkin":
                reply = await checks.done(args.get("what", "")) if checks else "There are no check-ins set up."
            elif path == "/dropoff/arrived":
                reply = await dropoff_in(args.get("what", ""), request_clock)
            elif path == "/checkin/ask":
                reply = checks.status(args.get("what", "")) if checks else "There are no check-ins set up."
            elif path == "/marker":
                reply = await marker.command(list(clocks.values()), clock, args.get("action", ""), args.get("name", ""),
                                             ago=args.get("ago") or 0, at=args.get("at") or "")
            elif path == "/note":
                notebook.add(args["text"])
                await clock.alert("voice", text="{sun} NOTED", color="Aqua", anim="Pulse", sound="NoneSound",
                                  priority="critical")
                reply = "Noted."
            elif path == "/stages":
                item = await pickups.add_stages(clock, args.get("name", ""), args["stages"])
                reply = clockvoice.spoken_due(item)
            elif path == "/change":
                reply = await change({**args, "clock": request_clock})
            elif path == "/cancel":
                reply = await cancel({**args, "clock": request_clock})
            elif path == "/pickup":
                item, shop = await book(clock, args.get("name", ""), args["when"], args.get("kind", "pickup"),
                                        args.get("day", ""))
                reply = clockvoice.spoken_due(item) if item else later_reply(args.get("kind", "pickup"), shop)
            elif path == "/notify":
                await clock.alert("voice", **args)
                reply = reply or "On the clock."
            elif path == "/volume":
                volume = await change_volume(clock, args.get("volume"), args.get("step"))
                reply = f"Volume {volume} percent." + ("" if clock.connected else " It goes to the clock when it's back.")
            else:
                clock.unread.clear()
                await clock.refresh_ring()
                reply = reply or "Cleared."
                if any(i.get("kind") == "checkin" for i in clock.unread.items):
                    reply += " Check-ins stay until they're done."
                going = marker.markers(clock)  # a clear-all leaves them going
                if going:
                    reply += f" {marker.called(going[0]).capitalize()} keeps going." if len(going) == 1 \
                        else " The started markers keep going."
                try:  # the clock shows it heard, with the same look as a confirmed check-in; the list is cleared either way
                    await clock.alert("voice", text="{smiley} CLEARED", color="Lime", anim="Pulse", sound="NoneSound",
                                      priority="critical")
                except Exception as e:
                    log.warning("clear confirm alert failed: %s", e)
        except ValueError as e:
            return web.json_response({"reply": f"Sorry, {e}.", "via": via})
        except shopapp.ERRORS:
            return web.json_response({"reply": "The shop app isn't answering.", "via": via})
        except Exception:
            log.exception("voice command failed: %r", text)
            return web.json_response({"reply": "The clock isn't answering.", "via": via})
        if clock is not default and path not in ("/change", "/cancel", "/checkin", "/checkin/ask", "/dropoff/arrived"):  # those say where
            reply = f"{clock.name.capitalize()} clock: {reply}"
        log.info("voice (%s): %r -> %s", via, text, reply)
        return web.json_response({"reply": reply, "via": via})

    async def marker_api(request):
        """{"action": "start", "name", "ago" (minutes) or "at" (9:15)}, {"action": "check" / "done" / "cancel", "id"
        or "name"} or {"action": "list"}: the panel's Started box. Answers {"say"} with what the spoken reply would
        be; 404 when there's no such marker."""
        body = await read_body(request)
        clock = pick(request, body)
        try:
            say = await marker.command(list(clocks.values()), clock, str(body.get("action", "")),
                                       str(body.get("name", "")), str(body.get("id", "")),
                                       ago=body.get("ago") or 0, at=str(body.get("at") or ""))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        if say.startswith("There's no"):
            return web.json_response({"say": say, "error": say}, status=404)
        return web.json_response({"say": say})

    async def time_log(request):
        """The time log, newest first: {"entries": [{id, name, clock, start, done, end}]} (marker.TimeLog); at most
        ?limit= of them (100)."""
        try:
            limit = max(1, min(int(request.query.get("limit", 100)), marker.MAX_LOG))
        except ValueError:
            return web.json_response({"error": "limit must be a number"}, status=400)
        return web.json_response({"entries": marker.logbook().entries[::-1][:limit]})

    async def list_notes(request):
        return web.json_response(notebook.items)

    async def change_note(request):
        body = await read_body(request)
        if body.get("text") and not body.get("id"):
            return web.json_response(notebook.add(str(body["text"])))
        found = notebook.update(body.get("id"), done=body.get("done"), delete=bool(body.get("delete")))
        return web.json_response({"ok": found}, status=200 if found else 404)

    async def get_nudges(request):
        return web.json_response(pick(request).nudges.values)

    async def set_nudges(request):
        body = await read_body(request)
        clock = pick(request, body)
        changes = {k: v for k, v in body.items() if k != "clock"}
        try:
            if "snooze_minutes" in changes:  # the panel's snooze buttons; 0 = unsnooze, -1 = rest of today
                changes["snooze_until"] = nudges.snooze_until(int(changes.pop("snooze_minutes")))
            values = clock.nudges.update(changes)
        except (ValueError, TypeError) as e:
            return web.json_response({"error": str(e)}, status=400)
        log.info("%s: nudges: %s", clock.name, changes)
        return web.json_response(values)

    async def get_checkins(request):
        return web.json_response(checks.json() if checks else {"checkins": [], "from": "config", "clocks": list(clocks)})

    async def set_checkins(request):
        """{"checkins": [{name, text, times ["HH:MM"], words, clocks, sound, on}], "rev"}: replaces them all, kept in
        checkins.json from then on (config.toml's [[checkins]] no longer count). Takes effect at once. rev, from
        GET /checkins, is optional: if another panel saved since, nothing changes and the answer is 409."""
        body = await read_body(request)
        if checks is None:
            return web.json_response({"error": "check-ins aren't running"}, status=503)
        try:
            gone = await checks.update(body.get("checkins"), body.get("rev"))
        except checkins.Stale as e:
            return web.json_response({"error": str(e)}, status=409)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except (TypeError, AttributeError):
            return web.json_response({"error": "the reminders aren't in the right shape"}, status=400)
        except OSError as e:
            return web.json_response({"error": f"couldn't save: {e.strerror or type(e).__name__}"}, status=500)
        return web.json_response({**checks.json(), "taken_off": gone})

    async def get_screens(request):
        return web.json_response(pick(request).screens.json())

    async def set_screens(request):
        """{"status", "forecast", "schedule", "animation", "screensaver", "claude", "words": true or false}; each screen's watcher puts
        it on or takes it off the clock within half a minute (later if an alert is showing)."""
        body = await read_body(request)
        clock = pick(request, body)
        try:
            changes = clock.screens.update({k: v for k, v in body.items() if k != "clock"})
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError as e:
            return web.json_response({"error": f"couldn't save: {e}"}, status=500)
        log.info("%s: screens: %s", clock.name, changes)
        return web.json_response(clock.screens.json())

    async def get_calendars(request):
        return web.json_response(pick(request).calendars.json())

    async def set_calendars(request):
        """{"add": {"name", "url"}}: the secret iCal address is read once to check it's a calendar, then kept
        on this machine only; or {"remove": id}. Returns the clock's calendars by name and host, never an address."""
        body = await read_body(request)
        clock = pick(request, body)
        cals = clock.calendars
        try:
            if isinstance(body.get("add"), dict):
                name, url = cals.check(body["add"].get("name"), body["add"].get("url"))
                try:
                    events = await calwatch.check(url)
                except Exception as e:
                    return web.json_response({"error": f"couldn't read a calendar there: {calwatch.why(e)}"}, status=400)
                entry = cals.add(name, url)
                cals.status[entry["id"]] = {"events": len(events), "error": None, "fetched": time.time()}
                log.info("%s: calendar %r added, %d events in the next 24 h", clock.name, name, len(events))
            elif isinstance(body.get("remove"), str):
                name = cals.name(body["remove"])
                cals.remove(body["remove"])
                log.info("%s: calendar %r removed", clock.name, name)
            else:
                return web.json_response({"error": 'send {"add": {"name", "url"}} or {"remove": id}'}, status=400)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except KeyError:
            return web.json_response({"error": "no such calendar on this clock"}, status=404)
        except OSError as e:
            return web.json_response({"error": f"couldn't save: {e.strerror or type(e).__name__}"}, status=500)
        return web.json_response(cals.json())

    async def get_message(request):
        clock = pick(request)
        return web.json_response(clock.message.json(ringwords.soon(clock, time.time())))

    async def set_message(request):
        """{"top", "bottom", "top_color", "bottom_color", "minutes"}: words for the words screen, in place of
        the words source's until the minutes are up (0: until cleared); or {"clear": true} to take them off.
        The screen's watcher draws them within half a minute; the clock shows them when it comes round."""
        body = await read_body(request)
        clock = pick(request, body)
        try:
            if body.get("clear") is True:
                clock.message.clear()
            else:
                clock.message.show(**{k: body[k] for k in ("top", "bottom", "top_color", "bottom_color", "minutes") if k in body})
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(clock.message.json(ringwords.soon(clock, time.time())))

    async def act(clock, item, action):
        """A laptop pop-up's button (desktop.py): what the panel's button does. item: the unread item the pop-up is
        about, None once it's gone (and for a nudge's). Returns the answer, as the panel would show it."""
        if action in ("snooze", "today"):
            clock.nudges.update({"snooze_until": nudges.snooze_until(60 if action == "snooze" else -1)})
            log.info("%s: nudges snoozed from a pop-up (%s)", clock.name, action)
            return "Nudges snoozed for an hour." if action == "snooze" else "Nudges are off for the rest of today."
        if item is None:
            return "That's already off the clock."
        if action == "arrived":
            return await dropoff_in(clock_name=clock.name, item_id=item["id"])
        if action in ("took", "skip"):
            if not (checks and item.get("checkin")):
                return "There's no check-in like that."
            return await checks.done(key=item["checkin"], taken=action == "took")
        if action in ("done", "stop"):  # a marker's Done ("stop": a stopwatch's pop-up from before the markers)
            return await marker.command(list(clocks.values()), clock, "done", item_id=item["id"])
        if action in ("clear", "cancel"):  # Dismiss, Done, Picked up; a timer's or hard stop's Cancel: the panel's Clear
            if action == "cancel" and item.get("kind") not in ("timer", "stages", "stop"):  # a pickup's would cancel it in the shop app
                raise ValueError(f"no Cancel for a {item.get('kind') or item.get('source')}")
            clock.unread.clear(item["id"])
            clock.wake()
            await clock.refresh_ring()
            return f"{'Cancelled' if action == 'cancel' else 'Off the clock'}: {desktop.plain(unread.shown(item))}."
        raise ValueError(f"no button {action!r}")

    if desk is not None:
        desk.act = act
    for c in clocks.values():  # our firmware's side button answers what's on it as the pop-ups' buttons do
        for z in [c] * (getattr(c, "kind", "") == zclock.ZClock.kind) + getattr(c, "mirrors", []):
            z.act = act

    async def options(request):
        from glance import ICONS
        return web.json_response({"colors": list(pb.Color.keys()), "animations": list(pb.Animation.keys()),
                                  "sounds": list(pb.Sound.keys()), "priorities": list(PRIORITIES),
                                  "icons": list(ICONS), "ring_font": ringwords.FONT})

    async def panel(request):
        return web.FileResponse(PANEL)

    async def sound_switch(request):  # the clock's sound on/off alone, for a frame in another page (Greg's dashboard)
        return web.FileResponse(SOUND_SWITCH, headers={"Content-Security-Policy": frame_ancestors})

    app = web.Application(middlewares=[password_check()])
    app.add_routes([web.post("/notify", notify), web.post("/sound", play_sound), web.get("/status", status),
                    web.get("/unread", list_unread), web.post("/unread/clear", clear_unread),
                    web.get("/settings", get_settings), web.post("/settings", set_settings),
                    web.get("/options", options), web.post("/pickup", add_pickup), web.post("/dropoff/arrived", dropoff_arrived), web.post("/stages", add_stages), web.post("/marker", marker_api), web.get("/timelog", time_log), web.post("/voice", voice), web.get("/nudges", get_nudges), web.get("/notes", list_notes), web.post("/notes", change_note), web.post("/nudges", set_nudges), web.get("/checkins", get_checkins), web.post("/checkins", set_checkins), web.get("/screens", get_screens), web.post("/screens", set_screens), web.get("/calendars", get_calendars), web.post("/calendars", set_calendars), web.get("/message", get_message), web.post("/message", set_message), web.get("/mute", get_mute), web.post("/mute", set_mute), web.get("/volume", get_volume), web.post("/volume", set_volume), web.get("/sound-switch", sound_switch), web.get("/", panel)])
    return app


def claude_mode(name, section):
    """A clock's claude setting (claudeask.py): True, "dry", or None for off; anything else is "dry"."""
    mode = section.get("claude")
    if mode in (None, False, True, "dry"):
        return mode or None
    log.warning("%s: claude should be true, false or \"dry\", not %r: taking it as \"dry\"", name, mode)
    return "dry"


async def supervised(label, start):
    """Run a watcher forever: if it crashes, log it and start it again, so one bad email, event or
    setting can't silently switch a feature off. A watcher that returns is done."""
    while True:
        try:
            return await start()
        except Exception:
            log.exception("%s crashed; restarting in 30 s", label)
            await asyncio.sleep(30)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = config.load()
    stock = [n for n, c in cfg["clocks"].items() if c.get("kind", "glance") != zclock.ZClock.kind]
    # stock clocks read our time from this server; our firmware's clocks are told it (zclock.py)
    time_server = await start_time_server() if stock else None  # keep a reference so it stays registered
    clocks, tasks = {}, []
    for name, c in cfg["clocks"].items():
        if c.get("kind", "glance") == zclock.ZClock.kind:
            clock = clocks[name] = zclock.ZClock(name, c["address"], c.get("quiet_hours", zclock.QUIET_HOURS), gtd=c.get("gtd"))
            clock.nudges = nudges.Settings(name, c.get("nudges"))
            clock.screens = screens.Screens(name, c)  # the panel's switches; zshows plays the Screensaver and Words ones
            clock.calendars = calendars.Calendars(name, c)
            clock.message = ringwords.Message(name)
            watchers = {"connection": clock.keep_connected, "messages": clock.sync_loop, "power": clock.power_loop,
                        "pickups": lambda clock=clock: pickups.watch(clock),
                        "nudges": lambda clock=clock: nudges.watch(clock),
                        "markers": lambda clock=clock: marker.watch(clock),  # their end after hours, and the time log
                        "calendar": lambda clock=clock: calwatch.watch(clock),
                        "rings": clock.rings_loop}  # 0.14's own rings; waits on an older firmware
            clock.shop_url = cfg.get("shop_app", {}).get("url")
            clock.brightness = zclock.brightness_byte(name, c.get("brightness"))
            clock.forecast_cfg = c.get("forecast")
            clock.todo_cfg = c.get("todo")
            if "mail" in c:
                watchers["mail"] = lambda clock=clock, c=c: mailwatch.watch(clock, c["mail"])
            if "texts" in c:
                watchers["texts"] = lambda clock=clock, c=c: textwatch.watch(clock, c["texts"])
            if c.get("gtd"):
                watchers["gtd"] = clock.gtd_loop
            if "words" in c:
                watchers["words source"] = lambda clock=clock, c=c: ringwords.follow(clock, c["words"])
            watchers["shows"] = lambda clock=clock, c=c: zshows.watch(clock, c.get("forecast"), c.get("open"))
            if claude_mode(name, c):
                watchers["claude"] = lambda clock=clock, mode=claude_mode(name, c): claudeask.watch(clock, mode)
            if not tasks and cfg.get("shop_app", {}).get("url"):
                watchers["followups"] = lambda clock=clock: shopapp.watch_followups(clock, cfg["shop_app"])
            tasks += [asyncio.create_task(supervised(f"{name} {label}", start)) for label, start in watchers.items()]
            continue
        clock = clocks[name] = Clock(name, c["address"])
        clock.nudges = nudges.Settings(name, c.get("nudges"))
        clock.screens = screens.Screens(name, c)
        clock.claude_tracker = claudeface.tracker(c)
        clock.calendars = calendars.Calendars(name, c)
        clock.message = ringwords.Message(name)
        watchers = {"connection": clock.keep_connected, "resync": clock.resync,
                    "start drop": lambda clock=clock: losttime.after_start(clock), "lost time": lambda clock=clock: losttime.watch(clock),
                    "replay": lambda clock=clock: unread.replay(clock),
                    "pickups": lambda clock=clock: pickups.watch(clock), "nudges": lambda clock=clock: nudges.watch(clock),
                    "markers": lambda clock=clock: marker.watch(clock),
                    "marker screen": lambda clock=clock: statusring.watch(
                        clock, marker.screen, marker.screen_bytes, marker.SCREEN_SLOT, "marker screen", None),
                    "ring": lambda clock=clock: statusring.watch(clock), "schedule": lambda clock=clock: schedulering.watch(clock),
                    "animation": lambda clock=clock: animscreen.watch(clock),
                    "screensaver": lambda clock=clock: screensaver.watch(clock), "words": lambda clock=clock: ringwords.watch(clock),
                    "claude": lambda clock=clock: claudeface.watch(clock)}
        if "mail" in c:
            watchers["mail"] = lambda clock=clock, c=c: mailwatch.watch(clock, c["mail"])
        if "texts" in c:
            watchers["texts"] = lambda clock=clock, c=c: textwatch.watch(clock, c["texts"])
        if "words" in c:
            watchers["words source"] = lambda clock=clock, c=c: ringwords.follow(clock, c["words"])
        watchers["calendar"] = lambda clock=clock: calwatch.watch(clock)  # calendars can be added on the panel
        # without a [forecast] section it only makes sure no forecast is left on the clock
        watchers["forecast"] = lambda clock=clock, c=c: forecast.watch(clock, c.get("forecast") or {})
        if not tasks and cfg.get("shop_app", {}).get("url"):  # follow-up nags go to the first clock
            watchers["followups"] = lambda clock=clock: shopapp.watch_followups(clock, cfg["shop_app"])
        tasks += [asyncio.create_task(supervised(f"{name} {label}", start)) for label, start in watchers.items()]
    mirrors = []  # clocks on our firmware that show another clock's list and alerts (zclock.py)
    for name, m in (cfg.get("mirrors") or {}).items():
        owner = clocks.get(m.get("of") or next(iter(clocks)))
        if not m.get("address") or name in clocks or not isinstance(owner, Clock):
            log.warning("mirrors.%s needs an address, a name no clock has, and a stock clock as its 'of'; left off", name)
            continue
        mirror = zclock.ZClock(name, m["address"], m.get("quiet_hours", zclock.QUIET_HOURS), owner=owner, gtd=m.get("gtd"))
        owner.mirrors.append(mirror)
        mirror.brightness = zclock.brightness_byte(name, m.get("brightness"))
        mirrors.append(mirror)
        mirror.todo_cfg = m.get("todo") or cfg["clocks"][owner.name].get("todo")
        # light shows and words round the rings, by the shown clock's Screensaver and Words switches; its weather
        weather = m.get("forecast") or cfg["clocks"][owner.name].get("forecast")
        watchers = {"connection": mirror.keep_connected, "messages": mirror.sync_loop,
                    "shows": lambda mirror=mirror, weather=weather: zshows.watch(mirror, weather)}
        if mirror.gtd:
            watchers["gtd"] = mirror.gtd_loop
        if claude_mode(name, m):
            watchers["claude"] = lambda mirror=mirror, mode=claude_mode(name, m): claudeask.watch(mirror, mode)
        tasks += [asyncio.create_task(supervised(f"{name} {label}", start)) for label, start in watchers.items()]
        log.info("%s shows the %s clock", name, owner.name)
    checks = checkins.Checkins(cfg.get("checkins", []), clocks)  # daily check-ins, across all clocks; set on the panel too
    for clock in clocks.values():
        if isinstance(clock, zclock.ZClock):  # the check-ins coming up go on 0.14's agenda
            clock.checkins = checks
    tasks.append(asyncio.create_task(supervised("check-ins", lambda: checkins.watch(checks))))
    if cfg.get("shop_app", {}).get("url"):  # pickups both ways with the shop app, across all clocks
        tasks.append(asyncio.create_task(supervised("pickup sync", lambda: pickupsync.watch(clocks, cfg["shop_app"]["url"]))))
    if cfg.get("desktop", {}).get("popups", True):  # what comes to the clocks pops up on this desktop too, with buttons
        desktop.desk = desktop.Desk(clocks)
        desktop.desk.linked.update((m.name, m) for m in mirrors)
        tasks.append(asyncio.create_task(supervised("desktop", desktop.desk.run)))
        tasks += [asyncio.create_task(supervised(f"{name} link warning", lambda clock=clock: desktop.watch_link(clock)))
                  for name, clock in [*clocks.items(), *((m.name, m) for m in mirrors)]]
    runner = web.AppRunner(make_app(clocks, cfg.get("shop_app", {}).get("url"), checks, desktop.desk,
                                    sound_switch.get("framed_by") if isinstance(sound_switch := cfg.get("sound_switch"), dict) else None))
    await runner.setup()
    port = cfg.get("port", 8740)
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("clocks %s; listening on port %d (network requests need the panel password)", ", ".join(clocks), port)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
