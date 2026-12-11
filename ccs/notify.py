"""Phone pushes through ntfy (https://ntfy.sh or your own ntfy server).

  question  you need to answer something        (priority 4)
  update    worth knowing, no action needed      (priority 2)
  done      work you are waiting for is finished (priority 3)
  urgent    broken now and only you can fix it   (priority 5, sent at any hour)

Non-urgent pushes during quiet_hours are held and sent when they end (the watchdog tick flushes them). Text that
looks like a secret or an email address is refused: a public ntfy topic is readable by anyone who guesses its name.
"""
import json
import os
import re
import time
import urllib.request

from . import config, core

KINDS = {"question": (4, "question"), "update": (2, "information_source"), "done": (3, "white_check_mark"),
         "urgent": (5, "rotating_light")}
SECRET = re.compile(r"[\w.+-]+@[\w-]+\.\w{2,}|\b(sk|ghp|gho|ghs|github_pat|xox[bp]|AIza)[-_A-Za-z0-9]{12,}|-----BEGIN|"
                    r"(?i:password|passwd|secret|token|api[ _-]?key)\s*[:=]\s*\S+|\b[A-Fa-f0-9]{32,}\b")
HELD = os.path.join(config.STATE, "notify-held.json")


def quiet_until(now=None):
    """Epoch at which the current quiet hours end, or 0 when it is not quiet now."""
    q = config.get("quiet_hours").strip()
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", q)
    if not m:
        return 0
    start, end = int(m.group(1)), int(m.group(2))
    now = now or time.time()
    t = time.localtime(now)
    h = t.tm_hour
    quiet = (start <= h or h < end) if start > end else (start <= h < end)
    if not quiet:
        return 0
    day = t.tm_mday + (1 if start > end and h >= start else 0)
    return int(time.mktime((t.tm_year, t.tm_mon, day, end, 0, 0, 0, 0, -1)))


def post(kind, title, body):
    topic = config.get("ntfy_topic").strip()
    if not topic:
        return "no ntfy_topic in ccs.conf; push skipped"
    prio, tag = KINDS[kind]
    msg = {"topic": topic, "title": title, "message": body or title, "priority": prio, "tags": [tag]}
    req = urllib.request.Request(config.get("ntfy_url").rstrip("/"), data=json.dumps(msg).encode(),
                                 headers={"Content-Type": "application/json"})
    if config.get("ntfy_token"):
        req.add_header("Authorization", f"Bearer {config.get('ntfy_token')}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return f"sent (HTTP {r.status})"


def send(kind, title, body="", dry=False):
    """Returns a one-line result. Never raises: a failed push must not break the keeper."""
    if kind not in KINDS:
        return f"unknown kind {kind!r} (question|update|done|urgent)"
    if SECRET.search(f"{title}\n{body}"):
        return "refused: the text looks like it contains a secret or an email address"
    if dry or core.DRY:
        return f"[dry-run] would push {kind}: {title}"
    until = 0 if kind == "urgent" else quiet_until()
    try:
        if until:
            held = _read_held()
            held.append({"kind": kind, "title": title, "body": body, "until": until})
            core.write_atomic(HELD, json.dumps(held))
            return f"held until {time.strftime('%H:%M', time.localtime(until))} (quiet hours)"
        res = post(kind, title, body)
    except Exception as ex:                          # noqa: BLE001
        res = f"failed: {type(ex).__name__}: {ex}"
    core.log(f"notify {kind}: {title} -> {res}")
    return res


def _read_held():
    try:
        with open(HELD) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def flush():
    held = _read_held()
    if not held or quiet_until():
        return
    keep = []
    for h in held:
        if time.time() < h["until"]:
            keep.append(h)
            continue
        try:
            core.log(f"notify {h['kind']} (held): {h['title']} -> {post(h['kind'], h['title'], h['body'])}")
        except Exception as ex:                      # noqa: BLE001
            core.log(f"notify held push failed, kept: {ex}")
            keep.append(h)
    if not core.DRY:
        core.write_atomic(HELD, json.dumps(keep))
