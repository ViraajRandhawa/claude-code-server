"""Paths and settings. Everything a user may want to change lives in one key=value file, ccs.conf, in CCS_HOME.

Environment overrides (mainly for tests): CCS_HOME, CCS_CONF, CCS_CLAUDE_HOME, CCS_RUNTIME.
"""
import os
import shutil

HOME = os.path.expanduser("~")
CCS_HOME = os.path.abspath(os.path.expanduser(os.environ.get("CCS_HOME", "~/agent-teams")))
CONF_FILE = os.environ.get("CCS_CONF", os.path.join(CCS_HOME, "ccs.conf"))
CLAUDE_HOME = os.path.expanduser(os.environ.get("CCS_CLAUDE_HOME", "~/.claude"))
RUNTIME = os.environ.get("CCS_RUNTIME") or os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "ccs")
if not os.path.isdir(os.path.dirname(RUNTIME)):
    RUNTIME = os.path.join(CCS_HOME, "state", "run")       # no XDG runtime dir (containers, some SSH logins)

SESSIONS = os.path.join(CCS_HOME, "sessions")
TEAMS = os.path.join(CCS_HOME, "teams")
RULES = os.path.join(CCS_HOME, "RULES.md")
ORDERS = os.path.join(CCS_HOME, "orders.log")
STATE = os.path.join(CCS_HOME, "state")
WAITS = os.path.join(STATE, "waits")
LOGDIR = os.path.join(STATE, "log")
ARMED, PAUSE, RESUME, ALERT = (os.path.join(STATE, n) for n in ("ARMED", "PAUSE", "RESUME", "ALERT"))
STATES = ("working", "paused", "waiting", "done")

# Defaults. Every key can be set in ccs.conf; see templates/ccs.conf and docs/configuration.md.
DEFAULTS = {
    "claude": "claude",                 # the claude binary (name on PATH or absolute path)
    "multiplexer": "",                  # tmux | screen; empty = tmux if installed, else screen
    "remote_control": "1",              # start every session with --remote-control <name> (Claude app access)
    "claude_args": "",                  # extra arguments for every session, e.g. --settings '{...}'
    "claude_env": "",                   # extra environment for every session: KEY=value KEY2=value
    "ready_marker": "bypass permissions",   # text in Claude Code's status line when it waits at the prompt
    "busy_marker": "esc to interrupt",      # text in the status line while a turn runs
    "lead": "lead",                     # key of the lead session (gets stall reports and --tell copies)
    "pause_pct": "90",                  # 5-hour window: PAUSE at this utilization (percent)
    "pause_pct.bg": "85",               # sessions with prio.<key>=bg pause earlier ...
    "pause_pct.critical": "97",         # ... and prio.<key>=critical later
    "weekly_pause_pct": "97",           # weekly window: PAUSE at this utilization
    "usage_check": "oauth",             # oauth = read your plan's usage with the Claude Code login; off = never PAUSE
    "resume_grace_s": "120",            # wait this long after the window resets before waking sessions
    "nudge_gap_s": "600",               # never nudge one session twice within this many seconds
    "stall_min": "45",                  # a "working" session idle this long gets one nudge (0 = off)
    "compact_enabled": "1",             # /compact idle waiting|done sessions above compact_threshold tokens
    "compact_threshold": "150000",
    "start_min_mem_mb": "800",          # a new start waits for this much MemAvailable ...
    "start_max_load": "",               # ... and load1 below this (empty = 2 x CPU count) ...
    "start_gap_s": "60",                # ... and this long since the previous start
    "net_check_url": "https://api.anthropic.com/",
    "ntfy_url": "https://ntfy.sh",      # phone pushes (ccs notify); empty topic = pushes off
    "ntfy_topic": "",
    "ntfy_token": "",
    "quiet_hours": "23-08",             # non-urgent pushes are held until the end of these hours ("" = never)
}

_cache = None


def load(path=None):
    """ccs.conf as a dict over DEFAULTS. Lines are key=value; # starts a comment; unknown keys are kept
    (prio.<key> and pause_pct.<tier> are open-ended)."""
    conf = dict(DEFAULTS)
    try:
        with open(path or CONF_FILE) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if " #" in v:
                    v = v.split(" #", 1)[0].strip()
                conf[k.strip()] = v
    except OSError:
        pass
    return conf


def get(key):
    global _cache
    if _cache is None:
        _cache = load()
    return _cache.get(key, DEFAULTS.get(key, ""))


def num(key, default=0.0):
    try:
        return float(get(key))
    except (TypeError, ValueError):
        return float(default)


def on(key):
    return str(get(key)).strip().lower() not in ("", "0", "no", "off", "false")


def reset():
    """Forget the cached config (tests)."""
    global _cache
    _cache = None


def claude_bin():
    c = get("claude")
    if os.path.isabs(c):
        return c
    return shutil.which(c) or shutil.which(c, path=os.path.join(HOME, ".local", "bin")) or c


def multiplexer():
    m = get("multiplexer").strip().lower()
    if m in ("tmux", "screen"):
        return m
    return "tmux" if shutil.which("tmux") else "screen"


def max_load():
    v = get("start_max_load")
    try:
        return float(v)
    except (TypeError, ValueError):
        return 2.0 * (os.cpu_count() or 1)
