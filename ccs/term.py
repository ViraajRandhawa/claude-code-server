"""Terminal multiplexer backends. Each session runs in its own detached tmux or screen session, named after it, so it
survives SSH disconnects and so ccs can read its screen and type into it.

tmux uses its own server socket (tmux -L ccs), so your personal tmux sessions are never touched.
"""
import os
import re
import subprocess
import tempfile

from . import config

TMUX_SOCKET = os.environ.get("CCS_TMUX_SOCKET", "ccs")
KEYS = {"Enter": ("Enter", "\r"), "Escape": ("Escape", "\033"), "Down": ("Down", "\033[B"), "BSpace": ("BSpace", "\x7f")}


def _run(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


class Tmux:
    name = "tmux"

    def _t(self, *args):
        return ["tmux", "-L", TMUX_SOCKET, *args]

    def up(self, s):
        return _run(self._t("has-session", "-t", f"={s}")).returncode == 0

    def start(self, s, cmd, env):
        # -x/-y: a detached session has no client to size it; give Claude Code room to draw its prompt.
        return _run(self._t("new-session", "-d", "-s", s, "-x", "200", "-y", "50", "bash", "-c", cmd), env=env)

    def view(self, s):
        r = _run(self._t("capture-pane", "-p", "-t", f"={s}:"))
        return [ln for ln in r.stdout.splitlines() if ln.strip()]

    def paste(self, s, text):
        subprocess.run(self._t("load-buffer", "-b", "ccs", "-"), input=text, text=True, capture_output=True)
        _run(self._t("paste-buffer", "-d", "-b", "ccs", "-t", f"={s}:"))

    def literal(self, s, text):
        _run(self._t("send-keys", "-t", f"={s}:", "-l", text))

    def key(self, s, k):
        _run(self._t("send-keys", "-t", f"={s}:", KEYS[k][0]))

    def kill(self, s):
        _run(self._t("kill-session", "-t", f"={s}"))

    def attach_cmd(self, s):
        return self._t("attach-session", "-t", f"={s}")

    def detach_hint(self):
        return "Ctrl-b d"


class Screen:
    name = "screen"

    def up(self, s):
        r = _run(["screen", "-ls"])
        return re.search(rf"\s\d+\.{re.escape(s)}\s", r.stdout) is not None

    def start(self, s, cmd, env):
        return _run(["screen", "-dmS", s, "bash", "-c", cmd], env=env)

    def view(self, s):
        os.makedirs(config.RUNTIME, exist_ok=True)
        fd, path = tempfile.mkstemp(dir=config.RUNTIME, suffix=".hc")
        os.close(fd)
        try:
            _run(["screen", "-S", s, "-p", "0", "-X", "hardcopy", path])
            with open(path, "rb") as f:
                txt = f.read().replace(b"\0", b"").decode(errors="ignore")
        finally:
            os.unlink(path)
        return [ln for ln in txt.splitlines() if ln.strip()]

    def paste(self, s, text):
        # screen's paste buffer: no ~500-character limit like `stuff`
        os.makedirs(config.RUNTIME, exist_ok=True)
        fd, path = tempfile.mkstemp(dir=config.RUNTIME, suffix=".msg")
        with os.fdopen(fd, "w") as f:
            f.write(text)
        try:
            _run(["screen", "-S", s, "-p", "0", "-X", "readbuf", path])
            _run(["screen", "-S", s, "-p", "0", "-X", "paste", "."])
        finally:
            os.unlink(path)

    def literal(self, s, text):
        _run(["screen", "-S", s, "-p", "0", "-X", "stuff", text])

    def key(self, s, k):
        _run(["screen", "-S", s, "-p", "0", "-X", "stuff", KEYS[k][1]])

    def kill(self, s):
        _run(["screen", "-S", s, "-X", "quit"])

    def attach_cmd(self, s):
        return ["screen", "-r", s]

    def detach_hint(self):
        return "Ctrl-a d"


_mux = None


def mux():
    global _mux
    if _mux is None:
        _mux = Tmux() if config.multiplexer() == "tmux" else Screen()
    return _mux


# ---------- reading Claude Code's screen ----------
RULE_ONLY = re.compile(r"^[\s─-╿▀-▟\x00-\x1f\xa0]*$")
PROMPT_MARK = re.compile(r"^\s*(?:[│|]\s*)?(?:❯|>|o(?=[\s\xa0]|$))[\s\xa0]?")
PLACEHOLDERS = re.compile(r'Try ".*"|Press up to edit queued messages|.*for shortcuts')


def status_index(v):
    """Index of Claude Code's status line (the one carrying ready_marker) among the last 3 lines, or None."""
    marker = config.get("ready_marker")
    for i in range(len(v) - 1, max(len(v) - 4, -1), -1):
        if marker in v[i]:
            return i
    return None


def ready(v):
    return status_index(v) is not None


def busy(v):
    marker = config.get("busy_marker")
    return any(marker in ln for ln in v[-3:])


def draft(v):
    """Text typed into the input box but not sent yet. The prompt line is the first line above the status line that
    is not a horizontal rule (tmux shows the rules, screen's hardcopy drops them)."""
    i = status_index(v)
    if i is None:
        return ""
    for j in range(i - 1, max(i - 4, -1), -1):
        line = v[j]
        if RULE_ONLY.match(line):
            continue
        if not PROMPT_MARK.match(line):
            return ""                                   # not an input line: nothing typed
        t = PROMPT_MARK.sub("", line, count=1)
        t = re.sub(r"[│]\s*$", "", t)
        t = re.sub(r"[^\x20-\x7e]", "", t).strip()
        return "" if PLACEHOLDERS.fullmatch(t) else t
    return ""


def trust_prompt(v):
    return any("Yes, I trust this folder" in ln for ln in v)


def rc_menu(v):
    return any("Disconnect this session" in ln for ln in v[-8:])
