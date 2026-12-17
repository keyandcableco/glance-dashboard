"""Watch a Thunderbird inbox (its local mbox file) and turn matching emails into clock alerts.

Configured per clock in config.toml [clocks.<name>.mail]: inbox path, sender, and subject rules. A rule with
bell = true is a sale: on a clock on our firmware it also plays the party show, and its message carries the box.
With deliveries = true, the carrier's emails in the same inbox put packages coming on the clock (deliveries.py).
Thunderbird appends new mail to the mbox file; we read only the bytes added since last look.
"""
import asyncio
import email
import email.header
import email.policy
import logging
import os
import re

import deliveries
import desktop

POLL_SECONDS = 20

log = logging.getLogger("glanced.mail")


def decode(value):
    try:
        return str(email.header.make_header(email.header.decode_header(value or "")))
    except Exception:
        return value or ""


def alert_for(msg, cfg):
    """cfg: sender, rules [{match, label, color, anim, sound, bell}]; first matching rule wins."""
    if cfg["sender"].lower() not in decode(msg["From"]).lower():
        return None
    subject = " ".join(decode(msg["Subject"]).split())
    for rule in cfg["rules"]:
        m = re.match(rule["match"], subject, re.I)
        if m:
            who = (m.group(1) or "").strip() if m.groups() else ""
            look = {k: rule[k] for k in ("color", "anim", "sound", "priority") if k in rule}
            return {"text": f"{{bell}} {rule['label']} {who}".strip()[:120], **look, **({"bell": True} if rule.get("bell") else {})}
    return None


def split_mbox(chunk):
    # mbox messages start with "From " at the beginning of a line
    parts = re.split(rb"(?:^|\n)(?=From )", chunk)
    return [email.message_from_bytes(p, policy=email.policy.compat32) for p in parts if p.startswith(b"From ")]


async def watch(clock, cfg):
    inbox = cfg["inbox"]
    offset = os.path.getsize(inbox) if os.path.exists(inbox) else 0
    log.info("%s: watching %s from byte %d", clock.name, inbox, offset)
    packages = bool(cfg.get("deliveries")) and getattr(clock, "kind", None) == "zephyr"
    while True:
        await asyncio.sleep(POLL_SECONDS)
        if packages:
            try:
                if deliveries.expire(clock):
                    clock.changed.set()
            except Exception as e:  # a full disk: the watch goes on
                log.warning("%s: deliveries not tidied: %s", clock.name, e)
        try:
            size = os.path.getsize(inbox)
        except OSError:
            continue
        if size < offset:  # Thunderbird compacted the folder; start over from the new end
            offset = size
            continue
        if size == offset:
            continue
        with open(inbox, "rb") as f:
            f.seek(offset)
            chunk = f.read(size - offset)
        # Thunderbird may still be writing the last message; leave a partial tail for next time
        if not chunk.endswith(b"\n"):
            continue
        offset = size
        for msg in split_mbox(chunk):
            if packages:
                try:
                    info = deliveries.read(msg)
                    if info:
                        if deliveries.note(clock, info):
                            clock.changed.set()
                        continue
                except Exception as e:  # an email it can't make sense of mustn't stop the watch, or the sales
                    log.warning("%s: a delivery email not read: %s", clock.name, e)
            alert = alert_for(msg, cfg)
            if not alert:
                continue
            if getattr(clock, "kind", None) != "zephyr":  # a stock clock's notice has no bell
                alert.pop("bell", None)
            try:
                await clock.alert("mail", keep=True, **alert)
                log.info("mail alert: %s", alert["text"])
            except Exception as e:
                log.warning("mail alert failed (%s): %s", e, alert["text"])
            desktop.show_kept(clock, "mail", alert["text"])  # on the laptop too, even with the clock away
