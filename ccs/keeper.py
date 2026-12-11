"""The keeper: what the systemd user timers run.

  usage     (every 2 min)  near the usage limit -> PAUSE and tell working sessions to stop cleanly;
                           after the reset -> lift PAUSE and wake the sessions that paused
  watchdog  (every 3 min)  after a network outage or an API error, nudge working sessions to carry on; deliver
                           fired waits; nudge stalled sessions; /compact idle sessions with a large context
  boot      (at login/boot) start every open session that is not running, resumed from its transcript

Nothing runs unless CCS_HOME/state/ARMED exists (`ccs disarm` removes it).
"""
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone

from . import config, core, notify, term
from .core import TAG, log

MSG_PAUSE = (f"{TAG} PAUSE: the usage limit is near ({{when}}). Commit your work in progress, set your checkpoint to "
             "state: paused with the exact next step, push your branch, and end your turn. Start nothing new until the "
             f"{TAG} prompt that says PAUSE is cleared. (Safe to receive twice.)")
MSG_RESUME = (f"{TAG} The usage window has reset and PAUSE is cleared. If you paused for the limit, set your "
              "checkpoint back to state: working and continue from it. If you are waiting or done, reply in one line "
              "and stop. (Safe to receive twice.)")
MSG_NET = (f"{TAG} Your last turn ended on a connection or API error, or the server just got its network back. Re-read "
           "your checkpoint and continue where you stopped. If you are fine, waiting or done, reply in one line and "
           "stop. (Safe to receive twice.)")
MSG_BOOT = (f"{TAG} The server restarted; this session was resumed from its transcript. Background tasks from before "
            "are gone. Read your checkpoint ({checkpoint}) and the end of your inbox ({inbox}, if it exists), then "
            "continue. If PAUSE is in force, stay paused. If your checkpoint says waiting or done, reply in one line "
            "and stop.")
MSG_STALL = (f"{TAG} Stall check: your checkpoint says working, but you have been idle for {{mins}} min. If what you "
             "waited for has finished, continue from your checkpoint. If you are waiting on something, register it "
             "(`ccs wait {key} --for ... --then ...`) or set state: waiting.")
MSG_POSTCOMPACT = (f"{TAG} Your context was just compacted. Re-read your checkpoint ({{checkpoint}}), the end of your "
                   f"inbox ({{inbox}}, if it exists) and the rules ({config.RULES}), then carry on. If your checkpoint "
                   "says waiting or done, reply in one line and stop.")
TIERS = ("bg", "normal", "critical")


def armed():
    if os.path.exists(config.ARMED):
        return True
    log(f"disarmed ({config.ARMED} missing); doing nothing")
    return False


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_json(path, data):
    if not core.DRY:
        core.write_atomic(path, json.dumps(data, indent=1) + "\n")


# ---------- usage ----------
def fetch_usage():
    """(utilization percent, resets_epoch, window) of the window that decides PAUSE: the weekly one once it is at
    weekly_pause_pct, else the 5-hour one. Reads your plan's usage with Claude Code's own OAuth login. This endpoint
    is not a documented public API: if it changes, set usage_check=off and pauses simply stop happening."""
    fake = os.environ.get("CCS_FAKE_UTIL")
    if fake:
        return float(fake), float(os.environ.get("CCS_FAKE_RESET", time.time() + 3600)), os.environ.get("CCS_FAKE_WINDOW", "5-hour")
    with open(os.path.join(config.CLAUDE_HOME, ".credentials.json")) as f:
        tok = json.load(f)["claudeAiOauth"]["accessToken"]
    # the token goes to curl on stdin (a header file), never on its command line where `ps` would show it
    r = subprocess.run(["curl", "-s", "--max-time", "15", "-w", "\n%{http_code}", "-H", "@-",
                        "-H", "anthropic-beta: oauth-2025-04-20", "https://api.anthropic.com/api/oauth/usage"],
                       input=f"Authorization: Bearer {tok}\n", capture_output=True, text=True)
    body, _, code = r.stdout.rpartition("\n")
    if code != "200":
        raise RuntimeError(f"usage endpoint HTTP {code or 'none'} (401: login expired; any running session refreshes it)")
    data = json.loads(body)
    try:
        core.write_atomic(os.path.join(config.RUNTIME, "usage.json"), json.dumps(
            {k: {"utilization": (data.get(k) or {}).get("utilization"), "resets_at": (data.get(k) or {}).get("resets_at")}
             for k in ("five_hour", "seven_day")} | {"at": time.time()}))
    except OSError:
        pass
    wk = data.get("seven_day") or {}
    if wk.get("resets_at") and float(wk.get("utilization") or 0) >= config.num("weekly_pause_pct", 97):
        return float(wk["utilization"]), datetime.fromisoformat(wk["resets_at"]).timestamp(), "weekly"
    fh = data.get("five_hour") or {}
    reset = datetime.fromisoformat(fh["resets_at"]).timestamp() if fh.get("resets_at") else time.time() + 5 * 3600
    return float(fh.get("utilization") or 0), reset, "5-hour"


def prio(s):
    v = config.get(f"prio.{s['key']}") or "normal"
    return v if v in TIERS else "normal"


def session_limit(s, window):
    if window == "weekly":
        return config.num("weekly_pause_pct", 97)
    t = prio(s)
    return config.num("pause_pct" if t == "normal" else f"pause_pct.{t}", 90)


def pause_limit(ss, window):
    lims = [session_limit(s, window) for s in ss]
    return min(lims) if lims else session_limit({"key": ""}, window)


def notify_pause(p):
    """Tell every session that is spending usage (mid-turn, or checkpoint working) once per PAUSE; retried each tick
    until it could be typed. Higher-priority sessions are told only once usage passes their own limit."""
    live = core.registry()
    when = (f"{p.get('window', '5-hour')} window at {p.get('utilization', 0):.0f}%, resets "
            f"{datetime.fromtimestamp(p.get('resets_epoch', time.time())):%a %H:%M}")
    for s in core.sessions():
        stamp = core.stamp_path(f"pause-told-{s['key']}")
        if os.path.exists(stamp) and open(stamp).read().strip() == str(p.get("written")):
            continue
        if p.get("utilization", 0) < session_limit(s, p.get("window", "5-hour")):
            continue
        st = core.checkpoint_state(s)
        if not (st == "working" or (s["name"] in live and core.is_busy(s, live))):
            continue
        if core.type_prompt(s, live, MSG_PAUSE.format(when=when), f"PAUSE notice, checkpoint={st}", force_gap=True,
                            queue=True) and not core.DRY:
            with open(stamp, "w") as f:
                f.write(str(p.get("written")))


def cmd_usage():
    if not armed() or not config.on("usage_check"):
        return
    now = time.time()
    p = read_json(config.PAUSE)
    try:
        util, reset, window = fetch_usage()
        log(f"{window} usage {util:.0f}%, resets {datetime.fromtimestamp(reset):%a %H:%M}")
    except Exception as ex:                          # noqa: BLE001 - any failure means "unknown", never "pause"
        util = reset = window = None
        log(f"usage unavailable: {ex}")
    limit = pause_limit(core.sessions(), window or (p or {}).get("window", "5-hour"))
    if p is None:
        if util is not None and util >= limit and now < reset:
            p = dict(resets_epoch=reset, resume_after_epoch=reset + config.num("resume_grace_s", 120),
                     resets_at=datetime.fromtimestamp(reset, timezone.utc).isoformat(), utilization=util,
                     window=window, written=datetime.now(timezone.utc).isoformat())
            if core.DRY:
                log(f"[dry-run] would write PAUSE {p}")
                return
            save_json(config.PAUSE, p)
            if os.path.exists(config.RESUME):
                os.unlink(config.RESUME)
            log(f"PAUSE: {window} {util:.0f}% >= {limit:.0f}%")
            notify.send("update", f"Agents pausing: {window} usage {util:.0f}%",
                        f"They resume about {datetime.fromtimestamp(p['resume_after_epoch']):%H:%M}.")
            notify_pause(p)
        return
    due = now >= p.get("resume_after_epoch", 0)
    if not due and util is not None and util < limit and window == p.get("window") and reset > p.get("resets_epoch", 0) + 60:
        due = True                                   # the endpoint already shows a fresh window
    if not due:
        if util is not None and window == p.get("window") and util > p.get("utilization", 0):
            p["utilization"] = util
            save_json(config.PAUSE, p)
        notify_pause(p)
        return
    if core.DRY:
        log("[dry-run] would lift PAUSE and wake paused sessions")
        return
    os.unlink(config.PAUSE)
    save_json(config.RESUME, dict(resumed=datetime.now(timezone.utc).isoformat(), after=p))
    log("PAUSE lifted; waking sessions")
    notify.send("update", "Agents resuming", "The usage window has reset; paused agents are being told to continue.")
    live = core.registry()
    for s in core.sessions():
        st = core.checkpoint_state(s)
        if st == "paused" or (st == "working" and core.last_error(s)):
            if not core.type_prompt(s, live, MSG_RESUME, f"resume after reset, checkpoint={st}", force_gap=True):
                open(core.stamp_path(f"resume-pending-{s['key']}"), "w").close()


# ---------- watchdog ----------
def net_up():
    if os.environ.get("CCS_NET_UP") in ("0", "1"):     # tests
        return os.environ["CCS_NET_UP"] == "1"
    r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10",
                        config.get("net_check_url")], capture_output=True, text=True)
    return r.stdout.strip() not in ("", "000")


def cmd_watchdog():
    if not armed():
        return
    down = core.stamp_path("net-down-since")
    if not net_up():
        if not os.path.exists(down):
            with open(down, "w") as f:
                f.write(str(time.time()))
        log("network down; waiting")
        return
    recovered = os.path.exists(down)
    if recovered:
        os.unlink(down)
        log("network back")
    notify.flush()
    if os.path.exists(config.PAUSE):
        return                                       # the usage tick owns waking after a PAUSE
    ss = core.sessions()
    live = core.registry()
    refresh_ids(ss, live)
    for s in ss:
        if s["name"] not in live and term.mux().up(s["term"]) and term.trust_prompt(term.mux().view(s["term"])):
            core.accept_trust(s)
        st = core.checkpoint_state(s)
        pending = core.stamp_path(f"resume-pending-{s['key']}")
        if os.path.exists(pending):
            if st in ("done", "waiting") or core.type_prompt(s, live, MSG_RESUME, "resume retry", force_gap=True):
                os.unlink(pending)
            continue
        if st != "working":
            continue
        err = core.last_error(s)
        if err and err[0] == "authentication_failed":
            if not os.path.exists(config.ALERT):
                notify.send("urgent", "Claude login expired", f"{s['key']} stopped: run /login in any session.")
            if not core.DRY:
                core.write_atomic(config.ALERT, f"{datetime.now():%F %T} {s['key']}: {err[1]}\nRun /login.\n")
            continue
        if err and err[0] == "rate_limit":
            continue                                 # PAUSE handles limits; a nudge now would hit the wall again
        if err or recovered:
            core.type_prompt(s, live, MSG_NET, "network back" if recovered else f"API error: {err[1]}")
    live = core.registry()
    wait_pass(ss, live)
    stall_pass(ss, live)
    compact_pass(ss, live)


def refresh_ids(ss, live):
    """A session that came back under a new id (e.g. after /clear or a fork) is recorded so --resume uses it."""
    for s in ss:
        e = live.get(s["name"])
        if e and e.get("cwd") == s["cwd"] and e.get("sessionId") and e["sessionId"] != s["sid"] and not core.DRY:
            log(f"{s['key']}: session id {s['sid']} -> {e['sessionId']}")
            core.update(s["key"], sid=e["sessionId"])
            s["sid"] = e["sessionId"]


# ---------- waits ----------
def _sh(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as ex:
        return None, str(ex)


def check_cond(cond):
    """(fired, detail). file:PATH | unit-inactive:UNIT | gh-run:ID[@owner/repo] | pr-checks:N[@owner/repo] |
    log:PATH~REGEX | at:EPOCH"""
    kind, _, arg = cond.partition(":")
    if kind == "file":
        return os.path.exists(arg), arg
    if kind == "at":
        return time.time() >= float(arg), datetime.fromtimestamp(float(arg)).strftime("%a %H:%M")
    if kind == "unit-inactive":
        for scope in (["--user"], []):
            _, out = _sh(["systemctl", *scope, "show", "-p", "LoadState,ActiveState,Result", arg], 5)
            d = dict(ln.split("=", 1) for ln in (out or "").splitlines() if "=" in ln)
            if d.get("LoadState") == "loaded" or d.get("ActiveState") in ("active", "activating", "deactivating"):
                st = d.get("ActiveState", "?")
                return st in ("inactive", "failed"), f"{arg} {st} (result {d.get('Result', '?')})"
        return True, f"{arg} not found"
    if kind in ("gh-run", "pr-checks"):
        ref, _, repo = arg.partition("@")
        rx = ["-R", repo] if repo else []
        if kind == "gh-run":
            rc, out = _sh(["gh", "run", "view", ref, *rx, "--json", "status,conclusion"])
            if rc != 0:
                return False, f"gh error: {(out or '')[:80]}"
            d = json.loads(out)
            return d.get("status") == "completed", f"run {ref} {d.get('status')} {d.get('conclusion') or ''}".strip()
        rc, _ = _sh(["gh", "pr", "checks", ref, *rx])
        return rc in (0, 1), {0: f"PR {ref} checks passed", 1: f"PR {ref} checks FAILED"}.get(rc, "pending")
    if kind == "log":
        path, _, rx = arg.partition("~")
        lines = core.tail_lines(path, 262144)
        if not lines and not os.path.exists(path):
            return False, f"{path} missing"
        m = re.search(rx, "\n".join(lines), re.M)
        return bool(m), (m.group(0)[:100] if m else "")
    return False, f"unknown condition {cond!r}"


def read_waits():
    out = []
    if os.path.isdir(config.WAITS):
        for f in sorted(os.listdir(config.WAITS)):
            if f.endswith(".json"):
                w = read_json(os.path.join(config.WAITS, f))
                if w:
                    out.append(w)
    return out


def save_wait(w):
    save_json(os.path.join(config.WAITS, f"{w['id']}.json"), w)


def drop_wait(w):
    if not core.DRY:
        try:
            os.unlink(os.path.join(config.WAITS, f"{w['id']}.json"))
        except OSError:
            pass


def wait_pass(ss, live):
    """Deliver fired waits: into the inbox at once, typed into the session as soon as it can be (queued if busy).
    Delivered waits are kept 24 h; unfired ones expire at their --max."""
    by_key = {s["key"]: s for s in ss}
    now = time.time()
    for w in read_waits():
        if w.get("delivered"):
            if now - w["delivered"] > 86400:
                drop_wait(w)
            continue
        s = by_key.get(w["key"])
        if not w.get("fired") and now > w.get("expires", now + 1):
            log(f"wait {w['id']} for {w['key']} expired ({w['cond']})")
            if s:
                core.inbox_append(s, f"Your wait {w['id']} ({w['cond']}) expired without firing.", "ccs")
            drop_wait(w)
            continue
        if not w.get("fired"):
            fired, detail = check_cond(w["cond"])
            if not fired:
                continue
            w["fired"], w["detail"] = now, detail
            save_wait(w)
            log(f"wait {w['id']} for {w['key']} fired: {detail}")
        if not s:
            continue                                 # closed: kept until it is reopened or expires
        msg = f"{TAG} wait {w['id']} done ({w.get('detail', '')}): {w['then']}"
        if not w.get("inboxed"):
            core.inbox_append(s, msg, f"wait {w['id']}")
            w["inboxed"] = now
            save_wait(w)
        if s["name"] not in live:
            continue
        if core.type_prompt(s, live, msg, f"wait {w['id']}", force_gap=True, queue=True):
            w["delivered"] = time.time()
            save_wait(w)
            t = by_key.get(w.get("tell") or "")
            if t and t["key"] != s["key"]:
                line = f"{TAG} wait {w['id']} for {s['key']} fired ({w.get('detail', '')}); it was told: {w['then'][:200]}"
                core.inbox_append(t, line, f"wait {w['id']}")
                core.type_prompt(t, live, line, f"wait {w['id']} tell", force_gap=True, queue=True)


def stall_pass(ss, live):
    """A working session idle at its prompt, transcript untouched for stall_min and no open wait: one nudge per
    stall, and one line to the lead. The lead itself is exempt."""
    limit = config.num("stall_min", 45) * 60
    if limit <= 0:
        return
    lead = config.get("lead")
    open_waits = {w["key"] for w in read_waits() if not w.get("fired")}
    stalled = []
    for s in ss:
        if s["key"] == lead or s["key"] in open_waits or core.checkpoint_state(s) != "working":
            continue
        e = live.get(s["name"])
        if not e or e.get("status") != "idle" or core.is_busy(s, live):
            continue
        try:
            mt = os.path.getmtime(core.transcript(s))
        except OSError:
            continue
        if time.time() - mt < limit:
            continue
        stamp = core.stamp_path(f"stall-{s['key']}")
        if os.path.exists(stamp) and open(stamp).read().strip() == str(int(mt)):
            continue
        mins = int((time.time() - mt) / 60)
        if core.type_prompt(s, live, MSG_STALL.format(mins=mins, key=s["key"]), f"stall {mins} min"):
            if not core.DRY:
                with open(stamp, "w") as f:
                    f.write(str(int(mt)))
            stalled.append(f"{s['key']} ({mins} min)")
    g = next((x for x in ss if x["key"] == lead), None)
    if stalled and g:
        line = f"{TAG} Stalled (checkpoint working, idle, nudged once): {', '.join(stalled)}."
        core.inbox_append(g, line, "ccs stall check")
        core.type_prompt(g, live, line, "stall report", force_gap=True, queue=True)


# ---------- compaction ----------
def compact_pass(ss, live):
    """/compact sessions that finished a round (idle, checkpoint done|waiting) with context over compact_threshold,
    once per round; when the compaction has landed, point them back at their checkpoint."""
    if not config.on("compact_enabled"):
        return
    threshold = config.num("compact_threshold", 150000)
    path = os.path.join(config.STATE, "compact.json")
    state = read_json(path) or {}
    changed = False
    for s in ss:
        rec = state.setdefault(s["key"], {"armed": True})
        st = core.checkpoint_state(s)
        if rec.get("pending"):
            tokens, at = core.context_tokens(s)
            if at and at >= rec["pending"] - 5:
                msg = MSG_POSTCOMPACT.format(checkpoint=s["checkpoint"], inbox=core.inbox_path(s))
                if core.type_prompt(s, live, msg, "after compaction", force_gap=True):
                    log(f"{s['key']}: compacted to {tokens} tokens")
                    rec.pop("pending")
                    changed = True
            elif time.time() - rec["pending"] > 45 * 60:
                rec.pop("pending")
                changed = True
            continue
        if st == "working" and not rec.get("armed", True):
            rec["armed"] = changed = True
        if st not in ("done", "waiting") or not rec.get("armed", True):
            continue
        tokens, _ = core.context_tokens(s)
        if tokens < threshold:
            continue
        focus = (f"Keep: who you are ({s['name']}), your task and what you own, your checkpoint ({s['checkpoint']}) "
                 "and exact next step, open threads with others. Drop finished detail.")
        if core.type_prompt(s, live, f"/compact {focus}", f"compact at {tokens} tokens", force_gap=True):
            rec.update(armed=False, pending=time.time(), tokens=tokens)
            changed = True
    if changed:
        save_json(path, state)


# ---------- boot ----------
def cmd_boot():
    if not armed():
        return
    for _ in range(40):                              # wait up to 20 min for the network
        if net_up():
            break
        log("no network yet; retrying in 30 s")
        time.sleep(30)
    started, failed = [], []
    for s in core.sessions():
        if core.running(s):
            log(f"{s['key']}: already running")
            continue
        if core.checkpoint_state(s) == "done":
            log(f"{s['key']}: checkpoint says done; not started")
            continue
        ok, why = core.start_gate(s["key"])
        if not ok:
            log(f"{s['key']}: starting anyway ({why}): boot brings every session back")
        if core.start(s, gate=False):
            started.append(s)
        else:
            failed.append(s["key"])
    live = core.registry()
    for s in started:
        msg = MSG_BOOT.format(checkpoint=s["checkpoint"], inbox=core.inbox_path(s))
        if not core.type_prompt(s, live, msg, "boot recovery", force_gap=True) and not core.DRY:
            open(core.stamp_path(f"resume-pending-{s['key']}"), "w").close()
    if failed:
        notify.send("urgent", "Agents did not come back after a restart", f"{', '.join(failed)}: run `ccs ls`.")
    log("boot recovery done" + (f"; FAILED: {failed}" if failed else ""))
