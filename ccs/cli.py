"""ccs - run a team of Claude Code sessions on a server and steer it from anywhere.

Every agent is a normal interactive Claude Code session in its own tmux (or screen) session, listed in
CCS_HOME/sessions, reachable from the Claude app through Remote Control, and kept alive by the keeper timers
(usage-limit pause and wake-up, network watchdog, restart after a reboot). Add --dry-run to any command that changes
something.

LOOK
  ccs ls [--all] [--json]          every agent: running state, checkpoint state, context size, model
  ccs status                       keeper: armed, PAUSE, usage window, timers
  ccs peek <key> [-n 40]           what its terminal shows now
  ccs log <key> [-n 3]             its last replies (from the transcript; cheap)
  ccs cp <key>                     its checkpoint
  ccs asks                         every `needs-human:` line in open agents' checkpoints

TALK
  ccs send <key> <text...|->       type a message into it (waits up to --wait 120 s for its prompt; --queue types
           [--from NAME] [--queue] it mid-turn). Always kept in its inbox; over 400 characters only a pointer is typed
  ccs attach <key>                 open its live terminal (detach: Ctrl-b d for tmux, Ctrl-a d for screen)
  ccs order <text...> [--by NAME]  record an order in orders.log; prints its id for briefs and messages

LIFECYCLE
  ccs new <key> "<Name>" [cwd] [--team T] [--model M] [--effort E] [--prio bg|normal|critical]
          [--brief "text" | --brief-file F] [--no-start]
                                   register, start, and give it its first message (team = first word of Name)
  ccs start|stop|restart <key>...  stop types /exit and closes it (no restart at boot); --force if it is working
  ccs reopen <key>...              un-close and resume it from its transcript
  ccs kill <key> --yes             last resort: kill its terminal session
  ccs model <key> [M|default]      show or set its model (opus, sonnet, haiku, or a full id); applies at next start
  ccs effort <key> [E|default]     show or set its effort (low|medium|high|xhigh|max); applies at next start
  ccs wait <key> --for COND --then "msg" [--tell KEY] [--max 7d]
                                   the keeper checks COND every 3 min, then types msg into it. COND: file:PATH |
                                   unit-inactive:UNIT | gh-run:ID[@owner/repo] | pr-checks:N[@owner/repo] |
                                   log:PATH~REGEX | at:HH:MM
  ccs waits | ccs wait-cancel <id>
  ccs resume <key>...|--all        tell paused agents to carry on now

SETUP
  ccs init                         create CCS_HOME (config, rules, sessions) and arm the keeper
  ccs arm | ccs disarm             switch every keeper action on or off
  ccs verify [key...]              PASS/FAIL: is the keep-alive really covering these agents
  ccs lint                         every checkpoint has a known state: line
  ccs notify question|update|done|urgent "title" ["body"] [--dry]   push to your phone (ntfy)
  ccs tick usage|watchdog | ccs boot   what the systemd units run
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta

from . import config, core, keeper, notify, term

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES = os.path.join(SRC, "templates")
INBOX_INLINE = 400
MODELS = {"opus", "sonnet", "haiku", "opusplan", "default"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def die(msg, code=1):
    print(f"ccs: {msg}", file=sys.stderr)
    sys.exit(code)


def say(msg):
    print(msg, flush=True)


class Args:
    VALUED = {"team", "model", "effort", "prio", "brief", "brief-file", "wait", "from", "n", "for", "then", "tell",
              "max", "by", "note"}

    def __init__(self, argv):
        self.pos, self.opt, self.flags = [], {}, set()
        i = 0
        while i < len(argv):
            x = argv[i]
            if x.startswith("-") and x != "-" and not x.lstrip("-").isdigit():
                name = x.lstrip("-")
                if name in self.VALUED:
                    if i + 1 >= len(argv):
                        die(f"{x} needs a value")
                    self.opt[name] = argv[i + 1]
                    i += 1
                else:
                    self.flags.add(name)
            else:
                self.pos.append(x)
            i += 1

    def num(self, name, default):
        try:
            return int(self.opt.get(name, default))
        except ValueError:
            die(f"--{name} must be a number")


def need(a, n, usage):
    if len(a.pos) < n:
        die(f"usage: ccs {usage}")
    return a.pos


def get(key, open_only=False):
    s = core.find(key)
    if not s:
        die(f"no agent {key!r} (known: {', '.join(e['key'] for e in core.all_entries()) or 'none yet'})")
    if open_only and s["off"]:
        die(f"{key} is closed; `ccs reopen {key}` first")
    return s


def flag_value(extra, flag):
    m = re.search(rf"--{flag}[ =](\S+)", extra or "")
    return m.group(1).strip("'\"") if m else None


def with_flag(extra, flag, value):
    extra = re.sub(rf"\s*--{flag}[ =]\S+", "", extra or "").strip()
    return f"{extra} --{flag} {value}".strip() if value else extra


# ---------- look ----------
def state_of(s, live):
    if s["off"]:
        return "closed"
    if s["name"] in live:
        return "busy" if core.is_busy(s, live) else "idle"
    return "term-only" if term.mux().up(s["term"]) else "DOWN"


def fmt_tok(n):
    return f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def cmd_ls(a):
    live = core.registry()
    rows = []
    for s in core.all_entries():
        if s["off"] and "all" not in a.flags and "json" not in a.flags:
            continue
        tokens, _ = core.context_tokens(s)
        rows.append(dict(key=s["key"], name=s["name"], state=state_of(s, live), checkpoint=core.checkpoint_state(s),
                         context=tokens, model=flag_value(s["extra"], "model") or "default",
                         effort=flag_value(s["extra"], "effort") or "default", prio=keeper.prio(s), cwd=s["cwd"],
                         term=s["term"]))
    if "json" in a.flags:
        say(json.dumps({"agents": rows, "pause": keeper.read_json(config.PAUSE),
                        "armed": os.path.exists(config.ARMED)}, indent=1))
        return
    if not rows:
        say('no agents yet. Start one: ccs new lead "Lead" ~/work')
        return
    say(f"{'KEY':<10} {'NAME':<22} {'STATE':<9} {'CHECKPOINT':<10} {'CONTEXT':>7}  MODEL/EFFORT")
    for r in rows:
        say(f"{r['key']:<10} {r['name'][:22]:<22} {r['state']:<9} {r['checkpoint']:<10} {fmt_tok(r['context']):>7}  "
            f"{r['model']}/{r['effort']}")
    if os.path.exists(config.PAUSE):
        p = keeper.read_json(config.PAUSE) or {}
        say(f"PAUSE in force ({p.get('window')} {p.get('utilization', 0):.0f}%), lifts about "
            f"{datetime.fromtimestamp(p.get('resume_after_epoch', 0)):%a %H:%M}")


def cmd_status(a):
    say(f"home      {config.CCS_HOME}")
    say(f"armed     {'yes' if os.path.exists(config.ARMED) else 'NO (ccs arm)'}")
    say(f"terminal  {term.mux().name}")
    p = keeper.read_json(config.PAUSE)
    say(f"PAUSE     {'in force: ' + json.dumps(p) if p else 'no'}")
    if os.path.exists(config.ALERT):
        say(f"ALERT     {open(config.ALERT).read().strip()}")
    if config.on("usage_check"):
        try:
            u, r, w = keeper.fetch_usage()
            say(f"usage     {w} window {u:.0f}%, resets {datetime.fromtimestamp(r):%a %H:%M}")
        except Exception as ex:                      # noqa: BLE001
            say(f"usage     unavailable ({ex})")
    else:
        say("usage     check off (usage_check=off)")
    for unit in ("ccs-usage.timer", "ccs-watchdog.timer", "ccs-boot.service"):
        r = subprocess.run(["systemctl", "--user", "is-enabled", unit], capture_output=True, text=True)
        say(f"unit      {unit}: {r.stdout.strip() or 'not installed'}")


def cmd_peek(a):
    s = get(need(a, 1, "peek <key> [-n 40]")[0])
    if not term.mux().up(s["term"]):
        die(f"{s['key']} is not running")
    for line in term.mux().view(s["term"])[-a.num("n", 40):]:
        say(line)


def cmd_log(a):
    s = get(need(a, 1, "log <key> [-n 3]")[0])
    out = []
    for line in reversed(core.tail_lines(core.transcript(s), 2_000_000)):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") != "assistant" or e.get("isSidechain"):
            continue
        c = (e.get("message") or {}).get("content")
        text = c if isinstance(c, str) else "\n".join(x.get("text", "") for x in (c or []) if isinstance(x, dict) and x.get("type") == "text")
        if text.strip():
            out.append(f"--- {e.get('timestamp', '')[:19]}\n{text.strip()}")
            if len(out) >= a.num("n", 3):
                break
    say("\n".join(reversed(out)) or f"{s['key']}: no replies in its transcript yet")


def cmd_cp(a):
    s = get(need(a, 1, "cp <key>")[0])
    try:
        say(open(s["checkpoint"]).read().rstrip())
    except OSError:
        die(f"no checkpoint at {s['checkpoint']}")


def cmd_asks(a):
    found = False
    for s in core.sessions():
        try:
            for line in open(s["checkpoint"]):
                if line.lower().startswith("needs-human:"):
                    say(f"{s['key']}: {line.split(':', 1)[1].strip()}")
                    found = True
        except OSError:
            pass
    if not found:
        say("nothing waiting on you")


# ---------- talk ----------
def wait_idle(s, seconds):
    end = time.time() + seconds
    while True:
        live = core.registry()
        v = term.mux().view(s["term"])
        if s["name"] in live and not core.is_busy(s, live) and term.ready(v) and not term.draft(v):
            return True
        if time.time() >= end:
            return False
        time.sleep(3)


def deliver(s, text, wait, queue=False):
    if not wait_idle(s, wait) and not queue:
        die(f"{s['key']} is busy or has unsent text in its input box; nothing typed (the message is in its inbox). "
            f"Retry with --wait 600, or --queue to type it mid-turn")
    if not core.type_prompt(s, core.registry(), text, "send", force_gap=True, queue=queue):
        die(f"{s['key']}: could not type the message (see the line above); it is in its inbox")
    say(f"{s['key']}: sent")


def cmd_send(a):
    key = need(a, 2, "send <key> <text...|-> [--from NAME] [--wait S] [--queue]")[0]
    s = get(key)
    words = a.pos[1:]
    text = sys.stdin.read() if words == ["-"] else " ".join(words)
    if not text.strip():
        die("no message text")
    sender = a.opt.get("from") or os.environ.get("CCS_AGENT") or "human"
    path = core.inbox_append(s, text, sender)
    if s["off"] or s["name"] not in core.registry():
        say(f"{key}: not running; message saved in {path} (it is pointed there when it starts)")
        return
    if len(text) > INBOX_INLINE:
        text = f"{core.TAG} New message from {sender} ({len(text)} characters): read the last entry of your inbox {path}"
    else:
        text = f"[from {sender}] {text}"
    deliver(s, text, a.num("wait", 120), "queue" in a.flags)


def cmd_attach(a):
    s = get(need(a, 1, "attach <key>")[0])
    if not term.mux().up(s["term"]):
        die(f"{s['key']} is not running; `ccs start {s['key']}`")
    say(f"attaching to {s['term']}; detach with {term.mux().detach_hint()} (the agent keeps running)")
    cmd = term.mux().attach_cmd(s["term"])
    os.execvp(cmd[0], cmd)


def cmd_order(a):
    text = " ".join(need(a, 1, "order <text...> [--by NAME]"))
    os.makedirs(os.path.dirname(config.ORDERS), exist_ok=True)
    n = 1
    prefix = datetime.now().strftime("%m%d")
    if os.path.exists(config.ORDERS):
        n += sum(1 for ln in open(config.ORDERS) if ln.startswith(prefix + "-"))
    oid = f"{prefix}-{n}"
    if not core.DRY:
        with open(config.ORDERS, "a") as f:
            f.write(f"{oid} {datetime.now():%Y-%m-%d %H:%M} by {a.opt.get('by', 'human')}: {text}\n")
    say(oid)


# ---------- lifecycle ----------
def first_message(s, team, brief_path):
    lead = config.get("lead")
    me = (f"You are {s['name']} (key {s['key']}, team {team}), one of the Claude Code agents on this server. Read the "
          f"rules {config.RULES}")
    if brief_path:
        me += f", your brief {brief_path}"
    me += f", and your checkpoint {s['checkpoint']}; keep its state: line current (working|paused|waiting|done)."
    if s["key"] == lead:
        me += (" You are the lead: you take orders from the human (often from their phone), record them with "
               "`ccs order`, start helpers with `ccs new`, and steer them with `ccs send`.")
    else:
        me += f" When your part is done or you are blocked, tell the lead: `ccs send {lead} \"...\" --from {s['key']}`."
    return me


def cmd_new(a):
    key, name = need(a, 2, 'new <key> "<Name>" [cwd] [--team T] [--model M] [--effort E] [--prio P] '
                           '[--brief TEXT|--brief-file F] [--no-start]')[:2]
    if not core.KEY_RE.match(key):
        die("key: lowercase letters, digits and '-', starting with a letter, at most 24 characters")
    if "|" in name or not name.strip():
        die("name must be non-empty and must not contain '|'")
    for e in core.all_entries():
        if e["key"] == key or e["name"] == name:
            die(f"{e['key']} ({e['name']}) already exists" + (" (closed: `ccs reopen`)" if e["off"] else ""))
    cwd = os.path.realpath(os.path.expanduser(a.pos[2] if len(a.pos) > 2 else os.getcwd()))
    team = a.opt.get("team") or core.team_of(name)
    tdir = os.path.join(config.TEAMS, team)
    extra = ""
    if "model" in a.opt:
        extra = with_flag(extra, "model", check_model(a.opt["model"]))
    if "effort" in a.opt:
        extra = with_flag(extra, "effort", check_effort(a.opt["effort"]))
    s = dict(key=key, name=name, cwd=cwd, sid=str(uuid.uuid4()), term=f"ccs-{key}",
             checkpoint=os.path.join(tdir, "checkpoints", f"{key}.md"), extra=extra, off=False)
    brief = a.opt.get("brief")
    if "brief-file" in a.opt:
        brief = open(a.opt["brief-file"]).read()
    brief_path = os.path.join(tdir, "briefs", f"{key}.md") if brief else None
    if core.DRY:
        say(f"[dry-run] would register: {core.fmt(s)}")
    else:
        for d in ("briefs", "checkpoints", "inbox"):
            os.makedirs(os.path.join(tdir, d), exist_ok=True)
        if brief_path:
            core.write_atomic(brief_path, brief.rstrip("\n") + "\n")
        if not os.path.exists(s["checkpoint"]):
            tpl = open(os.path.join(TEMPLATES, "checkpoint.md")).read()
            core.write_atomic(s["checkpoint"], tpl.replace("{NAME}", name).replace("{KEY}", key)
                              .replace("{BRIEF}", brief_path or "-"))
        lines = core.read_lines()
        core.write_lines(lines + [core.fmt(s)])
        if a.opt.get("prio"):
            if a.opt["prio"] not in keeper.TIERS:
                die(f"--prio must be one of {', '.join(keeper.TIERS)}")
            with open(config.CONF_FILE, "a") as f:
                f.write(f"prio.{key}={a.opt['prio']}\n")
        core.log(f"new {key} = {name} cwd={cwd} team={team} {extra}")
    if core.DRY:
        return
    if "no-start" in a.flags:
        say(f"{key}: registered; start it with `ccs start {key}`")
        return
    if not core.start(s):
        die(f"{key} did not come up; `ccs peek {key}`")
    deliver(s, first_message(s, team, brief_path), 60)
    for _ in range(30):                              # a long first message can sit unsent: confirm a turn started
        if core.is_busy(s, core.registry()) or os.path.exists(core.transcript(s)):
            say(f"{key}: up and working on its first message")
            return
        time.sleep(2)
    say(f"{key}: WARNING: no turn started 60 s after its first message; look with `ccs peek {key}`")


def cmd_start(a):
    ok = True
    keys = need(a, 1, "start <key>...")
    for key in keys:
        s = get(key, open_only=True)
        was = core.running(s)
        ok = core.start(s) and ok
        if not was and ok and os.path.exists(core.inbox_path(s)) and not core.DRY:
            core.type_prompt(s, core.registry(), f"{core.TAG} Started. Read your checkpoint ({s['checkpoint']}) and the "
                             f"newest entries of your inbox ({core.inbox_path(s)}), then carry on.", "start", force_gap=True)
        if ok and not was:
            say(f"{key}: up")
    sys.exit(0 if ok else 1)


def cmd_stop(a):
    ok = True
    for key in need(a, 1, "stop <key>... [--force]"):
        s = get(key)
        done, why = core.exit_session(s, "force" in a.flags)
        if not done:
            say(f"{key}: NOT stopped: {why}")
            ok = False
            continue
        if not s["off"] and not core.DRY:
            core.update(key, off=True)
        core.log(f"stop {key}: {why}")
        say(f"{key}: stopped and closed (`ccs reopen {key}` brings it back)")
    sys.exit(0 if ok else 1)


def cmd_reopen(a):
    for key in need(a, 1, "reopen <key>..."):
        s = get(key)
        if s["off"] and not core.DRY:
            s = core.update(key, off=False)
        a2 = Args([key])
        try:
            cmd_start(a2)
        except SystemExit as ex:
            if ex.code:
                sys.exit(ex.code)


def cmd_restart(a):
    for key in need(a, 1, "restart <key>... [--force]"):
        s = get(key, open_only=True)
        done, why = core.exit_session(s, "force" in a.flags)
        if not done:
            die(f"{key}: not restarted: {why}")
        if not core.start(s, gate=False):
            die(f"{key}: exited but did not come back; `ccs start {key}`")
        say(f"{key}: restarted")


def cmd_kill(a):
    s = get(need(a, 1, "kill <key> --yes")[0])
    if "yes" not in a.flags:
        die("kill ends the terminal session without /exit; pass --yes")
    e = core.registry().get(s["name"])
    term.mux().kill(s["term"])
    if e:                                               # the terminal going away doesn't always end claude (SIGHUP ignored)
        pid = int(e["pid"])
        for sig in (signal.SIGTERM, signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(pid, sig)
            except OSError:
                break
            time.sleep(2)
    core.log(f"kill {s['key']}")
    say(f"{s['key']}: terminal session killed (the line stays open: the next boot restarts it)")


def check_model(m):
    if m in MODELS or re.fullmatch(r"claude-[a-z0-9.-]+", m):
        return m
    die(f"model: one of {', '.join(sorted(MODELS))}, or a full id like claude-sonnet-4-5")


def check_effort(e):
    if e in EFFORTS or e == "default":
        return e
    die(f"effort: one of {', '.join(EFFORTS)} or default")


def cmd_model_effort(a, flag):
    key = need(a, 1, f"{flag} <key> [value|default]")[0]
    s = get(key)
    if len(a.pos) == 1:
        say(flag_value(s["extra"], flag) or "default")
        return
    v = check_model(a.pos[1]) if flag == "model" else check_effort(a.pos[1])
    if not core.DRY:
        core.update(key, extra=with_flag(s["extra"], flag, None if v == "default" else v))
    say(f"{key}: {flag} {v}; applies at its next start (`ccs restart {key}` to apply now)")


def parse_max(v):
    m = re.fullmatch(r"(\d+)([mhd])", v or "7d")
    if not m:
        die("--max like 90m, 12h or 7d")
    return int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]


def cmd_wait(a):
    key = need(a, 1, 'wait <key> --for COND --then "msg" [--tell KEY] [--max 7d]')[0]
    get(key, open_only=True)
    cond, then = a.opt.get("for"), a.opt.get("then")
    if not cond or not then:
        die("--for COND and --then \"what to do next\" are both needed")
    kind, _, arg = cond.partition(":")
    if kind not in ("file", "unit-inactive", "gh-run", "pr-checks", "log", "at") or not arg:
        die("COND: file:PATH | unit-inactive:UNIT | gh-run:ID[@repo] | pr-checks:N[@repo] | log:PATH~REGEX | at:HH:MM")
    if kind == "at":
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", arg)
        if not m:
            die("at:HH:MM")
        t = datetime.now().replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if t <= datetime.now():
            t += timedelta(days=1)
        cond = f"at:{t.timestamp():.0f}"
    if kind == "log" and "~" not in arg:
        die("log:PATH~REGEX")
    w = dict(id=uuid.uuid4().hex[:6], key=key, cond=cond, then=then, tell=a.opt.get("tell"),
             created=time.time(), expires=time.time() + parse_max(a.opt.get("max")))
    keeper.save_wait(w)
    say(f"wait {w['id']}: {key} gets told when {cond} (checked every 3 min)")


def cmd_waits(a):
    ws = keeper.read_waits()
    for w in ws:
        st = "delivered" if w.get("delivered") else "fired" if w.get("fired") else "open"
        say(f"{w['id']}  {w['key']:<10} {st:<9} {w['cond']}  -> {w['then'][:60]}")
    if not ws:
        say("no waits")


def cmd_wait_cancel(a):
    wid = need(a, 1, "wait-cancel <id>")[0]
    for w in keeper.read_waits():
        if w["id"] == wid:
            keeper.drop_wait(w)
            say(f"wait {wid} cancelled")
            return
    die(f"no wait {wid}")


def cmd_resume(a):
    targets = [s for s in core.sessions() if core.checkpoint_state(s) == "paused"] if "all" in a.flags else \
        [get(k, open_only=True) for k in need(a, 1, "resume <key>...|--all")]
    live = core.registry()
    for s in targets:
        ok = core.type_prompt(s, live, keeper.MSG_RESUME, "resume by hand", force_gap=True)
        say(f"{s['key']}: {'told to resume' if ok else 'not typed (see above)'}")


# ---------- setup ----------
def cmd_init(a):
    for d in (config.CCS_HOME, config.TEAMS, config.STATE, config.WAITS, config.LOGDIR):
        os.makedirs(d, exist_ok=True)
    for src, dst in (("ccs.conf", config.CONF_FILE), ("RULES.md", config.RULES)):
        if not os.path.exists(dst):
            shutil.copy(os.path.join(TEMPLATES, src), dst)
            say(f"created {dst}")
        else:
            say(f"kept    {dst}")
    for f in (config.SESSIONS, config.ORDERS):
        if not os.path.exists(f):
            with open(f, "w") as fh:
                fh.write("# key|Name|cwd|session id|terminal|checkpoint|claude args   (# in front = closed)\n"
                         if f == config.SESSIONS else "# id date time by who: order\n")
    if "no-arm" not in a.flags:
        open(config.ARMED, "w").close()
    say(f"ready: {config.CCS_HOME} ({'armed' if os.path.exists(config.ARMED) else 'not armed'})")


def cmd_arm(a, on):
    if on:
        os.makedirs(config.STATE, exist_ok=True)
        open(config.ARMED, "w").close()
    elif os.path.exists(config.ARMED):
        os.unlink(config.ARMED)
    say(f"keeper {'armed' if on else 'disarmed: no pauses, nudges or boot restarts until `ccs arm`'}")


def cmd_verify(a):
    rows, bad = [], 0

    def row(who, what, ok, detail=""):
        nonlocal bad
        bad += 0 if ok else 1
        rows.append((who, what, "PASS" if ok else "FAIL", "" if ok else detail))

    row("keeper", "armed", os.path.exists(config.ARMED), "run `ccs arm`")
    if shutil.which("systemctl"):
        r = subprocess.run(["systemctl", "--user", "is-active", "ccs-usage.timer", "ccs-watchdog.timer"],
                           capture_output=True, text=True)
        row("keeper", "usage + watchdog timers active", r.stdout.split() == ["active", "active"],
            " ".join(r.stdout.split()) or "no systemd user session")
        r = subprocess.run(["systemctl", "--user", "is-enabled", "ccs-boot.service"], capture_output=True, text=True)
        row("keeper", "boot recovery enabled", r.stdout.strip() == "enabled", r.stdout.strip() or "not installed")
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        r = subprocess.run(["loginctl", "show-user", user, "-p", "Linger"], capture_output=True, text=True)
        row("keeper", "linger on (timers run with nobody logged in)", r.stdout.strip() == "Linger=yes",
            "sudo loginctl enable-linger $USER")
    else:
        row("keeper", "systemd (timers, boot recovery)", False,
            "no systemctl: schedule `ccs tick usage|watchdog` and `ccs boot` yourself (docs/troubleshooting.md)")
    live = core.registry()
    for s in ([get(k, open_only=True) for k in a.pos] if a.pos else core.sessions()):
        k = s["key"]
        e = live.get(s["name"])
        if core.checkpoint_state(s) == "done" and not e:
            rows.append((k, "checkpoint says done and it is down", "SKIP", ""))
            continue
        row(k, "process up under its name", e is not None, s["name"])
        row(k, f"inside its {term.mux().name} session", term.mux().up(s["term"]), s["term"])
        if e:
            row(k, "session id matches the sessions file", e.get("sessionId") == s["sid"], f"{e.get('sessionId')} vs {s['sid']}")
            v = term.mux().view(s["term"])
            row(k, "status line readable (bypass permissions)", term.ready(v) or core.is_busy(s, live),
                "the keeper cannot see its prompt")
        t = core.transcript(s)
        row(k, "transcript saved (resumable after a reboot)", os.path.exists(t), "none yet: appears after its first message")
        row(k, "checkpoint with a known state: line", os.path.exists(s["checkpoint"])
            and core.checkpoint_state(s) in config.STATES, s["checkpoint"])
    w0 = max(len(r[0]) for r in rows)
    w1 = max(len(r[1]) for r in rows)
    for who, what, res, detail in rows:
        say(f"{who:<{w0}}  {what:<{w1}}  {res}  {detail}".rstrip())
    say("ALL PASS" if not bad else f"{bad} FAIL")
    sys.exit(1 if bad else 0)


def cmd_lint(a):
    bad = 0
    for s in core.all_entries():
        st = core.checkpoint_state(s) if os.path.exists(s["checkpoint"]) else None
        if st not in config.STATES:
            bad += 1
            say(f"{s['key']}: {'no checkpoint at ' + s['checkpoint'] if st is None else 'unknown state ' + repr(st)}")
    say("lint: all checkpoints ok" if not bad else f"lint: {bad} problem(s)")
    sys.exit(1 if bad else 0)


def cmd_notify(a):
    kind, title = need(a, 2, 'notify question|update|done|urgent "title" ["body"] [--dry]')[:2]
    res = notify.send(kind, title, a.pos[2] if len(a.pos) > 2 else "", dry="dry" in a.flags)
    say(res)
    sys.exit(1 if res.startswith(("refused", "failed", "unknown")) else 0)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--dry-run" in argv:
        argv.remove("--dry-run")
        core.DRY = True
    if not argv or argv[0] in ("-h", "--help", "help"):
        say(__doc__.strip())
        return
    cmd, a = argv[0], Args(argv[1:])
    if cmd not in ("init", "help") and not os.path.isdir(config.CCS_HOME):
        die(f"{config.CCS_HOME} does not exist; run `ccs init` (or set CCS_HOME)")
    table = {
        "ls": cmd_ls, "status": cmd_status, "peek": cmd_peek, "log": cmd_log, "cp": cmd_cp, "asks": cmd_asks,
        "send": cmd_send, "attach": cmd_attach, "order": cmd_order, "new": cmd_new, "start": cmd_start,
        "stop": cmd_stop, "reopen": cmd_reopen, "restart": cmd_restart, "kill": cmd_kill,
        "model": lambda x: cmd_model_effort(x, "model"), "effort": lambda x: cmd_model_effort(x, "effort"),
        "wait": cmd_wait, "waits": cmd_waits, "wait-cancel": cmd_wait_cancel, "resume": cmd_resume,
        "init": cmd_init, "arm": lambda x: cmd_arm(x, True), "disarm": lambda x: cmd_arm(x, False),
        "verify": cmd_verify, "lint": cmd_lint, "notify": cmd_notify,
        "tick": lambda x: {"usage": keeper.cmd_usage, "watchdog": keeper.cmd_watchdog}.get(
            (x.pos or [""])[0], lambda: die("tick usage|watchdog"))(),
        "boot": lambda x: keeper.cmd_boot(),
    }
    if cmd not in table:
        die(f"unknown command {cmd!r}; `ccs help`")
    table[cmd](a)
