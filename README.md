# glance-dashboard

A cloudless bridge that brings the Glance Clock (a smart wall clock whose company and app are gone) back to life as a
workshop dashboard, on its **stock firmware**, over Bluetooth LE. No app, no cloud account. (We've since
written [firmware of our own](#our-own-firmware-for-the-clock-experimental) for it too.)

It turns the clock into the thing it was always meant to be: a glanceable display for what needs
you right now, and a nudge out of hyperfocus when time's running out.

Made by [The Key & Cable Company](https://keyandcable.com), a vintage synth and keyboard repair shop,
for its own workbench.

The Bluetooth protocol was reverse-engineered by **Hypfer** in
[Hypfer/glance-clock](https://github.com/Hypfer/glance-clock) (WTFPL). `glance/glance.proto` is a copy
of his `Glance.proto`, fixed so `protoc` accepts it. Everything here builds on that work.

## What it does

- **Alerts** on the 32×8 display and the four 48-LED rings: text, built-in icons, color, animation, sound,
  priority. Long text is split into pieces the clock shows in turn. The clock reads text as UTF-8 and draws
  ASCII, every Latin-1 letter (À-ÿ), ° € ¢ £ and its icons; other letters lose their accents (ł as l),
  curly quotes and dashes go as straight ones, and emoji are left out. The panel's play button plays a sound on the clock.
- **Sources**, per clock: new emails in a Thunderbird inbox matching subject rules; desktop notifications
  from chosen people (e.g. texts via Google Messages for Web); Google Calendar events (15 min, 5 min, now)
  from any number of calendars, added and removed on the panel; anything that can `curl` (a Claude Code
  hook is in `contrib/`).
- **Timers, pickups, drop-offs and hard stops**, with the clock's own **ring countdown**. A hard stop nags at
  30, 15 and 5 minutes, then repeats "STOP NOW" every 5 minutes for half an hour unless cleared. A drop-off
  (someone bringing an instrument in) is green with the Hello sound, and after its time asks again every
  10 minutes for an hour until it's confirmed come in ("hey glance, Sam dropped off the Rhodes", or Arrived
  on the panel).
- **Light flash** for anything due now (a timer, pickup or stop going off, a calendar event starting): all
  four rings flash red and white for 3 seconds before the text. `/notify` takes `"flash": true` too.
- **Schedule ring**: the next 11 hours of calendar events (aqua), pickups (gold), drop-offs (green) and hard stops (red) as
  blocks around the dial at their times, drawn by the clock's own appointments display. It stops at
  midnight.
- **Staged timers** on the clock's own multi-interval timer: each stage counts down on the ring with its
  label on the text line. Cap reforming ("50V 15 → 75V 15 → 100V 15 → 120V 15"), glue-ups, burn-in,
  lacquer coats, or focus rhythms ("hey glance, focus" = WORK 25 / BREAK 5, four rounds ending on WORK).
  Presets on the panel. Up to 20 stages and 24 hours; labels up to 24 characters. A running staged timer
  takes the ring ahead of other countdowns (their alerts still fire), alerts once at the end, and can be
  renamed or cancelled but not moved.
- **Started markers and a time log** ("hey glance, started the burn-in on the Juno", "... ten minutes ago",
  "how long since I started the Juno burn-in?", "the Juno burn-in is done", "what did I start today?", or
  the panel's Started box): a mark on the clock for something that has started, and a log of when each
  one started and was done. The clock's own timer only counts down, so the clock's real minute hand does
  the counting: the status ring lights the stretch from where the minute hand stood at the start up to
  just behind it, a light every 75 seconds, a full ring an hour, and a pip for each whole hour; a text
  screen gives the newest one's minutes ("23 MIN", "1H 05M"). Two show at once, each on its own ring in
  its own colour; more wait on the list and in the replay. The start plays the Rise sound and shows
  "JUNO BURN-IN STARTED" (said now, it counts from that sound); done shows how long it ran once and keeps
  it in the log (`timelog.json`); cancel takes it off the log too. Everything else on the clock goes on as
  usual. A running one stays through a clear-all and ends itself after 72 hours. One per name. The
  stopwatch's words ("start a stopwatch", "stop the stopwatch") start and finish one called STOPWATCH.
- **Forecast graph**: the next 24 hours of humidity, temperature or chance of rain drawn around the ring
  by the clock's own forecast display, with the current value on the text line (US National Weather
  Service, or Open-Meteo for non-commercial use elsewhere). It's on the clock part of the time, by
  default 2 minutes in every 10 (`every_minutes`, `show_minutes`; `every_minutes = 0` for always).
- **Unread list** that replays silently every 5 minutes until cleared.
- **Status ring**, always on under the clock's time and date: one colored segment per unread item on the
  outer ring (the oldest 12; the oldest one pulses) and, while break reminders are on, your current active
  stretch growing toward the break nudge on the inner ring; the started markers on the two rings between.
  It steps aside for alerts.
- **Animation screen**: the clock's own fire animation over its time while a burn-in runs (a timer or
  staged timer with "burn" in its name or any stage), and a holiday animation on holidays.
- **Screensaver** (off unless switched on): something different each time its screen comes round: the
  clock's own animations (fire, flowers, fan, wheel, sun, storm, clouds) in changing colours; rain, snow
  and fog; drawn ones where every LED has its own colour (a rainbow with a wave over it, confetti, a
  sweep, a rainbow painting itself in).
- **Claude's face** (with a session tracker set up, see `config.example.toml`): an emoji face on the
  rings for your Claude Code sessions, a different one from its mood's set every minute: red (dizzy,
  frowning, crying, sobbing) when a turn died on an error; wide-eyed, frowning, teary or looking round for
  you when one waits on you; happy (a winking smile, a grin, laughing, heart or star eyes, tongue out,
  sunglasses, blushing) when one finished since you last looked; busy (eyes looking around, sunglasses on,
  tongue out in concentration) while they work; and eyebrows of pips, one for each session that needs
  you and you haven't looked at yet (errors and waiting ones over the left eye, finished ones over the
  right). Nothing to show, no screen.
- **Words on the rings**: a screen of two lines drawn in letters round the four rings (a 3×4 font, about
  6 letters a half; the bottom line is turned over so it reads upright). It says what a words source says:
  a command of your own, run every few minutes, that prints the few words that matter (your next to-do,
  say; see `config.example.toml`). A pickup or hard stop due within the hour goes before it (JUNO / 3:30),
  and words typed on the panel before both, for the minutes you pick or until you clear them. Nothing to
  say, no screen.
- **Screens**: the clock shows its time and date, the status ring, the forecast, the schedule ring, the
  animation screen, the screensaver, Claude's face and the words in turn, about 15 seconds each (the clock
  picks the next one, often the same one again). Switch each of the last seven on or off per clock on the
  panel (it's kept in `screens-<name>.json`); `status_ring = false`, `schedule_ring = false`,
  `animation_screen = false`, `screensaver = true` or `words_screen = false` in a clock's section only sets
  where it starts. While a started marker runs, its text screen joins them.
- **Hyperfocus nudges**: a break reminder after a long stretch of keyboard/mouse activity, wrap-up and
  closing-time nudges. Snooze from the panel.
- **Voice**: `clockvoice.py` takes a transcribed sentence ("Sam's swinging by for the Juno after lunch").
  Common phrasings are matched instantly; anything looser goes to Claude Haiku with a small set of tools:
  timers, pickups, hard stops, staged timers, started markers, messages, notes, changing what's set ("rename the 8:53 timer to bake",
  "push Sam back to 3", "five more minutes", "move that to the kitchen clock"), cancelling, clearing,
  and, with an optional shop app,
  clocking in and out, the job you're on now, and waiting-on-customer follow-ups. Hook it to whatever dictation you use; it prints the reply and speaks it with
  `$GLANCE_SAY` (default `~/.local/bin/say-aloud`) if that command exists.
- **Notes to self** ("note: order more 2.2k resistors") kept as a checklist.
- **Several clocks** by name, each with its own sources, unread list and settings.
- **Web control panel** at `http://localhost:8740/`, optionally reachable from your phone with a password.
- **Desktop pop-ups** with buttons for what comes to the clocks (`desktop.py`): a pickup's Picked up, a
  drop-off's Arrived, a check-in's Took it or Skip, a timer's or hard stop's Cancel and then Done, a started marker's Done,
  Dismiss for mail and calendar events, Snooze for nudges. A button does what the panel's does; a pop-up
  closes by itself when its item leaves the clock. Any notification server that has buttons (here xfce4-notifyd).
  A clock with no Bluetooth link for 15 minutes gets a pop-up too, up until it's back.
- Keeps the clock's time set (it asks the connected computer for the time; the bridge answers).

## Requirements

- Linux with BlueZ ≥ 5.50 (`bluetoothctl`) and a Bluetooth LE adapter. Python ≥ 3.11.
  Developed on Debian 12 with BlueZ 5.66.
- For text alerts from desktop notifications: `dbus-monitor` (Debian: `dbus-bin`).
- For break nudges: an X11 session and libXss (Debian: `libxss1`). The bridge uses `$DISPLAY`, or `:0` when
  it has none (a user service started at boot), read by a short-lived helper process every 30 s; with no
  desktop (before login, after logout) it counts only `$GLANCE_VOICE_FILE`.
- For loose voice phrasing: an Anthropic API key (`anthropic_api_key` file or `ANTHROPIC_API_KEY`).

## Setup

```bash
git clone https://github.com/keyandcableco/glance-dashboard ~/glance-clock && cd ~/glance-clock
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.toml config.toml   # then edit
```

### Pairing (the fiddly part)

1. **Power-cycle the adapter first.** Scans can miss the clock entirely until you do:
   `bluetoothctl` → `power off`, `power on`, `agent on`, `default-agent`, `menu scan`, `transport le`, `back`, `scan on`.
2. The clock shows up as `GlanceClock`. **Press the clock's button** (it shows a clock-and-phone animation),
   then **immediately** `pair <address>`. Wait too long and you get `ConnectionAttemptFailed`. The clock
   then shows a **6-digit passkey** on its face and `bluetoothctl` asks for it: type it in.
3. **The passkey matters** (`bluetoothctl`'s default agent asks for it, as does `agent KeyboardDisplay`).
   A pairing without it (`agent NoInputNoOutput`, or a
   one-line `bluetoothctl pair`) links, and the clock even reads the time, but the first command drops the
   link, so the bridge connects and disconnects every few seconds. If that happens: `remove <address>` and
   pair again with the passkey. Then `trust <address>`.
4. Put the address in `config.toml`.

### Settings worth checking on a used clock

- **Permanent Do Not Disturb** (hidden setting) silently swallows every alert. Turn it off:
  `.venv/bin/python set_setting.py permanentDND false`
- **Brightness**: the low byte of `displayBrightness` is a fixed level; 0 means the light sensor (dim).
  Set it on the panel.
- **Night mode** dims the clock and hides the hour dots; **quiet hours** hold back all but critical alerts.
  Both are on the panel.
- **Sound** has no volume level, and the clock's own `permanentMute` doesn't silence it: the panel's Mute
  switch is the bridge's, sending alerts without sound.

### Firmware (after a factory reset)

The bridge was built on firmware **1.6.7** (hardware 6.1). A factory reset (hold reset + Power, let go of
reset, keep Power held until the LED pattern changes) wipes the pairing and settings and puts the clock back
on its factory firmware (1.4.47 here), which refuses several screens with error 0x84. `glance_dfu.py` puts a
firmware package back from Linux over Bluetooth, with no phone or Nordic dongle (Nordic Secure DFU through
BlueZ and bleak). The packages are Glance's own, signed by Glance (the clock takes nothing else), in
[Hypfer's glance-clock-assets](https://github.com/Hypfer/glance-clock-assets/tree/master/firmwares);
1.6.7 for hardware 6.1 is `glance_firmware_full_0601029A0012008c01060007.zip`.

The clock must be paired (with the passkey, above). Pick a package whose file name (after
`glance_firmware_full_`) starts like the software id `check` shows for your clock: `0601029A` is hardware 6.1;
the bootloader checks the hardware version in a package's signed init packet and refuses one for other
hardware.

```bash
systemctl --user stop glanced            # the bridge holds the link (one started by hand: stop it yourself)
.venv/bin/python glance_dfu.py check     # hardware, firmware, software id; writes nothing
.venv/bin/python glance_dfu.py info glance_firmware_full_0601029A0012008c01060007.zip   # what's in it
.venv/bin/python glance_dfu.py flash glance_firmware_full_0601029A0012008c01060007.zip --yes   # on USB power
systemctl --user start glanced
```

It asks the clock's app to restart into its bootloader (which shows up as `DfuTarg` at the clock's address
+ 1, the dots flashing), sends the SoftDevice and bootloader, then the app, each checked by CRC before it's
kept, and the clock restarts on the new firmware. On 1.4.47 a clock that has just lost its link may need a
short press of its button before it takes a new one. A run that stops part way can be run again: it finds
the clock still in its bootloader and picks up where it stopped. Seen once, 1.4.47 to 1.6.7: about two
minutes, pairing and settings kept. Settings written while on 1.4.47 may lack fields 1.6.7 requires; if the
panel's settings then fail with "missing required fields", run `set_setting.py` once with any field (for
example `timeFormat12 false`): it fills the missing ones with their defaults.

### Run

```bash
.venv/bin/python glanced.py
```

or as a user service: `cp contrib/glanced.service ~/.config/systemd/user/ && systemctl --user enable --now glanced`.
A user service runs only while you're logged in; `loginctl enable-linger` starts it at boot instead,
and keeps it running after you log out.

The bridge skips clocks that aren't paired (connecting to an unpaired one makes many desktops pop a
Bluetooth notice every few seconds) and checks again every minute. A paired clock is connected to directly,
without a scan; one that can't be reached (switched off, out of range) is tried less and less often, up to
every 5 minutes, so the adapter isn't kept busy looking for it. A link that drops is retried after 5 seconds.

To use the panel from another device, put a password in `panel_password` (any username works) and restart
the bridge. Without that file, only the computer running the bridge can use the panel and API. It's plain
HTTP: use it on a network you trust, or over a VPN such as Tailscale. Requests from the bridge's own computer
skip the password, so don't put a reverse proxy on that computer in front of it (every request would look
local). Pages from other sites open in a browser are refused, on this computer or another, even with the password saved.

### A shop app (optional)

With `[shop_app] url` set, voice commands can clock in and out (`GET /api/clock`, `POST /api/clock/toggle`),
say what you're working on (`POST /api/clock/job {"text"}`), and track waiting on a customer
(`POST /api/followups {"text", "days"}`, `POST /api/followups/resolve {"text"}`). Follow-ups that come due
(`GET /api/followups/due`, items with `id, label, waiting_on`) are nagged on the first clock at
`followup_hours` (default 10 and 15) and dropped from the clock once resolved. Any app with these endpoints
works (ours is a private Flask shop system), given these replies: `GET /api/clock` → `{"clocked_in", "since"}`;
the toggle → an object whose `say` is spoken (where a clock-out's time went), or from an app without `say`,
`{"since", "to_assign"}` (`to_assign`: how many sessions wait to be split); other POSTs → an object whose `say`
is spoken (or `"ok": false` on failure); `/api/followups/due` → `{"due": [...]}`.

Pickups and drop-offs are shared with it too (`pickupsync.py`, every minute): one added or changed on a clock
is sent (`POST /api/pickups {"name", "at", "kind", "source": "glance", "ref"}`, `"at"` ISO 8601 with offset,
`"kind"` `pickup` or `dropoff`, `"ref"` the clock item's id so a resend updates the same one, plus `"id"` once
known; the reply's `pickup.id` is kept), one cleared before its time is cancelled (`POST /api/pickups/cancel
{"id"}`), a drop-off confirmed on a clock is confirmed there (`POST /api/pickups/arrived {"id"}`), and
`GET /api/pickups` (`{"pickups": [{"id", "name", "at", "kind", "source", "arrived_at"}], "cancelled": [ids]}`)
brings the shop app's own ones onto the first clock and takes the cancelled ones, and drop-offs with an
`arrived_at`, off; one it doesn't list at all is sent again. A shop app without these endpoints (404) is
left alone.
Calendar events with a UID like `pickup-12@keyandcable-shop` (our shop app's calendar feed) are skipped by the
calendar watcher, since those pickups are already on the clock.

### Environment variables

`GLANCE_CONFIG` (path to the config), `GLANCE_URL` (bridge address for `pickup`, `clockvoice.py` and the
hook; default `http://127.0.0.1:8740`), `GLANCE_SAY` (a command that speaks its argument), `GLANCE_VOICE_FILE`
(a file a dictation listener touches when it hears speech, counted as activity), `GLANCE_REPLAY_MINUTES`
(how often unread items replay, default 5), `ANTHROPIC_API_KEY`.

## API

All on `http://127.0.0.1:8740`; every call takes an optional `clock` (name), defaulting to the first clock.

| Call | Body / query | |
|---|---|---|
| `POST /notify` | `text, color, anim, sound, mode, priority, keep, flash, source` | Show an alert; `keep` adds it to unread, `flash` opens with the light flash |
| `POST /pickup` | `kind` (`pickup`, `dropoff`, `timer` or `stop`), `name`, `when` (`40m`, `30s`, `1h30`, `2:30pm`, `14:30`) | |
| `POST /dropoff/arrived` | `id` (an unread item's) or `what` (words from its text) | A drop-off has come in: off the clock, confirmed in the shop app; returns `say` |
| `POST /stages` | `name`, `stages` (`[["50V", 15], …]` or `[{"label", "minutes"}]`), `repeat` | Up to 20 stages |
| `POST /marker` | `action` (`start`, `check`, `done`, `cancel` or `list`), `name` or `id` (an unread item's), and for `start` or `done` optionally `ago` (minutes) or `at` (`9:15`, `9:15pm`) | A started marker; returns `say`, as the spoken reply; 404 when there's no such marker |
| `GET /timelog` | `limit` (default 100) | The time log, newest first: `entries` of `id, name, clock, start, done, end` (`done`, `limit`, `gone`, or none while it runs) |
| `POST /voice` | `text` | A spoken sentence; returns `reply` to say back |
| `GET /unread`, `POST /unread/clear` | `id` (none: all) | |
| `GET/POST /notes` | `text` to add; `id` with `done` or `delete` | |
| `GET/POST /settings` | `brightness, night_mode, dnd, dnd_from, dnd_till` | The clock's own settings |
| `GET/POST /mute` | `mute` (true or false) | Alerts go out without sound while it's on; kept in `mute-<clock>.json`. The clock has no volume level, and its own `permanentMute` doesn't silence it. Its own sounds (a countdown's end, an alarm, the hourly chime) still ring |
| `GET /sound-switch` | | The clock's sound on/off alone, a small page to put in a frame in another page |
| `GET/POST /nudges` | `breaks, break_minutes, pause_minutes, closing, closing_days, snooze_minutes` | |
| `GET/POST /calendars` | `add: {name, url}` (a secret iCal address, checked by reading it once) or `remove: id` | A clock's calendars by name and host; the addresses stay in `calendars-<name>.json` (mode 0600) and are never sent back |
| `GET/POST /message` | `top, bottom, top_color, bottom_color, minutes` (default 5; 0: until cleared), or `clear: true` | Typed words for the words screen, in place of the words source's; up to 16 characters a line. Returns `typed`, `soon` (a pickup or hard stop due within the hour), `said` (the words source's last words), `source`, `error` |
| `GET/POST /screens` | `status, forecast, schedule, animation, screensaver, claude, words` (each `true` or `false`) | Which screens the clock shows in turn; applied within half a minute |
| `POST /sound` | `sound` (a name; `NoneSound` stops it) | Play one of the clock's sounds; the bridge stops it after 5 s |
| `GET /status`, `GET /options` | | Connection, unread counts, the active stretch toward a break nudge (`focus`); the names of colors, sounds, icons |

`glance.py --list` prints the colors, animations, sounds and icons (`{bell}`, `{heart}`, …). `/notify` refuses
an unknown `{name}`; everywhere else (email subjects, calendar titles, names) it's shown as plain text.

## Protocol notes (beyond Hypfer's write-up)

The full reference, with every command, error code and setting found so far, is in [`PROTOCOL.md`](PROTOCOL.md). The essentials:

- **Custom scenes** show only with a nonzero priority byte: `[0, priority, mode, slot]`. Mode 8 draws on the
  rings while keeping the digital time and date; mode 0 takes the whole display.
- **Ring segments** pack as `color<<16 | extra<<14 | length<<8 | offset<<6 | start`: start 0 is
  12 o'clock running clockwise, 48 pixels per ring, length is pixels − 1, offset picks the starting ring
  (0 = outermost, 3 = innermost; the 12 hour-marker LEDs sit outside ring 0), extra is how many more rings
  inward (0 = one ring, 3 = all four). offset + extra over 3 is rejected (GATT error 0x84). Several Fill
  objects can go in one scene; a Text object can't.
- **One display at a time**: a Notify replaces a ring scene and vice versa.
- **Text**: about 32 bytes of one text piece fit; a Notice can carry several pieces, shown in turn.
  The default `Repeat` modifier shows each piece twice.
- **Timer** (`3,0,0,0` + `Timer`) counts down on the ring; with several `intervals`, each with a TextData
  label, it runs them back to back, showing each label. **TimerStop must be 4 bytes** (`10,0,0,0`).
- **Appointments** (`8,0,8,7` + `AppointmentsScene`; Hypfer's notes leave the data format open).
  `appointmentData` is 8 bytes per appointment: a little-endian uint32 `start | length<<11 | reminder<<22`
  (11, 11 and 10 bits: start in minutes after the scene's `timestamp`, length in minutes, reminder in
  minutes before, 1023 = none), then blue, green, red, and the height (3, 6, 9 or 12 = one to four rings,
  from the outside in), with one `appointmentNames` entry each. All 144 appointments in his
  `sample_appointments.js` captures re-encode exactly. The bridge writes local midnight (as if UTC) as the
  timestamp, which draws correctly on a real clock; the app also used noon, with starts past 24 hours.
  Overlapping appointments get stepped heights (12, 9, 6, 3), taller ones first, so all stay visible.
- **Light flash**: a CustomScene with a Fill and an `AreaAnimation` of type `LightFlash` over the same
  area (`flashLight.color`, `speed`). Like any scene it's saved and keeps cycling, so delete its slot
  after it has played.
- The clock reads the Current Time Service from the central when it connects, and only then, so the
  bridge drops its link once after a daylight-saving change (between 3:30 and 6 that night) and
  reconnects to set the time. It used to do this every night, until a drop left the shop clock
  switched off.
- The clock reads the bridge's time on connecting and then about hourly, but a bridge restart over
  a link that stays up stops those reads. So after every start the bridge drops each clock's link
  once, about 10 seconds after it's back, unless the clock has read the time by then: not during an
  alert or countdown, and at most 3 drops an hour and 8 a day per clock (`losttime.py`).
- A clock that restarts can come back with the wrong time. If that time falls in its quiet hours, it
  shows only critical notices and looks frozen. `losttime.py` reads the clock's State every 5 minutes:
  do-not-disturb on while the bridge's time is well outside the quiet hours, on two checks in a row,
  and the bridge has systemd restart it; the drop after the start then makes the clock read the time
  again. At most one fix every 2 hours and 3 a day.
- A short-lived second BLE client to the same clock (a one-off script like `set_setting.py`) drops the
  bridge's link when it disconnects; the bridge reconnects within seconds.

## Our own firmware for the clock (experimental)

Since December 2026 one of our clocks runs firmware we wrote ourselves in place of Glance's, and it's now
our shop clock. It's in `firmware/zephyr`: a Zephyr app (nRF Connect SDK v3.4.3) with MCUboot. After the
first install over SWD, updates go over Bluetooth (`firmware/zephyr/glance_update.py`), and an update that
doesn't start rolls back. It draws the time on the matrix, the four rings and the hour numbers, steps the
hands, and plays the clock's own sounds. `glanced` drives it through `zclock.py`, which adds timers,
messages, words and light shows on the rings, the agenda, the weather ring and Claude's session lights.

**Read all of this before trying it on your clock.**

- **It replaces Glance's firmware, and Glance is gone.** The only way back is a backup you make first:
  the chip's flash (`glance_swd.py dump`, then `glance_flash.py restore` puts it back) *and* the 2 MB
  external flash (`glance_flash.py extdump`). The external flash holds the clock's sounds and its per-LED
  factory colour settings, which this firmware reads, and this firmware uses its first 436 KB
  (0x0-0x6D000) for updates. Putting the external flash back isn't scripted yet. Keep your backups to
  yourself: they're Glance's code.
- **You have to open the clock** and wire an SWD probe to header XP1 (see `SWD.md`). Any CMSIS-DAP
  probe should do: a Raspberry Pi Debug Probe, or a Pico running Raspberry Pi's debugprobe firmware
  (ours is an RP2350 board running it). It's only been tried on hardware 6.1 boards
  ("glance 2018.04.13 v6.1"), and only one clock runs it.
- **The scripts are written for our clocks.** `glance_flash.py` refuses any chip but our family clock
  (by its Bluetooth address in `config.toml`), and `build.sh` signs with our key, which isn't in this
  repo. To try it you'd make your own signing key and name your clock in `config.toml`
  ([below](#trying-it-on-your-own-clock)). We don't publish prebuilt images.
- **It does what our shop needs**, not everything the stock firmware did, and it can't take Glance's
  own app or packages.
- **The LEDs are kept within what the stock firmware drove them at**, using each clock's own factory
  settings. Drive them harder at your own risk: the LED drivers can't report overheating.

No warranty, as the license says. Questions and reports are welcome as issues.

### Trying it on your own clock

Not yet done on any clock but ours, so expect to adjust things. The scripts keep their tools and backups
under your home folder, at the paths below.

1. **Tools.** Two Python venvs: `~/.venvs/glance-swd` with `pyocd` and `intelhex` (the SWD scripts and
   `build.sh`), and `~/.venvs/smp` with `smpmgr` (updates over Bluetooth). Nordic's nRF Connect SDK v3.4.3,
   installed with `nrfutil sdk-manager` so it lands in `~/ncs/v3.4.3`. `arm-none-eabi-gcc`, to build the
   small test firmware in `firmware/hello` (`make` there).
2. **Tell the scripts which clock is yours.** `glance_flash.py` writes only to the clock that
   `config.toml` names `family` (the `FAMILY` line near its top sets that name), so use that name for
   now. Add yours, commented out so `glanced` leaves it alone for now:
   ```toml
   # [clocks.family]
   # address = "AA:BB:CC:DD:EE:FF"
   ```
   `~/.venvs/glance-swd/bin/python glance_swd.py check` shows the chip's address and whether it matched.
3. **Back up both flash chips.** Wire the probe (see `SWD.md`), then:
   ```bash
   ~/.venvs/glance-swd/bin/python glance_swd.py dump
   ```
   That saves the nRF52832 to a dated folder under `~/glance-clock-swd`, which the next commands name as
   `DIR`. The external flash can only be read by firmware running on the clock, so install the test
   firmware and read it through that:
   ```bash
   ~/.venvs/glance-swd/bin/python glance_flash.py write firmware/hello/hello.hex --backup DIR --yes
   ~/.venvs/glance-swd/bin/python glance_flash.py extdump
   ```
   From here the clock no longer runs Glance's firmware; `glance_flash.py restore DIR --yes` puts it back.
4. **Make your own signing key.** MCUboot only starts firmware signed with the key it was built with.
   `imgtool` comes with the SDK (`bootloader/mcuboot/scripts/imgtool.py`):
   ```bash
   imgtool keygen -k glance-mcuboot-p256.pem -t ecdsa-p256
   ```
   Keep it out of any repo and point the `key=` line in `firmware/zephyr/build.sh` at it.
5. **Build and install.** `firmware/zephyr/build.sh` writes `build/glance-full.hex` (MCUboot and the
   signed app). Install it over the probe:
   ```bash
   ~/.venvs/glance-swd/bin/python glance_flash.py write firmware/zephyr/build/glance-full.hex --backup DIR --yes
   ```
   The clock comes up advertising as "Glance Z".
6. **Later updates go over Bluetooth**, signed with the same key:
   ```bash
   ~/.venvs/smp/bin/python firmware/zephyr/glance_update.py --build --address AA:BB:CC:DD:EE:FF
   ```
   An update that doesn't start rolls back to the one before.
7. **Drive it from `glanced`.** Uncomment the clock in `config.toml` and add `kind = "zephyr"` (see
   `config.example.toml`). Here you can rename it to anything you like (`[clocks.kitchen]`, say):
   `glanced` and Bluetooth updates don't care about the name. Only `glance_flash.py` does, so put
   `family` back (or change its `FAMILY` line) before you next install over the probe.

A clock only takes firmware signed with its owner's key, which is why we don't publish built images: one
built by us wouldn't install on your clock.

## Files

`glanced.py` the bridge · `glance.py` protocol helpers + one-shot CLI · `config.py` · `mailwatch.py`,
`textwatch.py`, `calwatch.py` sources · `pickups.py` timers/pickups/stops · `marker.py` started markers and the time log · `unread.py` · `nudges.py` ·
`notes.py` · `desktop.py` desktop pop-ups · `losttime.py` a clock's lost time · `statusring.py` (and the light flash) · `schedulering.py` · `forecast.py` · `animscreen.py` · `screensaver.py` · `claudeface.py` Claude's face · `screens.py` · `calendars.py` · `ringwords.py` words on the rings · `shopapp.py` optional shop app · `brain.py` Haiku · `clockvoice.py` voice front end · `panel.html` · `pickup` and `dropoff` CLIs ·
`set_setting.py` · `glance_dfu.py` firmware update · `repair_stock_clock.py` re-pair after a hang · `contrib/` · `PROTOCOL.md` the protocol reference ·
own firmware: `firmware/zephyr/` (the app, board files, `build.sh`, its scripts), `zclock.py` · `zrings.py` · `zshows.py` the bridge's side,
`glance_swd.py` · `glance_flash.py` · `SWD.md` reading and writing the chip

## License

MIT (see `LICENSE`). `glance/glance.proto` is based on Hypfer's `Glance.proto`, released under the WTFPL.
The firmware builds on Zephyr (Apache 2.0) and Nordic's nRF Connect SDK (its own licenses, which
allow use with Nordic chips such as the clock's nRF52832). Neither is copied here: `build.sh` builds
against your own install. No Glance code or data is in this repo.
