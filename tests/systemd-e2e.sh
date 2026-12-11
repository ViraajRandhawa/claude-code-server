#!/usr/bin/env bash
# The parts e2e.sh can't cover: the real systemd user units. Run as an ordinary user that has a systemd user session
# (linger on, XDG_RUNTIME_DIR set). It installs for real into this user's home, so use a throwaway user or machine.
#   tests/systemd-e2e.sh
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
export PATH="$HOME/.local/bin:$PATH" CCS_SKIP_CLAUDE_CHECK=1 FAKE_BUSY_S=1
PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); echo "PASS  $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL  $1"; }
check() { local what=$1; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
until_true() { local n=$1; shift; for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }
idle() { ccs ls | grep -qE '^lead +Lead +idle'; }

systemctl --user show-environment >/dev/null || { echo "no systemd user session for $USER"; exit 2; }

"$REPO/install.sh" | tail -3
cat >>"$HOME/agent-teams/ccs.conf" <<EOF
claude=$REPO/tests/fake-claude
start_gap_s=0
start_min_mem_mb=0
start_max_load=1000
quiet_hours=
EOF
check "units: timers active" systemctl --user is-active ccs-usage.timer ccs-watchdog.timer
check "units: boot service enabled" systemctl --user is-enabled ccs-boot.service
check "units: linger on" bash -c "[ \"\$(loginctl show-user $USER -p Linger --value)\" = yes ]"
check "units: watchdog tick runs clean" systemctl --user start ccs-watchdog.service
check "units: usage tick runs clean (no login: logs, doesn't fail)" systemctl --user start ccs-usage.service

mkdir -p "$HOME/project"
ccs new lead "Lead" "$HOME/project" --brief "systemd test" >/dev/null
check "agent: started" until_true 30 idle

# simulate a reboot: the terminal server dies, ccs-boot.service brings the agent back and it outlives the unit
tmux -L ccs kill-server 2>/dev/null || true
sleep 1
check "boot: agent down before" bash -c "! ccs ls | grep -qE '^lead +Lead +(idle|busy)'"
systemctl --user restart ccs-boot.service
check "boot: agent back" until_true 60 idle
until_true 60 bash -c "! systemctl --user is-active ccs-boot.service" || true
check "boot: unit finished" bash -c "! systemctl --user is-active ccs-boot.service"
sleep 2
check "boot: agent outlives the unit" idle
check "verify: all PASS" ccs verify

sed -i 's/^state: .*/state: waiting/' "$HOME/agent-teams/teams/Lead/checkpoints/lead.md"
ccs stop lead >/dev/null || true
"$REPO/install.sh" --uninstall >/dev/null
check "uninstall: units gone" bash -c "! systemctl --user cat ccs-usage.timer"
echo "== systemd: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
