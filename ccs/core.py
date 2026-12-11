"""Sessions, Claude Code's own state files, and typing into a session safely.

The sessions file (CCS_HOME/sessions) has one line per agent:

    key|Display Name|cwd|session id|terminal name|checkpoint path|extra claude args

A line starting with # is a closed agent: kept for `ccs reopen`, ignored by the keeper.
"""
import json
import os
import re
import shlex
import time
from datetime import datetime

from . import config, term

TAG = "[ccs]"
DRY = False
KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
# Markers a Claude Code process puts in its children's environment. A session started from inside another one must
# not inherit them: CLAUDE_CODE_CHILD_SESSION switches transcript saving off, and without a transcript a session
# cannot be resumed after a reboot.
CLAUDE_MARKERS = ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT",
                  "CLAUDE_CODE_BRIDGE_SESSION_ID")


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    if DRY:
        return
    try:
        os.makedirs(config.LOGDIR, exist_ok=True)
        with open(os.path.join(config.LOGDIR, "ccs.log"), "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------- sessions file ----------
def parse(line):
    body = line.strip()
    if body.startswith("# ") or body == "#":
        return None                                     # a comment; a closed agent is "#key|..." with no space
    off = body.startswith("#")
    body = body.lstrip("#").strip()
    parts = [x.strip() for x in body.split("|")]
    if len(parts) < 5 or not KEY_RE.match(parts[0]):
        return None                                     # a comment or a malformed line
    key, name, cwd, sid, scr = parts[:5]
    cp = parts[5] if len(parts) > 5 and parts[5] else os.path.join(config.TEAMS, team_of(name), "checkpoints", f"{key}.md")
    return dict(key=key, name=name, cwd=cwd, sid=sid, term=scr, checkpoint=cp,
                extra=parts[6] if len(parts) > 6 else "", off=off)


def team_of(name):
    return re.sub(r"[^A-Za-z0-9_-]", "", name.split()[0]) if name.split() else "Team"


def read_lines():
    try:
        with open(config.SESSIONS) as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def write_lines(lines):
    if DRY:
        return
    write_atomic(config.SESSIONS, "\n".join(lines).rstrip("\n") + "\n")


def fmt(s):
    line = "|".join([s["key"], s["name"], s["cwd"], s["sid"], s["term"], s["checkpoint"]] + ([s["extra"]] if s["extra"] else []))
    return ("#" if s.get("off") else "") + line


def all_entries():
    return [e for e in (parse(ln) for ln in read_lines()) if e]


def sessions():
    """Open (not closed) agents."""
    return [e for e in all_entries() if not e["off"]]


def find(key):
    for e in all_entries():
        if e["key"] == key:
            return e
    return None


def update(key, **changes):
    """Rewrite key's line with changes (e.g. sid=..., off=True, extra=...)."""
    lines = read_lines()
    for i, ln in enumerate(lines):
        e = parse(ln)
        if e and e["key"] == key:
            e.update(changes)
            lines[i] = fmt(e)
            write_lines(lines)
            return e
    raise KeyError(key)


# ---------- Claude Code's own files ----------
def registry():
    """Live Claude Code processes by display name, from ~/.claude/sessions/<pid>.json."""
    live = {}
    d = os.path.join(config.CLAUDE_HOME, "sessions")
    if not os.path.isdir(d):
        return live
    for f in os.listdir(d):
        if not f.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, f)) as fh:
                e = json.load(fh)
            os.kill(int(e["pid"]), 0)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if e.get("name"):
            live[e["name"]] = e
    return live


def transcript(s):
    return os.path.join(config.CLAUDE_HOME, "projects", re.sub(r"[^A-Za-z0-9-]", "-", s["cwd"]), f"{s['sid']}.jsonl")


def tail_lines(path, nbytes):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - nbytes))
            return f.read().decode(errors="ignore").splitlines()
    except OSError:
        return []


def checkpoint_state(s):
    """working|paused|waiting|done from the checkpoint's `state:` line; a missing file counts as working."""
    try:
        with open(s["checkpoint"]) as f:
            for line in f:
                m = re.match(r"^[\s*_>#-]*state[\s*_]*:[\s*_]*([a-z]+)", line, re.I)
                if m:
                    return m.group(1).lower()
    except OSError:
        pass
    return "working"


def last_error(s):
    """None if the last assistant turn was fine, else (kind, text) of a trailing API error (rate_limit,
    authentication_failed, server or network errors)."""
    for line in reversed(tail_lines(transcript(s), 400_000)):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "assistant":
            if e.get("isApiErrorMessage"):
                c = (e.get("message") or {}).get("content")
                t = c if isinstance(c, str) else " ".join(x.get("text", "") for x in (c or []) if isinstance(x, dict))
                return (e.get("error") or "unknown", t[:120])
            return None
        if e.get("type") == "user" and not e.get("isMeta") and not e.get("toolUseResult"):
            c = (e.get("message") or {}).get("content")
            if isinstance(c, str) and c.startswith(TAG):
                continue                                # our own unanswered nudge: look at what came before
            return None
    return None


def context_tokens(s):
    """(tokens, compacted_at): what the model saw on the last main-thread turn (or a compaction's postTokens, if
    newer), and the epoch of the newest compaction in the transcript tail (None if none)."""
    tokens, have = 0, False
    for line in reversed(tail_lines(transcript(s), 4_000_000)):
        if '"compact_boundary"' not in line and '"usage"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
            ts = e.get("timestamp")
            at = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else None
            if not have:
                tokens = int((e.get("compactMetadata") or {}).get("postTokens") or 0)
            return tokens, at
        if not have and e.get("type") == "assistant" and not e.get("isSidechain") and not e.get("isApiErrorMessage"):
            u = (e.get("message") or {}).get("usage") or {}
            if u:
                tokens = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                have = True
    return tokens, None


def model_used(s):
    m = re.findall(r'"model":"(claude-[^"]+)"', "\n".join(tail_lines(transcript(s), 600_000)))
    return m[-1].replace("claude-", "") if m else "-"


def inbox_path(s):
    return os.path.join(os.path.dirname(os.path.dirname(s["checkpoint"])), "inbox", f"{s['key']}.md")


def inbox_append(s, text, sender):
    if DRY:
        return inbox_path(s)
    path = inbox_path(s)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write(f"# Inbox of {s['name']} ({s['key']}): every message sent to it, newest at the end\n")
        f.write(f"\n## {datetime.now():%Y-%m-%d %H:%M} from {sender}\n{text.strip()}\n")
    return path


# ---------- live state ----------
def is_busy(s, live):
    e = live.get(s["name"])
    return (e is not None and e.get("status") == "busy") or term.busy(term.mux().view(s["term"]))


def running(s, live=None):
    live = registry() if live is None else live
    return s["name"] in live or term.mux().up(s["term"])


def ghost_only(scr):
    """True if the "draft" is only Claude Code's greyed prompt suggestion, not text someone typed. A screen dump can't
    show grey, so probe: type one 'x' (it replaces a suggestion but is appended to real text), read the box, then
    Backspace, which leaves real text as it was. A suggestion reads back as just "x"."""
    m = term.mux()
    m.literal(scr, "x")
    time.sleep(1)
    after = term.draft(m.view(scr))
    m.key(scr, "BSpace")
    time.sleep(0.7)
    return after == "x"


def stamp_path(name):
    os.makedirs(config.RUNTIME, exist_ok=True)
    return os.path.join(config.RUNTIME, name)


def type_into(s, text):
    """Paste text and press Enter, then make sure it left the input box (a long paste can swallow the Enter)."""
    m = term.mux()
    text = re.sub(r"\s*\n\s*", " ", text).strip()      # a newline would send half the message
    m.paste(s["term"], text)
    time.sleep(1.5)
    m.key(s["term"], "Enter")
    for _ in range(5):
        time.sleep(2)
        v = m.view(s["term"])
        if not term.draft(v) or ghost_only(s["term"]):
            return True
        m.key(s["term"], "Enter")
    log(f"{s['key']}: message still in the input box after 5 Enters; look with `ccs peek {s['key']}`")
    return False


def type_prompt(s, live, text, why, force_gap=False, queue=False):
    """Type a prompt into a session. Returns True if typed. Refuses when the session is down, has a dialog open, or
    has text someone typed and not sent. Mid-turn: refused unless queue=True (Claude Code then queues the prompt for
    its next tool round; Esc is never sent, which would interrupt). Unless force_gap, at most one nudge per
    nudge_gap_s per session."""
    m, scr = term.mux(), s["term"]
    if not m.up(scr):
        log(f"{s['key']}: not running; not typed ({why})")
        return False
    busy = is_busy(s, live)
    if busy and not queue:
        log(f"{s['key']}: mid-turn, left alone ({why})")
        return False
    v = m.view(scr)
    if not busy and term.rc_menu(v):
        m.key(scr, "Escape")
        time.sleep(2)
        v = m.view(scr)
    if not term.ready(v):
        log(f"{s['key']}: not at its prompt (dialog or menu open?), not typed ({why})")
        return False
    d = term.draft(v)
    if d and not DRY and not ghost_only(scr):
        log(f"{s['key']}: has unsent text in its input box ({d[:40]!r}), not typed ({why})")
        return False
    stamp = stamp_path(f"nudged-{s['key']}")
    if not force_gap and os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < config.num("nudge_gap_s", 600):
        log(f"{s['key']}: nudged recently, skipped ({why})")
        return False
    if DRY:
        log(f"{s['key']}: [dry-run] would type ({why}): {text[:80]}")
        return True
    type_into(s, text)
    if not force_gap:                                   # only the keeper's own nudges count against the gap
        with open(stamp, "w"):
            pass
    log(f"{s['key']}: typed ({why})")
    return True


# ---------- starting ----------
def launch_command(s, resume):
    """The shell command run inside the session's terminal."""
    claude = config.claude_bin()
    how = f"--resume {shlex.quote(s['sid'])}" if resume else f"--session-id {shlex.quote(s['sid'])}"
    rc = f"--remote-control {shlex.quote(s['name'])}" if config.on("remote_control") else ""
    unset = " ".join(f"-u {v}" for v in CLAUDE_MARKERS)
    env = " ".join(shlex.quote(x) for x in shlex.split(config.get("claude_env")))
    parts = [f"exec env {unset} {env}".rstrip(), shlex.quote(claude), "--dangerously-skip-permissions", how,
             config.get("claude_args"), s["extra"], f"--name {shlex.quote(s['name'])}", rc]
    return f"mkdir -p {shlex.quote(s['cwd'])} && cd {shlex.quote(s['cwd'])} && " + " ".join(p for p in parts if p)


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in CLAUDE_MARKERS}


def meminfo_mb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 1 << 20


def load1():
    try:
        with open("/proc/loadavg") as f:
            return float(f.read().split()[0])
    except OSError:
        return 0.0


def start_gate(label, max_wait=600):
    """Wait (up to max_wait s) for enough memory, a low enough load and start_gap_s since the last start, so a
    small server isn't flooded by several sessions starting at once. Returns (ok, reason)."""
    need, maxl, gap = config.num("start_min_mem_mb", 800), config.max_load(), config.num("start_gap_s", 60)
    stamp = stamp_path("last-start")
    end, said = time.time() + max_wait, ""
    while True:
        why = []
        mb, ld = meminfo_mb(), load1()
        if mb < need:
            why.append(f"memory {mb} MB < {need:.0f}")
        if ld >= maxl:
            why.append(f"load {ld:.1f} >= {maxl:.0f}")
        if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < gap:
            why.append(f"last start {time.time() - os.path.getmtime(stamp):.0f}s ago < {gap:.0f}s")
        if not why:
            if not DRY:
                with open(stamp, "w"):
                    pass
            return True, f"memory {mb} MB, load {ld:.1f}"
        reason = ", ".join(why)
        if DRY or time.time() >= end:
            return False, reason
        if reason.split(" ")[0] != said.split(" ")[0]:
            print(f"{label}: waiting to start: {reason}", flush=True)
            said = reason
        time.sleep(5)


def accept_trust(s):
    """Claude Code asks "Do you trust the files in this folder?" for a new cwd, with the cursor on No. Move it to
    Yes, check it is there, then Enter. Only ever used on a cwd that is configured in the sessions file."""
    m = term.mux()
    for _ in range(3):
        v = m.view(s["term"])
        if not term.trust_prompt(v):
            return False
        yes = next(ln for ln in v if "Yes, I trust this folder" in ln)
        if re.match(r"^\s*[^\s\d.]\S*\s+(\d+\.\s*)?Yes, I trust", yes):
            if DRY:
                return True
            m.key(s["term"], "Enter")
            log(f"{s['key']}: accepted the folder-trust prompt for {s['cwd']}")
            time.sleep(3)
            return True
        m.key(s["term"], "Down")
        time.sleep(1)
    log(f"{s['key']}: folder-trust prompt showing but Yes could not be selected; left for a human")
    return False


def start(s, gate=True, wait_s=180):
    """Start (or resume, when it has a transcript) one session in its terminal and wait for its prompt."""
    if running(s):
        print(f"{s['key']}: already running", flush=True)
        return True
    if gate:
        ok, why = start_gate(s["key"], 0 if os.environ.get("CCS_START_FORCE") else 600)
        if not ok and not DRY:
            print(f"{s['key']}: NOT started: {why}. Retry later or set CCS_START_FORCE=1.", flush=True)
            return False
    resume = os.path.exists(transcript(s))
    cmd = launch_command(s, resume)
    if DRY:
        print(f"{s['key']}: [dry-run] would run in {term.mux().name} session {s['term']}: {cmd}", flush=True)
        return True
    r = term.mux().start(s["term"], cmd, clean_env())
    if r.returncode != 0:
        print(f"{s['key']}: FAILED to create the {term.mux().name} session: {r.stderr.strip()}", flush=True)
        return False
    log(f"{s['key']}: {'resuming' if resume else 'starting new'} {s['name']} in {term.mux().name} session {s['term']}")
    end = time.time() + wait_s
    while time.time() < end:
        time.sleep(2)
        if not term.mux().up(s["term"]):
            print(f"{s['key']}: FAILED: the session ended (claude exited). Run it by hand to see why:\n  {cmd}", flush=True)
            return False
        v = term.mux().view(s["term"])
        if term.trust_prompt(v):
            accept_trust(s)
            continue
        if term.ready(v):
            return True
    print(f"{s['key']}: started but not at its prompt after {wait_s}s; look with `ccs attach {s['key']}`", flush=True)
    return False


def exit_session(s, force=False):
    """Type /exit into an idle session and wait until it is gone. Returns (ok, why)."""
    m = term.mux()
    live = registry()
    if not running(s, live):
        return True, "not running"
    if is_busy(s, live):
        return False, "mid-turn; let it finish first"
    if checkpoint_state(s) == "working" and not force:
        return False, "its checkpoint says working; ask it to save first, or pass --force"
    v = m.view(s["term"])
    if not term.ready(v) or (term.draft(v) and not ghost_only(s["term"])):
        return False, f"not at an empty prompt (dialog or unsent text); look with `ccs attach {s['key']}`"
    if DRY:
        return True, "[dry-run] would type /exit"
    m.literal(s["term"], "/exit")
    time.sleep(1.5)
    m.key(s["term"], "Enter")
    for _ in range(40):
        time.sleep(1)
        if not m.up(s["term"]) and s["name"] not in registry():
            return True, "exited"
    return False, f"/exit typed but it is still running; look with `ccs attach {s['key']}`"
