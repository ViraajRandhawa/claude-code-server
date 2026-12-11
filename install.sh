#!/usr/bin/env bash
# Claude Code Server installer. Safe to run again: it only adds what is missing and never overwrites your config.
#
#   ./install.sh                 install for the current user
#   ./install.sh --no-systemd    commands and config only (no timers; run `ccs tick ...` yourself)
#   ./install.sh --no-skill      don't copy the ccs skill into ~/.claude/skills
#   ./install.sh --uninstall     remove the commands, units and skill (keeps $CCS_HOME: your agents' files)
#
# Run it as the unprivileged user the agents will run as, never as root.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BIN=${CCS_BIN_DIR:-$HOME/.local/bin}
UNITS=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
SKILLS=${CCS_CLAUDE_HOME:-$HOME/.claude}/skills
SYSTEMD=1 SKILL=1 UNINSTALL=0

for arg in "$@"; do
    case $arg in
        --no-systemd) SYSTEMD=0 ;;
        --no-skill) SKILL=0 ;;
        --uninstall) UNINSTALL=1 ;;
        -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
user_systemd() { [ "$SYSTEMD" = 1 ] && have systemctl && systemctl --user show-environment >/dev/null 2>&1; }

if [ "$(id -u)" = 0 ] && [ -z "${CCS_ALLOW_ROOT:-}" ]; then
    die "don't run this as root: agents run with permission prompts off, so give them an ordinary user (see docs/security.md)"
fi

if [ "$UNINSTALL" = 1 ]; then
    if user_systemd; then
        systemctl --user disable --now ccs-usage.timer ccs-watchdog.timer ccs-boot.service 2>/dev/null || true
    fi
    for u in ccs-usage.service ccs-usage.timer ccs-watchdog.service ccs-watchdog.timer ccs-boot.service; do
        rm -f "$UNITS/$u"
    done
    user_systemd && systemctl --user daemon-reload || true
    for f in ccs heavy-run heavy-yield; do
        if [ -L "$BIN/$f" ] && [ "$(readlink "$BIN/$f")" = "$REPO/bin/$f" ]; then rm -f "$BIN/$f"; fi
    done
    if [ -L "$SKILLS/ccs" ] && [ "$(readlink "$SKILLS/ccs")" = "$REPO/skill/ccs" ]; then rm -f "$SKILLS/ccs"; fi
    say "removed the commands, units and skill."
    say "kept ${CCS_HOME:-$HOME/agent-teams} (your agents' files). Running agents keep running: stop them first with 'ccs stop <key>' if you want them gone."
    exit 0
fi

# --- requirements
missing=()
have python3 || missing+=(python3)
have curl || missing+=(curl)
have tmux || have screen || missing+=("tmux (or screen)")
if [ ${#missing[@]} -gt 0 ]; then
    die "missing: ${missing[*]}. On Debian/Ubuntu: sudo apt install python3 curl tmux"
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "python 3.9 or newer is needed"
if ! have claude && [ -z "${CCS_SKIP_CLAUDE_CHECK:-}" ]; then
    warn "the claude command is not on PATH yet. Install Claude Code and log in once (run 'claude') before starting agents."
fi

# --- commands
mkdir -p "$BIN"
for f in ccs heavy-run heavy-yield; do
    chmod +x "$REPO/bin/$f" 2>/dev/null || true
    ln -sfn "$REPO/bin/$f" "$BIN/$f"
done
say "commands: $BIN/ccs, heavy-run, heavy-yield"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) warn "$BIN is not on your PATH. Add this line to ~/.profile, then log in again:  export PATH=\"$BIN:\$PATH\"" ;;
esac

# --- home folder (config, rules, sessions list); `ccs init` keeps what exists
"$REPO/bin/ccs" init

# --- skill: teaches every agent the ccs commands
if [ "$SKILL" = 1 ]; then
    mkdir -p "$SKILLS"
    if [ -e "$SKILLS/ccs" ] && [ ! -L "$SKILLS/ccs" ]; then
        warn "$SKILLS/ccs exists and is not ours; left it alone"
    else
        ln -sfn "$REPO/skill/ccs" "$SKILLS/ccs"
        say "skill: $SKILLS/ccs"
    fi
fi

# --- systemd user units: the keeper (usage check every 2 min, watchdog every 3 min, restart after boot)
if [ "$SYSTEMD" = 0 ]; then
    say "systemd: skipped (--no-systemd). Run 'ccs tick usage' every 2 min, 'ccs tick watchdog' every 3 min and 'ccs boot' at boot from your own scheduler."
elif ! user_systemd; then
    warn "no systemd user session here (container, WSL without systemd, or no login session)."
    warn "skipped the timers; see docs/troubleshooting.md, or schedule 'ccs tick usage|watchdog' and 'ccs boot' yourself."
else
    mkdir -p "$UNITS"
    for src in "$REPO"/systemd/*; do
        sed "s|@CCS@|$REPO/bin/ccs|g" "$src" >"$UNITS/$(basename "$src")"
    done
    systemctl --user daemon-reload
    systemctl --user enable --now ccs-usage.timer ccs-watchdog.timer >/dev/null
    systemctl --user enable ccs-boot.service >/dev/null
    say "systemd: ccs-usage.timer, ccs-watchdog.timer on; ccs-boot.service enabled"
    if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != yes ]; then
        if loginctl enable-linger "$USER" 2>/dev/null; then
            say "linger: on (timers and agents keep running after you log out, and start at boot)"
        else
            warn "linger is off: timers stop when you log out and nothing starts at boot. Fix: sudo loginctl enable-linger $USER"
        fi
    fi
fi

say ""
say "Installed. Next:"
say "  ccs verify                                   check the setup"
say "  ccs new lead \"Lead\" ~/project --brief \"...\"  start your first agent"
say "  ccs ls                                       see your agents"
