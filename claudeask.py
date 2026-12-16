"""Claude asks, the clock answers: a Claude Code session waiting on Greg with a question in its next-step box
goes on a clock on our own firmware (zclock.ZClock) as a message, and a press of the clock's button types
the box's first button into that session, as the Wii Remote's + does (~/.local/bin/wiimote-keys, answer()).

Switched on per clock in config.toml, on a [mirrors.<name>] or a [clocks.<name>] of kind "zephyr":
    claude = true       # the questions, and a press answers
    claude = "dry"      # the questions, and a press only logs what it would have typed
The stock clock keeps its plain "waiting" alert, with no press.

What it reads (the desktop app's own files; their fields aren't documented, so an app update may change them):
- the session files (~/.config/Claude/claude-code-sessions/*/*/local_*.json): a session waits on Greg when
  the app's end-of-turn summary of its latest reply says "blocked" and no message came after it, as
  ~/.local/bin/claude-waiting's waiting() has it. Only files that changed are read again.
- the session's transcript, for its last wrap_up call: the question (ask) and its buttons (last_buttons,
  as wiimote-keys has it). An app-action button (commit, PR...) has no words to type.
- the inkkeys hook state file (~/.cache/inkkeys/sessions/<cli id>): "waiting" or "asking" is a permission
  card or question dialog on screen, which a press never answers.

The message: the session's name tag, "ERNIE ?", in Claude orange (NAME from the session's title), and never the
question itself: the clock gives a cue read in a second or two, and the question is the app's (Greg,
2026-12-16: "Orange light + label"). A tag goes on ahead of the GTD item, so the inner ring (the oldest
message's colour on our firmware) breathes orange unless an alert from the unread list got there first
(zclock.ZClock.sync); it goes on again when its session asks something new, and goes when the session moves on.
Only the MAX_ITEMS newest that stopped within MAX_AGE_S go on (older ones are the sidebar's), so the clock
keeps room for the GTD item and alerts.

A press types nothing while the clock shows only tags: Greg hasn't read the question there, so with
claude = true a press is refused (zclock.ZClock.claude_pressed), and with "dry" it logs what it would have
typed. The checks below are kept for the firmware's own ring labels (slices 4/5). A press would type
LABEL only when all of these hold (press_counts and answer); otherwise the question just comes back:
- the clock's tag went on for this very question (zclock keeps which), and the session still waits with it
  and the same first button, and shows no permission card;
- only the first button, and only one with plain words (not an app action, a /command or !shell, a newline);
- the question was seen in full: it scrolled by once with nothing put on or taken off the clock meanwhile,
  or a whole round of the clock's messages has passed since the clock last changed;
- nothing was put on or taken off the clock in the SETTLE_S before the press (a press meant for something else
  can't answer Claude);
- it wasn't the oldest of several messages (a press between two messages answers the oldest);
- the session came to the front by this press (its pop-out window active, or the app marking it looked at
  after the bring-up), and the same window is still in front just before typing.
Then it's typed with xdotool and Enter, which is what a click on the button sends; the question is hidden
until it changes, and one answer at a time is typed.
"""
import asyncio
import glob
import importlib.machinery
import importlib.util
import json
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

log = logging.getLogger("glanced.claudeask")

APP = Path.home() / ".config" / "Claude"
SESSIONS = str(APP / "claude-code-sessions" / "*" / "*" / "local_*.json")
PROJECTS = Path.home() / ".claude" / "projects"
HOOKS = Path.home() / ".cache" / "inkkeys" / "sessions"
WAITING = Path.home() / ".local" / "bin" / "claude-waiting"
CLASS = "com.anthropic.claude"
EVERY_S = 3
MAX_ITEMS, MAX_AGE_S = 2, 12 * 3600
COLOR = "OrangeRed"
NAME_LEN = 12
SETTLE_S = 2
COL_S, MATRIX_W, CHAR_W = 0.045, 32, 6  # face.c scrolls a column every 45 ms; a letter is at most 5 wide and a gap
TAIL_BYTES = 400000                      # the end of a transcript, where its last next-step box is
FRONT_WAIT_S = 3
GAP_S = 5                                # face.c GAP_MS: the time between one message and the next
MAX_LABEL = 60                           # longer button words aren't typed
ON_SCREEN = ("waiting", "asking")        # a permission card or question dialog


def number(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def is_waiting(d):
    """claude-waiting's waiting(): blocked by the app's summary of its latest reply, no message since."""
    summary = d.get("postTurnSummary") or {}
    return (not d.get("isArchived") and summary.get("status_category") == "blocked"
            and d.get("postTurnSummaryFor") == d.get("lastAssistantUuid")
            and number(d.get("latestUserFrameAt")) <= number(d.get("lastTurnEdgeAt")))


def name_of(d):
    """ERNIE for "Ernie: Glance SWD probe", CHIEF for "★ Chief: Tuesday Dec 15"; else the folder's name."""
    title = str(d.get("title") or "").split(":")[0] or os.path.basename(str(d.get("cwd") or "").rstrip("/"))
    title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return " ".join(title.split()).upper()[:NAME_LEN].strip() or "CLAUDE"


def message_text(name):
    """What the clock shows for a session waiting on Greg: its name tag, read at a glance."""
    return f"{name} ?"


def scroll_s(text):
    """At most how long the clock takes to scroll the text by once (face.c, draw_messages)."""
    return (CHAR_W * len(text) + MATRIX_W) * COL_S


def press_counts(mid, press_at, put, changes, order, texts, settle_s=SETTLE_S):
    """(True, "") if a press the clock gave to message `mid` may answer its question, else (False, why).
    press_at: (earliest, latest) monotonic time of the press (the clock says it in whole seconds); put: when
    the message was last put on the clock; changes: when anything was put on or taken off the clock
    (monotonic); order: the ids on the clock, oldest first, at the look before the press; texts: theirs,
    {id: text}. A message put on shows at once; one taken off can bring another on mid-scroll (face.c)."""
    if press_at is None or put is None:
        return False, "the press came while the link was down"
    earliest, latest = press_at
    if any(earliest - settle_s <= t <= latest for t in changes):
        return False, "the clock changed just before"
    if len(order) > 1 and order[0] == mid:
        return False, "it was the oldest of several, which a press between messages answers"
    own = scroll_s(texts.get(mid, ""))
    if earliest >= put + own and not any(put < t <= put + own for t in changes):
        return True, ""   # it scrolled by in full as soon as it was put on
    last = max([put, *(t for t in changes if t <= earliest)])
    round_s = sum(scroll_s(texts.get(m, "")) + GAP_S for m in order) or own
    if earliest >= last + round_s:
        return True, ""   # every message has had its turn since the clock last changed
    return False, "it hadn't been seen in full yet"


def safe_label(label):
    """The button's words if they may be typed: plain text on one line, not a /command or !shell, not long."""
    if not isinstance(label, str):
        return None
    words = label.strip()
    if not words or len(words) > MAX_LABEL or words[0] in "/!" or any(not c.isprintable() for c in words):
        return None
    return words


class Reader:
    """The app's session files, each read again only when it changes; and the transcripts' last boxes."""

    def __init__(self):
        self.files = {}   # path -> (mtime_ns, dict or None)
        self.boxes = {}   # transcript path -> (mtime_ns, size, (labels, ask))
        self.lock = threading.Lock()

    def sessions(self):
        with self.lock:
            files = {}
            for path in glob.glob(SESSIONS):
                try:
                    mtime = os.stat(path).st_mtime_ns
                except OSError:
                    continue
                old = self.files.get(path)
                if old and old[0] == mtime:
                    files[path] = old
                    continue
                try:
                    d = json.loads(Path(path).read_text())
                except (OSError, ValueError):
                    d = None
                files[path] = (mtime, d if isinstance(d, dict) else None)
            self.files = files
            return [d for _, d in files.values() if d]

    def session(self, sid):
        """One session, read now."""
        for path in glob.glob(str(APP / "claude-code-sessions" / "*" / "*" / f"{sid}.json")):
            try:
                d = json.loads(Path(path).read_text())
                if isinstance(d, dict):
                    return d
            except (OSError, ValueError):
                pass
        return None

    def last_buttons(self, d, fresh=False):
        """(labels, ask) of the session's last next-step box, from its transcript: a label None for an
        app action; ([], None) when a message from Greg came after it (wiimote-keys' last_buttons).
        Kept until the transcript changes; fresh: read it now whatever."""
        cli = d.get("lastAssistantCliSessionId") or d.get("cliSessionId")
        paths = glob.glob(str(PROJECTS / "*" / f"{cli}.jsonl")) if cli else []
        if not paths:
            return [], None
        try:
            st = os.stat(paths[0])
            with self.lock:
                old = self.boxes.get(paths[0])
            if old and old[:2] == (st.st_mtime_ns, st.st_size) and not fresh:
                return old[2]
            with open(paths[0], "rb") as f:
                f.seek(max(0, st.st_size - TAIL_BYTES))
                lines = f.read().decode(errors="replace").splitlines()[1:]  # the first may be cut off
        except OSError:
            return [], None
        box = box_of(lines)
        with self.lock:
            self.boxes[paths[0]] = (st.st_mtime_ns, st.st_size, box)
        return box


def box_of(lines):
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("isMeta"):
            continue
        content = (e.get("message") or {}).get("content")
        if e.get("type") == "user":
            if isinstance(content, str) or any(isinstance(c, dict) and c.get("type") == "text" for c in content or []):
                return [], None  # a message after the last box: it's been answered
        elif e.get("type") == "assistant":
            for c in content or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and str(c.get("name", "")).endswith("__wrap_up"):
                    inp = c.get("input") or {}
                    actions = inp.get("actions") or []
                    if isinstance(actions, str):
                        try:
                            actions = json.loads(actions)
                        except ValueError:
                            actions = []
                    labels = [None if a.get("action") else a.get("label") for a in actions if isinstance(a, dict)]
                    return labels, inp.get("ask")
    return [], None


def hook_state(d):
    """The session's state from the inkkeys hook file (running, done, waiting, asking, error), or None."""
    for cli in {d.get("lastAssistantCliSessionId"), d.get("cliSessionId")} - {None}:
        try:
            return (HOOKS / cli).read_text().splitlines()[0].split()[1]
        except (OSError, IndexError):
            continue
    return None


def question(d, reader):
    """The clock's item for a waiting session, or None when there's nothing to show."""
    labels, ask = reader.last_buttons(d)
    summary = d.get("postTurnSummary") or {}
    words = ask or summary.get("needs_action") or summary.get("status_detail")
    if not words:
        return None
    label = safe_label(labels[0]) if ask and labels and hook_state(d) not in ON_SCREEN else None
    name = name_of(d)
    return {"id": f"claude:{d.get('sessionId')}", "kind": "claude", "sid": d.get("sessionId"), "ask": ask,
            "label": label, "text": message_text(name), "words": words, "color": COLOR,
            "time": number(d.get("lastTurnEdgeAt")) / 1000}


def load_waiting():
    loader = importlib.machinery.SourceFileLoader("claude_waiting", str(WAITING))
    spec = importlib.util.spec_from_loader("claude_waiting", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def run(*args, timeout=5):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout


def active_window():
    """The active window's id, or None."""
    try:
        return int(run("xdotool", "getactivewindow").strip())
    except ValueError:
        return None


def is_claude(window):
    return window is not None and f'"{CLASS}"' in run("xprop", "-id", str(window), "WM_CLASS")


def popout_window(sid):
    """The window id of the session's pop-out, if it has one (as claude-waiting's bringUp finds it), or None."""
    try:
        popouts = json.loads((APP / "session-popouts.json").read_text())["popouts"]
        title = next(p.get("title", "") for p in popouts if p.get("sessionId") == sid)
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None
    for line in run("wmctrl", "-lx").splitlines():
        m = re.match(r"(\S+)\s+\S+\s+(\S+)\s+\S+\s+(.*)", line)
        if m and m.group(2).startswith(CLASS) and m.group(3) == title:
            return int(m.group(1), 16)
    return None


class ClaudeAsk:
    def __init__(self, dry=False):
        self.dry = dry
        self.reader = Reader()

    def questions(self, now=None):
        """The items for the clock: the MAX_ITEMS newest sessions waiting on Greg, of those stopped within
        MAX_AGE_S."""
        since = (time.time() if now is None else now) - MAX_AGE_S
        recent = [d for d in self.reader.sessions() if is_waiting(d) and number(d.get("lastTurnEdgeAt")) / 1000 > since]
        found = [question(d, self.reader) for d in recent]
        return sorted((q for q in found if q and q["sid"]), key=lambda q: -q["time"])[:MAX_ITEMS]

    def answer(self, item):
        """Type the item's first button into its session, if it's still the question asked; what was done."""
        d = self.reader.session(item["sid"])
        if not d or not is_waiting(d):
            return "not typed: the session has moved on"
        if hook_state(d) in ON_SCREEN:
            return "not typed: it shows a permission card or question dialog"
        labels, ask = self.reader.last_buttons(d, fresh=True)
        if not (ask and labels and safe_label(labels[0]) and ask == item["ask"] and safe_label(labels[0]) == item["label"]):
            return "not typed: the question or its first button changed"
        if self.dry:
            return f"would have typed {item['label']!r} (dry run)"
        sid, waiting = item["sid"], load_waiting()
        popout = popout_window(sid)
        since_ms = time.time() * 1000
        waiting.bringUp(sid)
        deadline = time.monotonic() + FRONT_WAIT_S
        while True:  # in front by this bring-up: its pop-out active, or the app marking it looked at since
            window = active_window()
            if popout is not None:
                front = window == popout
            else:
                front = is_claude(window) and number((self.reader.session(sid) or {}).get("lastFocusedAt")) >= since_ms
            if front:
                break
            if time.monotonic() > deadline:
                return "not typed: the session didn't come to the front"
            time.sleep(0.1)
        time.sleep(0.4)  # let the session's box take the focus
        if active_window() != window:
            return "not typed: another window came to the front"
        run("xdotool", "type", "--clearmodifiers", "--", item["label"], timeout=10)
        run("xdotool", "key", "--clearmodifiers", "Return")
        return f"typed {item['label']!r}"


async def watch(clock, mode):
    """Keep clock.claude_items: the questions waiting on Greg, looked at every EVERY_S."""
    asker = ClaudeAsk(dry=mode == "dry")
    clock.claude = asker
    failed = None
    while True:
        try:
            items = await asyncio.to_thread(asker.questions)
            if items != clock.claude_items:
                clock.claude_items = items
                clock.changed.set()
            failed = None
        except Exception as e:  # the app's files mid-write, a transcript gone: try again
            why = str(e) or type(e).__name__
            if why != failed:
                log.warning("%s: Claude's questions: %s", clock.name, why)
            failed = why
        await asyncio.sleep(EVERY_S)


def main():
    """Dry run against the sessions as they are: what the clock would show, and what a press would do."""
    asker = ClaudeAsk(dry=True)
    items = asker.questions()
    if not items:
        print("No session waits on Greg.")
    for item in items:
        print(item["text"], "-", " ".join(str(item["words"]).split())[:100])
        print("   press:", asker.answer(item) if item["label"] else "hides it until it changes (nothing to type)")


if __name__ == "__main__":
    main()
