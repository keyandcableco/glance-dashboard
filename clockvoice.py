#!/usr/bin/python3
"""Spoken clock commands: the text of a dictation that starts with "clock" (or follows a "hey glance" wake word).

    clock, timer 30 minutes                      clock, remind me in 20 minutes to call Sam
    clock, timer an hour and a half for lunch    clock, Sam is picking up the Juno at 2:30
    clock, pickup Sam in 40 minutes              clock, show back in 5
    clock, Sam's dropping off a Rhodes at 3      clock, Sam dropped off the Rhodes   (confirms it)
    clock, Dean's coming at 3                    clock, Bill will be here Friday around noon  (a later day: the shop app)
    clock, clear                                 clockvoice.py --dry-run "clock, timer 30 minutes"
    clock, family, timer 10 minutes              (a clock's name first sends it to that clock)
    clock, focus 50                              (staged: WORK 50 / BREAK 10, three rounds, ending on WORK)
    clock, started the burn-in on the Juno       clock, how long since I started the Juno burn-in?
    clock, the Juno burn-in is done              clock, what did I start today?   (markers: marker.py)
    clock, start a stopwatch                     clock, stop the stopwatch        (a marker named STOPWATCH)
    clock, louder / softer / volume 5 (of 10) / volume 60 percent / volume max   (our firmware's clock)

Stdlib only (runs under the system python). The bridge's /voice does the work: these
patterns first (instant), Claude Haiku for looser phrasing. The reply is printed and spoken with $GLANCE_SAY (default ~/.local/bin/say-aloud) if it exists.
--dry-run shows only what the patterns make of it.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

BRIDGE = os.environ.get("GLANCE_URL", "http://127.0.0.1:8740")
SAY = os.environ.get("GLANCE_SAY", os.path.expanduser("~/.local/bin/say-aloud"))  # any "say this text" command

UNITS = {"zero": 0, "one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
         "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
         "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def words_to_digits(text):
    """'thirty five minutes' -> '35 minutes', 'an hour and a half' -> '90 minutes'."""
    t = text.lower()
    t = re.sub(r"\b(?:an?|one) (?:hour and a half|and a half hours?)\b", "90 minutes", t)
    t = re.sub(r"\b(?:half an hour|a half hour)\b", "30 minutes", t)
    t = re.sub(r"\b(?:a quarter of an hour|quarter of an hour|a quarter hour)\b", "15 minutes", t)
    t = re.sub(r"\bhalf a minute\b", "30 seconds", t)
    t = re.sub(r"\b(\d+) and a half hours?\b", lambda m: f"{int(m[1]) * 60 + 30} minutes", t)

    def number(m):
        return str(sum(TENS.get(p, UNITS.get(p, 0)) for p in m[0].replace("-", " ").split()))
    names = "|".join(sorted(list(TENS) + list(UNITS), key=len, reverse=True))
    t = re.sub(rf"\b({names})(?:[ -]({'|'.join(UNITS)}))?\b(?= (?:minutes?|mins?|hours?|hrs?|seconds?)\b)", number, t)
    # clock times said as words: "at five", "around five thirty", "five pm", "noon", "half past four"
    t = re.sub(r"\b(?:noon|midday)\b", "12:00pm", t)
    hours = "|".join(sorted(HOURS, key=len, reverse=True))
    mins = r"(?:oh )?(?:(?:twenty|thirty|forty|fifty)(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?|ten|fifteen|five)"
    t = re.sub(rf"\b(?:half past|quarter past) ({hours})\b",
               lambda m: f"{HOURS[m[1]]}:{'30' if m[0].startswith('half') else '15'}", t)

    def clock_words(m):
        minute = sum(TENS.get(p, UNITS.get(p, 0)) for p in (m[3] or "").replace("-", " ").split() if p != "oh")
        return f"{m[1] or ''}{HOURS[m[2]]}{f':{minute:02d}' if m[3] else ''}"
    t = re.sub(rf"\b((?:at|around|about|by|after|till|until) )({hours})(?: ({mins}))?\b(?! (?:minutes?|mins?|hours?|hrs?|seconds?)\b| (?:past|to|after|of|till|before) (?:the )?(?:hour|\d|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b)",
               clock_words, t)
    t = re.sub(rf"\b()({hours})(?: ({mins}))?(?= ?(?:a\.?m\.?|p\.?m\.?|o'?clock)\b)", clock_words, t)
    return " ".join(t.split())


HOURS = {w: UNITS[w] for w in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                               "eleven", "twelve")}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_WORDS = re.compile(r"\b(?:(?:on|this|next|for)\s+)?(today|tonight|tomorrow|" + "|".join(DAYS) + r")"
                       r"(?:\s+(morning|afternoon|evening|night))?\b")


def day_said(t):
    """'tomorrow', 'friday', 'today' (also for 'tonight'), or '' when no day is said; and 'am'/'pm' when
    the part of the day says which ('tomorrow afternoon', 'tonight'), else ''."""
    m = DAY_WORDS.search(t)
    if not m:
        return "", ""
    part = "pm" if m[1] == "tonight" or m[2] in ("afternoon", "evening", "night") else "am" if m[2] == "morning" else ""
    return ("today" if m[1] == "tonight" else m[1]), part


def duration(t):
    """'1 hour 30 minutes' / '45 minutes' / '2 hours' / '30 seconds' -> bridge 'when' like '1h30' / '45m' / '30s', else None."""
    h = re.search(r"(\d+) ?(?:hours?|hrs?)\b", t)
    m = re.search(r"(\d+) ?(?:minutes?|mins?)\b", t)
    s = re.search(r"(\d+) ?(?:seconds?|secs?)\b", t)
    if s:
        return f"{int(h[1] if h else 0) * 3600 + int(m[1] if m else 0) * 60 + int(s[1])}s"
    if not h and not m:
        return None
    return f"{h[1]}h{m[1] if m else ''}" if h else f"{m[1]}m"


def clock_time(t, part=""):
    """'2:30', '2:30 pm', '14:30', '3 pm', '3 o'clock', 'at 3', 'around 5' -> bridge 'when', else None.
    part ('am'/'pm', from 'tomorrow afternoon' or 'tonight') goes on a time said without one."""
    for m in re.finditer(r"(?:\b(at|around|about|by|after|till|until)\s+)?\b(\d{1,2})(?!\d)(?::(\d{2}))? ?"
                         r"(a\.?m\.?|p\.?m\.?|o'?clock)?(?!\s*(?:minutes?|mins?|hours?|hrs?|seconds?|secs?)\b)", t):
        if not (m[1] or m[3] or m[4]):
            continue
        suffix = (m[4] or "").replace(".", "")
        suffix = "" if "clock" in suffix else suffix
        if not suffix and int(m[2]) <= 12:
            suffix = part
        return f"{m[2]}:{m[3] or '00'}{suffix}"
    return None


def name_and_day(label):
    """A pickup name with a day left in it ('SCOTT BUTCH - TOMORROW', from Haiku) -> ('SCOTT BUTCH', 'tomorrow');
    a name with none comes back as it was, with ''."""
    said, _part = day_said(label.lower())
    if not said:
        return label, ""
    rest = re.sub(r"\s*-\s*$|^\s*-\s*", "", DAY_WORDS.sub(" ", label.lower()).strip())
    return who_and_what(rest) or label, said


# What's left of a pickup or drop-off sentence once the time and day are out, word by word: everything
# here goes, so "Joey Wheaton's gonna pick up in about" is JOEY WHEATON. Never the first word (Will, Bill).
FILLER = {"is", "are", "was", "will", "would", "should", "could", "be", "gonna", "going", "to", "come", "comes",
          "coming", "came", "in", "by", "over", "back", "pick", "picks", "picking", "picked", "up", "pickup",
          "pickups", "here", "there", "stop", "stops", "stopping", "swing", "swinging", "show", "showing", "due",
          "about", "around", "roughly", "approximately", "ish", "at", "sometime", "get", "grab", "collect",
          "drop", "drops", "dropping", "off", "dropoff", "bring", "brings", "bringing", "ok", "okay", "so", "and",
          "probably", "maybe", "supposed", "planning", "expected", "expecting", "then", "for", "or", "so", "just",
          "morning", "afternoon", "evening", "night", "said", "says", "today", "tonight", "tomorrow", "on",
          "this", "next", *DAYS}
LEAD = re.compile(r"^(?:(?:um|uh|ok|okay|so|hey|and|in|about|around|at|by)\s+)*"
                  r"(?:(?:set|add|put|make|book|schedule|new)\s+)?(?:(?:a|an|the|me)\s+)?"
                  r"(?:(?:pick\s*-?\s*ups?|drop\s*-?\s*offs?)\s+)?(?:(?:for|with|from)\s+)?")
# a sentence about the speaker or a question, not someone coming: "I'll be here till 6", "who's coming at 3"
NOT_WHO = re.compile(r"(?:i|i'm|i'll|im|ill|we|we're|we'll|who|who's|whos|what|when|you|it|it's|there|they|he|she|"
                     r"come|get|go|hard stop)\b")
ARTICLE = {"the", "his", "her", "their", "a", "an", "my", "some", "its"}


def who_and_what(rest):
    """'joey wheaton's gonna pick up about' -> 'JOEY WHEATON'; 'sam is picking up the juno' -> 'SAM - JUNO'."""
    rest = re.sub(r"[,.;:!?]", " ", rest)
    rest = re.sub(r"'(?:s|ll|re)\b(?=\s+(?:gonna|going|coming|come|picking|pick|be|here|stopping|stop|swinging|"
                  r"swing|showing|show|due|about|supposed|planning|dropping|drop|bringing|bring|probably)\b)", "", rest)
    rest = re.sub(r"\b(?:what|which|that)\b.*", "", rest)  # "Bob's picking up what Sam dropped off"
    words = LEAD.sub("", " ".join(rest.split())).split()
    if not words:
        return ""
    words = words[:1] + [w for w in words[1:] if w not in FILLER]
    split = next((i for i, w in enumerate(words) if i and w in ARTICLE), None)
    if split is None:
        return tidy(" ".join(words))
    who, what = " ".join(words[:split]), " ".join(w for w in words[split + 1:] if w not in ARTICLE)
    return tidy(f"{who} - {what}" if what else who)


def strip_time(t):
    t = re.sub(r"\b(?:and\s+)?(?:in|for)?\s*\d+ ?(?:seconds?|secs?)\b", " ", t)
    t = re.sub(r"\b(?:in|for|at|by)?\s*\d+ ?(?:hours?|hrs?)(?:\s*(?:and\s*)?\d+ ?(?:minutes?|mins?))?\b", " ", t)
    t = re.sub(r"\b(?:in|for|at|by)?\s*\d+ ?(?:minutes?|mins?)\b", " ", t)
    t = re.sub(r"\b(?:in|for|at|by|around)?\s*\d{1,2}(?::\d{2})? ?(?:a\.?m\.?|p\.?m\.?|o'?clock)?\b", " ", t)
    return " ".join(t.split())


def tidy(name):
    name = re.sub(r"^(?:to|for|that|about)\s+", "", " ".join(name.split()).strip(" ,.;:!?-"))
    return name.upper()[:40].strip()  # the clock reads best in capitals, like its other labels


def parse(text, names=()):
    """Spoken text (after 'clock') -> (path, body, spoken reply) or None. A leading clock name
    (one of `names`) picks that clock."""
    t = words_to_digits(text).strip(" ,.;:!?")
    t = re.sub(r"^(?:hey\s+)?(?:clock|glance)\b[\s,.:;!-]*", "", t)
    target = next((n for n in names if re.match(rf"{re.escape(n.lower())}(?:'s)?(?: clock)?\b", t)), None)
    if target:
        t = re.sub(rf"^{re.escape(target.lower())}(?:'s)?(?: clock)?\b[\s,.:;!-]*", "", t)
    parsed = parse_command(t)
    if parsed and parsed[0] == "/note":  # keep the note as said, not lowercased
        m = re.search(r"(?:note to self|make a note|take a note|jot down|note)\b[\s,:;-]*(?:that\s+|to\s+)?(.+)",
                      text, re.IGNORECASE)
        parsed[1]["text"] = m[1].strip(" .,;:!?") if m else parsed[1]["text"]
    if parsed and target:
        parsed[1]["clock"] = target
    return parsed


# Started markers (marker.py): something started, marked on the clock and logged; the stopwatch's words still
# start, check, stop and cancel one. Matched before EDIT, which would hand "stop the stopwatch" and "cancel the
# burn-in" to Haiku. A check, done or cancel that names no marker goes to Haiku after all (glanced's voice:
# marker.meant), so "the dishes are done" isn't taken for one. Dictation sometimes hears "stop watch".
SW = r"stop\s*-?\s*watch"
SW_ART = r"(?:(?:a|an|the|my|this|that|another)\s+)?(?:new\s+)?"
SW_PRE = r"(?:(?P<pre>[a-z0-9']+(?:\s+[a-z0-9']+)?)\s+)?"  # 'glue' in 'the glue stopwatch'
SW_FOR = r"(?:\s+(?:for|on|called|named)\s+(?:(?:the|my|a|an|this|that)\s+)?(?P<post>[a-z0-9' -]+?))?"
SW_END = r"(?:\s+(?:now|please|again))?"
SW_ASK = (r"(?:how long|how much time|how far|how is|what is|where is|what does|check(?:\s+on)?|show(?:\s+me)?|"
          r"read(?:\s+me)?|tell me|give me)(?:\s+(?:has|is|was|does|did|on|it|the time on))*")
SW_COMMANDS = [  # tried in this order: the start pattern alone would take "stop the stopwatch" as one named STOP THE
    ("check", re.compile(rf"{SW_ASK}\s+{SW_ART}{SW_PRE}{SW}(?:es)?"
                         r"(?:\s+(?:been|going|running|on|at|say|says|show|read|reading|now|so far|right now))*")),
    ("cancel", re.compile(rf"(?:please\s+)?(?:cancel|clear|delete|remove|kill|reset|scrap|dismiss|forget|never ?mind|"
                          rf"get rid of)\s+{SW_ART}{SW_PRE}{SW}{SW_FOR}{SW_END}")),
    ("stop", re.compile(rf"(?:please\s+)?(?:stop|end|finish|halt)\s+{SW_ART}{SW_PRE}{SW}{SW_FOR}{SW_END}")),
    ("stop", re.compile(rf"{SW_ART}{SW_PRE}{SW}\s+(?:stop|off|done|end){SW_END}")),
    ("start", re.compile(rf"(?:please\s+)?(?:(?:start|begin|set|run|launch|open|create|add|make|get|fire up|kick off|"
                         rf"put on|turn on)(?:\s+up)?\s+)?{SW_ART}{SW_PRE}{SW}(?:\s+(?:start|go|on))?{SW_FOR}{SW_END}")),
]
SW_DROP = {"a", "an", "the", "my", "this", "that", "another", "new", "please", "now", "again", "one"}
# what a marker sentence is never about: those have commands of their own
MK_NOT = re.compile(r"\b(?:timers?|alarms?|remind(?:ers?)?|pick\s*-?\s*ups?|picking up|picked up|drop\s*-?\s*offs?|"
                    r"dropp(?:ed|ing) off|focus|stages?|staged|hard stop|clock(?:ed|ing)? (?:in|out)|work|working|shift|"
                    r"meds|medicine|nudges?|notifications?|notes?)\b")
MK_AGO = re.compile(r"\s*\b(?:(?:about|around|roughly|like|maybe|almost|nearly)\s+)?(\d+) ?(?:(hours?|hrs?)"
                    r"(?: (?:and )?(\d+) ?(?:minutes?|mins?))?|minutes?|mins?) ago\b")
MK_AT = re.compile(r"\s*\b(?:(?:at|around|about|like)\s+)+(\d{1,2}(?::\d{2})?(?: ?[ap]\.? ?m\.?)?)(?: o'?clock)?(?=\s|$)")
MK_FORMS = (  # (action, pattern; {W} is what it's about), tried in this order
    ("list", r"(?:what|which)(?: things?)? (?:did|have) (?:i|we) (?:start|started|begin|begun|kick off|kicked off)"
             r"(?: today| so far(?: today)?)?"),
    ("list", r"what(?: is| have i got| have we got| do i have| do we have)(?: been)? (?:started|running|going|going on|on)"
             r"(?: today| right now| now)?"),
    ("list", r"(?:(?:read|show|tell|give) me |what is (?:in )?)?(?:the |my )?time ?log|(?:read|show|tell|give) me (?:the |my )?log"),
    ("check", r"how long(?: has it been| is it| it has been| it is)? since (?:i |we )?(?:started|began|start|begin|kicked off) {W}"),
    ("check", r"how long ago did (?:i |we )?(?:start|begin|kick off) {W}"),
    ("check", r"when did (?:i |we )?(?:start|begin|kick off) {W}"),
    ("check", r"how long (?:has|have|is) {W} (?:been )?(?:going|running|on|started|at)(?: for| so far| now)?"),
    ("check", r"how long is {W}"),
    ("check", r"(?:check(?: on)?|how far along is|how is|where is) {W}(?: going| doing| at| now)?"),
    ("cancel", r"(?:please )?(?:cancel|delete|remove|scrap|forget|never ?mind|get rid of|undo) {W}(?: please)?"),
    ("done", r"(?:mark|log) {W} (?:as )?(?:done|finished|over)"),  # before "{W} done", which would take MARK GLUE
    ("done", r"{W} (?:is |are |has |have |was |just |has just |is just )?(?:done|finished|over|complete|completed|ended|"
             r"stopped|through|wrapped up)(?: now| already| just now)?"),
    ("done", r"(?:i am |we are |i have |we have )?(?:just )?(?:done|finished|through) with {W}"),
    ("done", r"(?:i |we )?(?:just )?(?:finished|ended|stopped|completed|wrapped up) {W}"),
    ("done", r"(?:please )?(?:finish|end|stop|complete|wrap up) {W}(?: now)?"),
    ("start", r"(?:mark|log) {W} (?:as )?(?:started|starting|begun|going)"),
    ("start", r"(?:i |we )?(?:have |just |have just )?(?:started|began|begun|kicked off|fired up|put on|turned on)(?: up)? {W}"
              r"(?: now| just now)?"),
    ("start", r"(?:please )?(?:start|begin|kick off|fire up)(?: up)? {W}(?: now| please)?"),
    ("start", r"(?:i am |we are )?(?:starting|beginning|kicking off) {W}(?: now)?"),
    ("start", r"{W} (?:has |have |is |just |has just |is just )?(?:started|begun|began|starting|kicked off|under ?way)"
              r"(?: now| just now)?"),
    ("start", r"(?:(?:start|new|set|add|put|make|create)(?: up)? )?(?:a |an |the )?(?:new )?marker(?: (?:for|on|called|named) {W})?"),
    ("start", r"(?:mark|marker) {W}"),
)
MK_COMMANDS = [(action, re.compile(form.replace("{W}", r"(?P<what>[a-z0-9'][a-z0-9' -]*?)"))) for action, form in MK_FORMS]
MK_DROP = {"a", "an", "the", "my", "our", "this", "that", "another", "new", "please", "now", "again", "just"}
PRONOUNS = {"it", "that", "this", "them", "those", "these", "everything", "all", "one"}


def marker_name(what):
    """'the burn-in on the juno' -> 'JUNO BURN-IN': what started, the thing it's on first."""
    words = [w for w in what.split() if w not in MK_DROP]
    for i, w in enumerate(words):
        if 0 < i < len(words) - 1 and w in ("on", "for", "of"):
            return tidy(" ".join(words[i + 1:] + words[:i]))
    return tidy(" ".join(words))


def started_when(t):
    """'... 10 minutes ago' or '... at 9:15' -> ({"ago": 10} or {"at": "9:15"}, the words without it); ({}, t)."""
    if m := MK_AGO.search(t):
        ago = int(m[1]) * 60 + int(m[3] or 0) if m[2] else int(m[1])
        return {"ago": ago}, " ".join((t[:m.start()] + " " + t[m.end():]).split())
    if m := MK_AT.search(t):
        return {"at": re.sub(r"[ .]", "", m[1])}, " ".join((t[:m.start()] + " " + t[m.end():]).split())
    return {}, t


def marker_command(t):
    """'started the burn-in on the juno' (also '... 10 minutes ago', '... at 9:15'), 'how long since i started the
    juno burn-in', 'the juno burn-in is done', 'cancel the burn-in', 'what did i start today', and the stopwatch's
    'start a stopwatch', 'how long's the stopwatch', 'stop the stopwatch' -> ("/marker", {"action", "name", and
    for a start or a finish "ago" (minutes) or "at"}, None), else None. A length of time not said as "ago" ('a
    stopwatch for 5 minutes') means a timer: left to the timer patterns and Haiku. "Cancel it", "it's done", "how is
    it going": Haiku's, which knows what "it" is. "Say ..." and "show ..." put words on the clock (parse_command),
    but for "show me the time log" and the stopwatch's "show me the stopwatch"."""
    if MK_NOT.search(t):
        return None
    shown = re.match(r"(?:show|say|display|put up)\b", t) and not re.search(rf"\b{SW}", t)
    when, rest = started_when(t)
    if re.search(r"\b\d+ ?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", rest):
        return None
    u = " ".join(re.sub(r"[,;:!?]+", " ", rest).split())
    u = re.sub(r"\b(how long|how|what|where|it|that|this)'s\b", r"\1 is", u)
    u = re.sub(r"\b(i)'m\b|\b(we)'re\b", lambda m: f"{m[1]} am" if m[1] else f"{m[2]} are", u)
    u = re.sub(r"\b(i|we)'ve\b", r"\1 have", u)
    u = re.sub(r"'s\b(?= (?:done|finished|over|complete|completed|ended|stopped|through|started|begun|starting|going|"
               r"running|been|on|at|just)\b)", " is", u)  # "the burn-in's done"
    if re.search(rf"\b{SW}", u):
        for action, pattern in SW_COMMANDS:
            if m := pattern.fullmatch(u):
                said = " ".join(filter(None, (m.groupdict().get("pre"), m.groupdict().get("post"))))
                action = "done" if action == "stop" else action
                name = tidy(" ".join(w for w in said.split() if w not in SW_DROP)) or "STOPWATCH"
                return "/marker", {"action": action, "name": name, **(when if action in ("start", "done") else {})}, None
        return None  # "stop watching the glue"
    for action, pattern in MK_COMMANDS:
        if shown and action != "list":  # "say the glue is done", "show back in 5": words for the clock
            return None
        if m := pattern.fullmatch(u):
            what = m.groupdict().get("what") or ""
            words = [w for w in what.split() if w not in MK_DROP]
            pronoun = bool(what) and all(w in PRONOUNS for w in words)  # "that" and "it" alike
            if pronoun and action in ("check", "done", "cancel"):
                return None
            name = "" if pronoun else marker_name(what)
            return "/marker", {"action": action, "name": name, **(when if action in ("start", "done") else {})}, None
    return None


# Changing or cancelling something already set: left to the bridge's Haiku. Only at the start, so
# "remind me in 20 minutes to change the strings" is still an instant new timer.
EDIT = re.compile(r"^(?:please\s+)?(?:cancel|stop the|kill|delete|remove|never ?mind|turn off|shut off|rename|call (?:it|that|the)|"
                  r"push|move|change|snooze|extend|make (?:it|that|the)|give (?:it|me|that|the)|"
                  r"(?:\w+\s+)?more (?:minutes?|time))\b")


VOLUME_NAMED = {"max": 100, "maximum": 100, "full": 100, "half": 50, "low": 20, "off": 0}
VOLUME_STEP = 10
SOFTLY = r"(?: (?:a )?(?:bit|little|touch)(?: more)?)?(?: please)?"


def volume_command(t):
    """'louder', 'softer', 'quieter', 'turn it up / down', 'volume up', 'volume 5' (of 10), 'volume 60 percent',
    'set the volume to max' -> ("/volume", {"step"} or {"volume"}, None); else None."""
    if re.fullmatch(r"(?:(?:a )?(?:bit|little) )?(?:louder|turn it up|turn (?:the )?(?:volume|sound) up|volume up|"
                    r"more volume)" + SOFTLY, t):
        return "/volume", {"step": VOLUME_STEP}, None
    if re.fullmatch(r"(?:(?:a )?(?:bit|little) )?(?:softer|quieter|turn it down|turn (?:the )?(?:volume|sound) down|"
                    r"volume down|less volume)" + SOFTLY, t):
        return "/volume", {"step": -VOLUME_STEP}, None
    m = re.fullmatch(r"(?:(?:set|put|turn) (?:the )?)?volume(?: to| at)? (.+?)( percent|%)?", t)
    if not m:
        return None
    what, words = m[1], m[1].replace("-", " ").split()
    if what in VOLUME_NAMED and not m[2]:
        return "/volume", {"volume": VOLUME_NAMED[what]}, None
    if what.isdigit():
        n = int(what)
    elif words in (["hundred"], ["a", "hundred"], ["one", "hundred"]):
        n = 100
    elif words and len(words) <= 2 and all(w in TENS or (w in UNITS and w not in ("a", "an")) for w in words):
        n = sum(TENS.get(w, UNITS.get(w, 0)) for w in words)  # "volume five", "volume sixty percent"
    else:
        return None
    percent = n if m[2] or n > 10 else n * 10  # "volume 5": of 10, as said aloud
    return ("/volume", {"volume": percent}, None) if percent <= 100 else None


def parse_command(t):
    if vol := volume_command(t):
        return vol
    note = re.match(r"(?:note|make a note|take a note|jot down|note to self)\b", t)
    if not note and (mk := marker_command(t)):
        return mk
    if not note and EDIT.match(t):
        return None
    if m := re.fullmatch(r"(?:start (?:a )?)?focus(?: (?:for|session))?(?: (\d+)(?: minutes?)?)?"
                         r"(?:,? (?:with|and) (\d+)(?: minutes?)? breaks?)?", t):
        work = int(m[1] or 25)
        if not 1 <= work <= 240:
            return None  # leave odd lengths to the bridge, which says what's wrong
        short = work <= 30  # like the panel presets: 25/5 four rounds, 50/10 three
        rest, rounds = int(m[2] or (5 if short else 10)), 4 if short else 3
        stages = [("WORK", work), ("BREAK", rest)] * rounds
        return "/stages", {"name": "FOCUS", "stages": stages[:-1]}, None  # end on the last WORK, not a break
    # "clear notifications" is how Greg says it: instant here, not Haiku's ~2 s
    if re.fullmatch(r"(?:clear|clear (?:it|all|everything|(?:all |the |my )?notifications)|all clear|dismiss(?: all)?)", t):
        return "/unread/clear", {}, "Cleared."
    if m := re.match(r"(?:note|make a note|take a note|jot down|note to self)\b[\s,:;-]*(?:that\s+|to\s+)?(.+)", t):
        return "/note", {"text": m[1]}, None
    if m := re.match(r"(?:show|say|display|put up)\s+(.+)", t):
        return "/notify", {"text": m[1].upper()[:120], "color": "White", "sound": "NoneSound",
                           "priority": "critical"}, "On the clock."
    # a drop-off: with a time it's a new one; without, "Sam dropped off the Rhodes" / "the drop-off's here"
    # confirms one. Never inside a timer or reminder ("remind me in 20 minutes to drop off the invoice") or
    # a pickup ("Bob's picking up what Sam dropped off at 5").
    errand = re.search(r"\b(?:timer|remind|alarm|wake me|ping me|nudge me)\b|\bpick(?:ing)?\s*-?\s*up\b|\bpickup\b", t)
    day, part = day_said(t)
    when = duration(t) or clock_time(t, part)
    booked = {"day": day} if day and not duration(t) else {}
    odd_day = re.search(r"\bday after\b|\bweeks?\b|\bnext (?:" + "|".join(DAYS) + r")\b|\d+ (?:past|to|till|before) \d", t)  # "in 40 minutes" is from now, whatever day is said
    if not errand and (re.search(r"\bdropped\b(?:\s+\S+){0,4}?\s+off\b", t) or not when and re.search(
            r"\bdrop\s*-?\s*off(?: is|'s)? (?:here|in)\s*$", t)):
        what = re.sub(r"\b(?:dropped|drop\s*-?\s*off|off|is|'s|here|in|just|has|have|already)\b", " ", t)
        return "/dropoff/arrived", {"what": " ".join(what.replace("'s", " ").split())}, None
    if not errand and re.search(r"\bdrop(?:ping|s)?\s*-?\s*off\b", t):
        if not when:
            return None
        if odd_day:
            return None
        rest = DAY_WORDS.sub(" ", strip_time(t))
        return "/pickup", {"kind": "dropoff", "name": who_and_what(rest) or "someone", "when": when, **booked}, None
    # a pickup: said outright, or someone coming by ("Dean's coming at 3", "Bill will be here Friday around
    # noon"), the loose ones only outside a timer or reminder sentence
    timerish = re.search(r"\b(?:timer|remind|alarm|wake me|ping me|nudge me)\b", t)
    if re.search(r"\bpick(?:ing)?\s*-?\s*up\b|\bpickup\b", t) or (not timerish and not NOT_WHO.match(t) and re.search(
            r"\bcom(?:e|es|ing)\b(?!\s+home)|\bbe (?:here|by)\b|\b(?:stop|swing)(?:s|ping|ging)? by\b|"
            r"\bshow(?:s|ing)? up\b", t)):
        if not when or odd_day or NOT_WHO.match(t):
            return None
        rest = DAY_WORDS.sub(" ", strip_time(t))
        return "/pickup", {"kind": "pickup", "name": who_and_what(rest) or "someone", "when": when, **booked}, None
    if re.search(r"\b(?:timer|remind|alarm|wake me|ping me|nudge me)\b", t):
        when = duration(t) or clock_time(t)
        if not when or (day and not duration(t)):  # "remind me tomorrow at 5": timers are today's only
            return None
        rest = strip_time(t)
        rest = re.sub(r"\b(?:set\s+)?(?:a\s+)?(?:timer|alarm)\b|\bremind me\b|\bping me\b|\bnudge me\b", " ", rest)
        return "/pickup", {"kind": "timer", "name": tidy(rest), "when": when}, None
    return None


def say(text):
    """Speak the reply with SAY if there is one; print it either way."""
    print(text)
    if shutil.which(SAY):
        subprocess.Popen([SAY, text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def post(path, body):
    req = urllib.request.Request(BRIDGE + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=45) as r:  # /voice may wait on Haiku
        return json.loads(r.read())


def spoken_due(item):
    if item["kind"] == "stages":
        first = item["stages"][0][0]
        count = len(item["stages"])
        return (f"{count} stage{'s' if count != 1 else ''} for {item.get('name') or 'you'}, {first} first, "
                f"done at {item['text'].rsplit(' ', 1)[-1]}.")
    label = {"pickup": "Pickup", "dropoff": "Drop-off", "timer": "Timer", "stop": "Hard stop"}.get(item["kind"], "Set")
    name = f" for {item['name']}" if item.get("name") and item["kind"] == "timer" else (f", {item['name']}" if item.get("name") else "")
    hhmm = item["text"].rsplit(" ", 1)[-1]
    return f"{label}{name}, at {hhmm}."


def clock_names():
    try:
        with urllib.request.urlopen(BRIDGE + "/status", timeout=5) as r:
            return [c["name"] for c in json.loads(r.read())["clocks"]]
    except Exception:
        return []


def main():
    """Hand the words to the bridge (patterns there first, then Claude Haiku) and say its reply."""
    text = sys.argv[-1]
    if sys.argv[1] == "--dry-run":
        print(parse(text, clock_names()))
        return
    try:
        say(post("/voice", {"text": text})["reply"])
    except Exception:
        say("The clock bridge isn't answering.")
        sys.exit(1)


if __name__ == "__main__":
    main()
