"""deliveries.py: packages coming to the shop from UPS's emails, on the clock's list on their day and on the agenda
ring with their window; delivered, then gone.

    .venv/bin/python -m unittest discover -s tests
"""
import asyncio
import datetime
import email
import email.message
import email.policy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import deliveries  # noqa: E402
import mailwatch  # noqa: E402
import zclock  # noqa: E402
import zrings  # noqa: E402
import zshows  # noqa: E402
from test_zclock import make_clock  # noqa: E402

TRACK = "1Z999AA10123456784"  # UPS's own example number
SENT = "Wed, 16 Dec 2026 11:15:46 -0500"


def ups(subject, body, html=True, sender="UPS <mcinfo@ups.com>", date=SENT):
    msg = email.message.EmailMessage()
    msg["From"], msg["Subject"], msg["Date"] = sender, subject, date
    if html:
        msg.set_content("<html><body>" + "".join(f"<p>{line}</p>" for line in body) + "</body></html>", subtype="html")
    else:
        msg.set_content("\n".join(body))
    return email.message_from_bytes(msg.as_bytes(), policy=email.policy.compat32)  # as mailwatch reads them


TODAY = ups("Your Package is Coming Today", ["Your package is arriving today.", "Estimated Delivery",
                                             "between 11:45 AM - 2:45 PM", TRACK])
TOMORROW = ups("UPS Update: Package Scheduled for Delivery Tomorrow",
               ["Your package is arriving tomorrow.", "Estimated Delivery", "between 9:00 AM - 1:00 PM", TRACK])
SHIPPED = ups("Your Package Has Shipped", ["Estimated Delivery", "between 11:45 AM - 2:45 PM", "Change Delivery", TRACK])
NOTICE = ups(f"UPS Ship Notification, Tracking Number {TRACK}",
             ["Scheduled Delivery Date: Friday, 12/18/2026", f"Tracking Number: {TRACK}"], html=False)
DELIVERED = ups("UPS Update: Package Delivered", ["Your package was delivered.", "Delivered", TRACK],
                date="Wed, 16 Dec 2026 14:59:32 -0500")
DAY = datetime.date(2026, 12, 16)


class Reading(unittest.TestCase):
    def test_what_each_says(self):
        self.assertEqual(deliveries.read(TODAY), {"tracking": TRACK, "state": "day", "day": DAY, "window": (705, 885)})
        self.assertEqual(deliveries.read(TOMORROW)["day"], DAY + datetime.timedelta(days=1))
        self.assertEqual(deliveries.read(TOMORROW)["window"], (540, 780))
        self.assertEqual(deliveries.read(SHIPPED), {"tracking": TRACK, "state": "window", "day": None, "window": (705, 885)})
        self.assertEqual(deliveries.read(NOTICE), {"tracking": TRACK, "state": "day", "day": datetime.date(2026, 12, 18),
                                                   "window": None})
        self.assertEqual(deliveries.read(DELIVERED)["state"], "delivered")

    def test_not_a_package(self):
        self.assertIsNone(deliveries.read(ups("Your Package is Coming Today", [TRACK], sender="Shop <shop@example.com>")))
        self.assertIsNone(deliveries.read(ups("Your Package is Coming Today", [TRACK], sender="UPS fans <x@groups.com>")))
        self.assertIsNone(deliveries.read(ups("UPS My Choice: new features", ["Sign up today"])))

    def test_odd_ones(self):
        later = deliveries.read(ups("Your package will be delivered tomorrow", ["arriving tomorrow", TRACK]))
        self.assertEqual(later["state"], "day")                              # "will be delivered" isn't delivered
        late = deliveries.read(ups("Your Package Has Shipped", ["between 9:00 PM - 12:00 AM", TRACK]))
        self.assertIsNone(late["window"])                                    # past midnight: no window
        bad = deliveries.read(ups("UPS Ship Notification", ["Scheduled Delivery Date: Friday, 13/45/2026", TRACK],
                                  html=False))
        self.assertEqual((bad["state"], bad["day"]), ("window", None))

    def test_words(self):
        self.assertEqual(deliveries.words((705, 885)), "UPS 11:45-2:45")
        self.assertEqual(deliveries.words((0, 720)), "UPS 12:00-12:00")
        self.assertEqual(deliveries.words(None), "UPS PACKAGE")


class OnTheClock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = make_clock(self.tmp.name)

    def items(self):
        return [i for i in self.clock.unread.items if i.get("kind") == deliveries.KIND]

    def test_coming_then_delivered_then_gone(self):
        self.assertFalse(deliveries.note(self.clock, deliveries.read(SHIPPED)))  # no day yet
        self.assertTrue(deliveries.note(self.clock, deliveries.read(TOMORROW)))
        (item,) = self.items()
        self.assertEqual((item["text"], item["day"], item["window"]), ("UPS 9:00-1:00", "2026-12-17", [540, 780]))
        midnight = datetime.datetime(2026, 12, 17).timestamp()
        self.assertEqual(item["due"], midnight)
        self.assertEqual(zclock.wanted(self.clock.unread.items, midnight - 60), [])  # not before its day
        self.assertEqual(zclock.wanted(self.clock.unread.items, midnight + 60), [item])
        deliveries.note(self.clock, deliveries.read(TODAY))  # a day early after all, with another window
        (item,) = self.items()
        self.assertEqual((item["text"], item["day"]), ("UPS 11:45-2:45", "2026-12-16"))
        with mock.patch("time.time", return_value=midnight - 9 * 3600):
            self.assertTrue(deliveries.note(self.clock, deliveries.read(DELIVERED)))
        self.assertEqual((item["text"], item["color"], item["delivered"]), ("UPS DELIVERED", "LimeGreen", True))
        self.assertFalse(deliveries.note(self.clock, deliveries.read(TODAY)))     # an old email after: stays delivered
        self.assertEqual(item["id"], "delivery:" + TRACK)
        self.assertFalse(deliveries.expire(self.clock, DAY))
        self.assertTrue(deliveries.expire(self.clock, DAY + datetime.timedelta(days=1)))
        self.assertEqual(self.items(), [])

    def test_moved_to_another_day(self):
        deliveries.note(self.clock, deliveries.read(TODAY))
        moved = ups("UPS Update: New Scheduled Delivery Date", ["Scheduled Delivery Date: Friday, 12/18/2026", TRACK],
                    html=False)
        deliveries.note(self.clock, deliveries.read(moved))
        (item,) = self.items()
        self.assertEqual((item["day"], item["window"], item["text"]), ("2026-12-18", None, "UPS PACKAGE"))

    def test_gives_way_and_lets_the_rings_play(self):
        deliveries.note(self.clock, deliveries.read(TODAY))
        now = datetime.datetime(2026, 12, 16, 9, 20).timestamp()
        self.clock.unread.items.append({"id": "p", "kind": "pickup", "text": "PICKUP SAM", "due": now - 60, "time": 1})
        self.assertEqual([i["id"] for i in zclock.wanted(self.clock.unread.items, now)], ["p", "delivery:" + TRACK])
        self.clock.ready = self.clock.client.is_connected = True
        self.clock.ring_unknown = False
        self.clock.shown[4] = ("delivery:" + TRACK, b"")
        self.assertIsNone(zshows.why_not(self.clock, now))

    def test_agenda(self):
        deliveries.note(self.clock, deliveries.read(TODAY))
        now = datetime.datetime(2026, 12, 16, 9, 20).timestamp()
        start = datetime.datetime(2026, 12, 16, 11, 45).timestamp()
        got = [e for e in zrings.agenda_entries(self.clock, now) if e[3] == "delivery"]
        self.assertEqual(got, [(f"delivery:{TRACK}", start, 180, "delivery", "UPS")])
        self.assertEqual([e for e in zrings.agenda_entries(self.clock, start + 181 * 60) if e[3] == "delivery"], [])
        eve = datetime.datetime(2026, 12, 15, 23, 30).timestamp()      # the night before: not yet
        self.assertEqual([e for e in zrings.agenda_entries(self.clock, eve) if e[3] == "delivery"], [])
        self.items()[0]["delivered"] = True
        self.assertEqual([e for e in zrings.agenda_entries(self.clock, now) if e[3] == "delivery"], [])


class FromTheInbox(unittest.TestCase):
    def run_watch(self, cfg_extra):
        with tempfile.TemporaryDirectory() as tmp:
            clock = make_clock(tmp)
            inbox = Path(tmp) / "INBOX"
            inbox.write_bytes(b"")

            async def go():
                task = asyncio.create_task(mailwatch.watch(clock, {"sender": "shop@example.com", "rules": [],
                                                                   "inbox": str(inbox), **cfg_extra}))
                await asyncio.sleep(0.05)
                with open(inbox, "ab") as f:
                    f.write(b"From x Wed Dec 16 11:15:46 2026\n" + TODAY.as_bytes() + b"\n")
                await asyncio.sleep(0.1)
                task.cancel()
            expire = deliveries.expire
            with mock.patch.object(mailwatch, "POLL_SECONDS", 0.01), mock.patch.object(mailwatch.desktop, "show_kept"), \
                    mock.patch.object(deliveries, "expire", lambda clock: expire(clock, DAY)):  # as if it were that day
                asyncio.run(go())
            return [i["text"] for i in clock.unread.items], clock.changed.is_set()

    def test_on_and_off(self):
        self.assertEqual(self.run_watch({"deliveries": True}), (["UPS 11:45-2:45"], True))
        self.assertEqual(self.run_watch({}), ([], False))

    def test_a_failure_doesnt_stop_the_watch(self):
        with mock.patch.object(deliveries, "note", side_effect=OSError("disk full")), \
                self.assertLogs("glanced.mail", "WARNING"):
            self.assertEqual(self.run_watch({"deliveries": True}), ([], False))


if __name__ == "__main__":
    unittest.main()
