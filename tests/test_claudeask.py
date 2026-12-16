"""claudeask.py: Claude's questions on a clock on our own firmware, and when a press may answer one, against
fake session files, transcripts and hook files, and zclock's stand-in for the firmware.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claudeask  # noqa: E402
import zclock  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402


def box(ask, actions):
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "mcp__ccd_turn__wrap_up", "input": {"recap": "r", "ask": ask, "actions": actions}}]}}


def user(text):
    return {"type": "user", "message": {"content": text}}


class Helpers(unittest.TestCase):
    def test_box_of(self):
        lines = [json.dumps(e) for e in (user("go"), box("Go live?", [{"label": "Yes, go live"}, {"action": "commit"}]))]
        self.assertEqual(claudeask.box_of(lines), (["Yes, go live", None], "Go live?"))
        self.assertEqual(claudeask.box_of(lines + [json.dumps(user("not now"))]), ([], None))   # answered
        tool_result = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}
        self.assertEqual(claudeask.box_of(lines + [json.dumps(tool_result)])[1], "Go live?")  # not a message from Greg
        as_string = box("Which?", json.dumps([{"label": "A"}]))
        self.assertEqual(claudeask.box_of([json.dumps(as_string)]), (["A"], "Which?"))
        self.assertEqual(claudeask.box_of(["not json", json.dumps(user("hi"))]), ([], None))

    def test_names_and_text(self):
        self.assertEqual(claudeask.name_of({"title": "Ernie: Glance SWD probe"}), "ERNIE")
        self.assertEqual(claudeask.name_of({"title": "★ Chief: Tuesday Dec 15"}), "CHIEF")
        self.assertEqual(claudeask.name_of({"title": "", "cwd": "/home/g/minichord/"}), "MINICHORD")
        self.assertEqual(claudeask.message_text("ERNIE"), "ERNIE ?")   # a name tag, never the question

    def test_safe_label(self):
        self.assertEqual(claudeask.safe_label(" Yes, go live "), "Yes, go live")
        for bad in (None, "", "/commit", "!rm -rf x", "two\nlines", "tab\there", "x" * 61, 5):
            self.assertIsNone(claudeask.safe_label(bad), bad)

    def test_press_counts(self):
        ok = claudeask.press_counts
        texts = {5: "AAA ?", 3: "MEDS"}
        own = claudeask.scroll_s(texts[5])
        # put on at 100, nothing else since: counts once it has scrolled by
        self.assertEqual(ok(5, (100 + own, 101 + own), 100.0, [100.0], [3, 5], texts), (True, ""))
        self.assertFalse(ok(5, (100 + own - 1, 101 + own), 100.0, [100.0], [3, 5], texts)[0])
        self.assertFalse(ok(5, (200, 201), 100.0, [100.0, 199.0], [3, 5], texts)[0])          # meds just came on
        self.assertFalse(ok(5, (200, 201), 100.0, [100.0, 198.0], [3, 5], texts)[0])
        self.assertFalse(ok(5, (200, 201), 100.0, [100.0, 200.5], [3, 5], texts)[0])          # or went off
        self.assertTrue(ok(5, (200, 201), 100.0, [100.0, 197.0], [3, 5], texts)[0])           # a round since
        # cut off by meds a second after it came on: a whole round of the clock's messages first
        rnd = sum(claudeask.scroll_s(t) + claudeask.GAP_S for t in texts.values())
        self.assertFalse(ok(5, (100 + own + 5, 101 + own + 5), 100.0, [100.0, 101.0], [3, 5], texts)[0])
        self.assertTrue(ok(5, (101 + rnd, 102 + rnd), 100.0, [100.0, 101.0], [3, 5], texts)[0])
        self.assertFalse(ok(5, (200, 201), 100.0, [100.0], [5, 3], texts)[0])                 # the oldest of two
        self.assertTrue(ok(5, (200, 201), 100.0, [100.0], [5], texts)[0])                     # alone
        self.assertFalse(ok(5, None, 100.0, [100.0], [5], texts)[0])                          # link was down
        self.assertFalse(ok(5, (200, 201), None, [], [5], texts)[0])


class Files(unittest.TestCase):
    """Session files, transcripts and hook files in a temporary home."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.sessions = root / "claude-code-sessions" / "a" / "b"
        self.sessions.mkdir(parents=True)
        self.projects, self.hooks = root / "projects", root / "hooks"
        (self.projects / "p").mkdir(parents=True)
        self.hooks.mkdir()
        self.patches = [mock.patch.object(claudeask, "APP", root), mock.patch.object(claudeask, "PROJECTS", self.projects),
                        mock.patch.object(claudeask, "HOOKS", self.hooks),
                        mock.patch.object(claudeask, "SESSIONS", str(root / "claude-code-sessions" / "*" / "*" / "local_*.json"))]
        for p in self.patches:
            p.start()
        self.now = time.time()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def session(self, sid, title, ask, actions, age_s=60, blocked=True, state="done", extra=(), focused=0):
        cli = f"cli-{sid}"
        edge = int((self.now - age_s) * 1000)
        d = {"sessionId": sid, "title": title, "cliSessionId": cli, "lastAssistantUuid": "u1", "postTurnSummaryFor": "u1",
             "postTurnSummary": {"status_category": "blocked" if blocked else "done", "needs_action": "Something"},
             "lastTurnEdgeAt": edge, "latestUserFrameAt": edge - 1000, "isArchived": False, "lastFocusedAt": focused}
        (self.sessions / f"{sid}.json").write_text(json.dumps(d))
        lines = [user("start"), box(ask, actions), *extra]
        (self.projects / "p" / f"{cli}.jsonl").write_text("\n".join(json.dumps(e) for e in lines) + "\n")
        (self.hooks / cli).write_text(f"123 {state}\n/x\n/y\n")
        return d

    def test_questions(self):
        self.session("local_a", "Ernie: x", "Which first?", [{"label": "Slice one"}, {"label": "Later"}], age_s=600)
        self.session("local_b", "Chief: y", "Commit?", [{"action": "commit"}, {"label": "Not yet"}], age_s=300)
        self.session("local_c", "Poindexter: z", "Allow?", [{"label": "Yes"}], age_s=200, state="asking")
        self.session("local_f", "Odd: u", "Run it?", [{"label": "/commit"}], age_s=150)
        self.session("local_d", "Old: w", "Still?", [{"label": "Yes"}], age_s=claudeask.MAX_AGE_S + 60)
        self.session("local_e", "Done: v", "No", [{"label": "Yes"}], blocked=False)
        asker = claudeask.ClaudeAsk(dry=True)
        with mock.patch.object(claudeask, "MAX_ITEMS", 5):
            items = asker.questions(self.now)
        self.assertEqual([i["sid"] for i in items], ["local_f", "local_c", "local_b", "local_a"])   # newest first
        self.assertEqual([i["label"] for i in items], [None, None, None, "Slice one"])  # command, card, app action, words
        self.assertEqual(items[3]["text"], "ERNIE ?")
        self.assertEqual(items[3]["words"], "Which first?")
        self.assertEqual(items[3]["color"], claudeask.COLOR)
        self.assertEqual(len(asker.questions(self.now)), claudeask.MAX_ITEMS)
        self.assertEqual(asker.answer(items[3]), "would have typed 'Slice one' (dry run)")

    def test_answer_checks_again(self):
        self.session("local_a", "Ernie: x", "Which first?", [{"label": "Slice one"}])
        asker = claudeask.ClaudeAsk(dry=True)
        item = asker.questions(self.now)[0]
        self.session("local_a", "Ernie: x", "Which first?", [{"label": "Slice two"}])           # a new box
        self.assertIn("changed", asker.answer(item))
        self.session("local_a", "Ernie: x", "Which first?", [{"label": "Slice one"}], state="waiting")
        self.assertIn("permission card", asker.answer(item))
        self.session("local_a", "Ernie: x", "Which first?", [{"label": "Slice one"}], extra=[user("done it")])
        self.assertIn("changed", asker.answer(item))
        self.session("local_a", "Ernie: x", "Which first?", [{"label": "Slice one"}], blocked=False)
        self.assertIn("moved on", asker.answer(item))

    def typing(self, asker, item, windows, popout=None, claude=True):
        brought = []
        with mock.patch.object(claudeask, "load_waiting", return_value=mock.Mock(bringUp=brought.append)), \
                mock.patch.object(claudeask, "popout_window", return_value=popout), \
                mock.patch.object(claudeask, "active_window", side_effect=windows), \
                mock.patch.object(claudeask, "is_claude", return_value=claude), \
                mock.patch.object(claudeask, "FRONT_WAIT_S", 0.05), mock.patch("time.sleep"), \
                mock.patch.object(claudeask, "run") as run:
            said = asker.answer(item)
        self.assertEqual(brought, [item["sid"]])
        return said, [c.args for c in run.call_args_list]

    def test_typed_only_once_in_front(self):
        self.session("local_a", "Ernie: x", "Go?", [{"label": "Yes"}])
        asker = claudeask.ClaudeAsk()
        item = asker.questions(self.now)[0]
        # its pop-out: typed once that window is the active one, and still is just before typing
        said, typed = self.typing(asker, item, [5, 5, 7, 7], popout=7)
        self.assertEqual(said, "typed 'Yes'")
        self.assertEqual(typed, [("xdotool", "type", "--clearmodifiers", "--", "Yes"), ("xdotool", "key", "--clearmodifiers", "Return")])
        said, typed = self.typing(asker, item, [5] * 100000, popout=7)
        self.assertIn("didn't come to the front", said)
        self.assertEqual(typed, [])
        said, typed = self.typing(asker, item, [7, 9], popout=7)                 # Greg clicked elsewhere meanwhile
        self.assertIn("another window", said)
        self.assertEqual(typed, [])
        # in the main window: only once the app marks it looked at after the bring-up
        said, typed = self.typing(asker, item, [3] * 100000)
        self.assertIn("didn't come to the front", said)
        self.session("local_a", "Ernie: x", "Go?", [{"label": "Yes"}], focused=int(time.time() * 1000) + 60000)
        said, typed = self.typing(asker, item, [3, 3])
        self.assertEqual(said, "typed 'Yes'")


class OnTheClock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = make_clock(self.tmp.name)
        self.clock.ready = True
        self.fw = self.clock.client
        self.answers = []
        self.clock.claude = mock.Mock(answer=lambda item: self.answers.append(item["label"]) or "typed")
        self.clock.claude_items = [self.question("Go?", "Yes")]

    def tearDown(self):
        self.tmp.cleanup()

    def question(self, ask, label, sid="local_a", age=0):
        return {"id": f"claude:{sid}", "kind": "claude", "sid": sid, "ask": ask, "label": label,
                "text": claudeask.message_text(sid[-1].upper() * 3), "color": claudeask.COLOR, "time": time.time() - age}

    def sync(self):
        async def go():
            await self.clock.sync()
            if self.clock.answering:
                await self.clock.answering
        asyncio.run(go())

    def age(self, s=100):
        """Everything on the clock put there s seconds earlier."""
        self.clock.written_at = {m: t - s for m, t in self.clock.written_at.items()}
        self.clock.changes = [t - s for t in self.clock.changes]

    def test_shown_and_a_press_too_soon_brings_it_back(self):
        self.sync()
        self.assertEqual(self.fw.texts(), ["AAA ?"])
        self.assertEqual(self.fw.msgs[0][1], zclock.rgb(claudeask.COLOR))
        self.fw.press()
        self.sync()                                   # not scrolled by in full: not typed
        self.sync()
        self.assertEqual(self.answers, [])
        self.assertEqual(self.fw.texts(), ["AAA ?"])  # back on, under a new id

    def test_press_after_a_full_scroll_and_then_off(self):
        self.sync()
        self.age()
        self.fw.press()
        self.sync()
        self.assertEqual(self.answers, ["Yes"])
        self.sync()
        self.assertEqual(self.fw.texts(), [])        # answered: off until the question changes

    def test_question_changed_since_shown(self):
        self.sync()
        self.age()
        self.clock.claude_items = [self.question("Go now?", "Yes")]   # a new box, not yet on the clock
        self.fw.press()
        self.sync()
        self.assertEqual(self.answers, [])

    def test_oldest_of_several_is_not_counted(self):
        self.sync()
        self.clock.unread.items = [{"id": "m1", "text": "ORDER SAM", "kind": "mail", "time": time.time()}]
        self.sync()
        claude_mid = self.fw.msgs[0][0]
        self.age()
        self.sync()                                   # a look with both on: the question is the oldest
        self.fw.press(0)
        self.sync()
        self.assertEqual(self.answers, [])
        self.assertNotIn(claude_mid, [m[0] for m in self.fw.msgs])

    def test_nothing_to_type_hides_it(self):
        self.clock.claude_items = [self.question("Flashes OK?", None)]
        self.sync()
        self.fw.press()
        self.sync()
        self.sync()
        self.assertEqual(self.answers, [])
        self.assertEqual(self.fw.texts(), [])

    def test_questions_take_what_room_is_left(self):
        now = time.time()
        self.clock.gtd, self.clock.gtd_titles = True, ["Pay dues"]
        self.clock.claude_items = [self.question("Go?", "Yes", "local_a", 10), self.question("Which?", "A", "local_b", 20)]
        self.sync()
        self.assertEqual(sorted(self.fw.texts()), ["AAA ?", "BBB ?", "TO DO: Pay dues"])
        self.clock.unread.items = [{"id": "m1", "text": "ORDER SAM", "kind": "mail", "time": now}]
        self.sync()
        self.sync()
        self.assertEqual(sorted(self.fw.texts()), ["AAA ?", "ORDER SAM", "TO DO: Pay dues"])

    def test_a_tag_goes_on_ahead_of_the_gtd_item(self):
        """The firmware's inner ring breathes in the oldest message's colour: a name tag goes ahead of the GTD
        item (it's taken off and put back after); the unread list's own items aren't moved."""
        self.clock.gtd, self.clock.gtd_titles = True, ["Pay dues"]
        self.clock.claude_items = []
        self.sync()
        self.assertEqual(self.fw.texts(), ["TO DO: Pay dues"])
        self.clock.claude_items = [self.question("Go?", "Yes")]
        self.sync()
        self.assertEqual(self.fw.texts(), ["AAA ?", "TO DO: Pay dues"])
        self.assertEqual(self.fw.msgs[0][1], zclock.rgb(claudeask.COLOR))
        writes = dict(self.clock.written_at)
        self.sync()
        self.assertEqual(self.clock.written_at, writes)   # settled: nothing more written

    def test_a_rewritten_tag_goes_ahead_again(self):
        self.clock.gtd, self.clock.gtd_titles = True, ["Pay dues"]
        self.sync()
        self.assertEqual(self.fw.texts(), ["AAA ?", "TO DO: Pay dues"])
        self.clock.claude_items = [dict(self.question("Go?", "Yes"), text="ERNIE ?")]   # the session renamed
        self.sync()
        self.assertEqual(self.fw.texts(), ["ERNIE ?", "TO DO: Pay dues"])

    def test_no_typing_from_a_tag(self):
        self.clock.claude = mock.Mock(dry=False, answer=lambda item: self.answers.append(item["label"]) or "typed")
        self.sync()
        self.age()
        self.fw.press()
        self.sync()
        self.assertEqual(self.answers, [])           # claude = true: Greg never read the question on the clock

    def test_a_tag_leaves_the_unread_items_where_they_are(self):
        self.clock.gtd, self.clock.gtd_titles = True, ["Pay dues"]
        self.clock.claude_items = []
        self.clock.unread.items = [{"id": "m1", "text": "ORDER SAM", "kind": "mail", "time": time.time()}]
        self.sync()
        self.assertEqual(self.fw.texts(), ["ORDER SAM", "TO DO: Pay dues"])
        self.clock.claude_items = [self.question("Go?", "Yes")]
        self.sync()
        self.assertEqual(self.fw.texts(), ["ORDER SAM", "AAA ?", "TO DO: Pay dues"])

    def test_a_new_question_puts_its_tag_on_again(self):
        self.clock.gtd, self.clock.gtd_titles = True, ["Pay dues"]
        self.sync()
        self.age()
        tag = self.fw.msgs[0][0]
        put = self.clock.written_at[tag]
        self.clock.claude_items = [self.question("Go now?", "Yes")]   # same session, same tag, a new question
        self.sync()
        self.assertEqual(self.fw.texts(), ["AAA ?", "TO DO: Pay dues"])
        self.assertGreater(self.clock.written_at[self.fw.msgs[0][0]], put)   # it scrolls by again
        self.assertEqual(self.clock.asked[self.fw.msgs[0][0]], "Go now?")

    def test_questions_dont_stop_the_light_shows(self):
        self.clock.ring_unknown = False
        self.clock.rings_until = time.monotonic() + 30
        self.sync()
        self.assertGreater(self.clock.rings_until, 0)                # a new question left the show playing
        noon = time.mktime((2026, 12, 16, 12, 0, 30, 0, 0, -1))
        self.assertIsNone(zshows.why_not(self.clock, noon))


if __name__ == "__main__":
    unittest.main()
