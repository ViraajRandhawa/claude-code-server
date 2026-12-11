#!/usr/bin/env bash
# End-to-end test with the fake claude (tests/fake-claude): no login, no network, no tokens.
# Drives the real ccs commands and keeper ticks through a real tmux or screen.
#   tests/e2e.sh [tmux|screen] [workdir]
# Uses its own CCS_HOME, ~/.claude stand-in and tmux socket, so it never touches real agents.
set -euo pipefail

MUX=${1:-tmux}
REPO=$(cd "$(dirname "$0")/.." && pwd)
WORK=${2:-$(mktemp -d)}
CCS="$REPO/bin/ccs"
export CCS_HOME="$WORK/home" CCS_CLAUDE_HOME="$WORK/claude" CCS_RUNTIME="$WORK/run" CCS_TMUX_SOCKET="ccs-test-$$"
export CCS_NET_UP=1 FAKE_BUSY_S=1
PASS=0
FAIL=0
KEY=lead
CP="$CCS_HOME/teams/Lead/checkpoints/$KEY.md"

ok() { PASS=$((PASS + 1)); echo "PASS  $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL  $1"; }
check() { local what=$1; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
setstate() { sed -i "s/^state: .*/state: $1/" "$CP"; }
until_true() { local n=$1; shift; for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }
transcript_has() { grep -rqF -- "$1" "$CCS_CLAUDE_HOME/projects"; }
idle() { "$CCS" ls | grep -qE "^$KEY +Lead +idle"; }
cleanup() {
    if [ "$MUX" = tmux ]; then tmux -L "$CCS_TMUX_SOCKET" kill-server 2>/dev/null || true
    else screen -ls | grep -o '[0-9]*\.ccs-lead' | xargs -r -I{} screen -S {} -X quit || true; fi
}
trap cleanup EXIT

mkdir -p "$WORK/project"
"$CCS" init >/dev/null
cat >>"$CCS_HOME/ccs.conf" <<EOF
claude=$REPO/tests/fake-claude
multiplexer=$MUX
usage_check=oauth
start_gap_s=0
start_min_mem_mb=0
start_max_load=1000
nudge_gap_s=0
quiet_hours=
EOF
echo "== $MUX, work dir $WORK"

# --- new: register, start, first message
"$CCS" new $KEY "Lead" "$WORK/project" --brief "Test brief: say ok." | tail -1
check "new: sessions line written" grep -q "^$KEY|Lead|$WORK/project|" "$CCS_HOME/sessions"
check "new: checkpoint created" grep -q "^state: working" "$CP"
check "new: brief saved" grep -q "Test brief" "$CCS_HOME/teams/Lead/briefs/$KEY.md"
check "new: first message reached claude" until_true 20 transcript_has "You are Lead (key lead"
check "ls: shows it idle" until_true 20 idle
check "peek: shows the status line" bash -c "'$CCS' peek $KEY | grep -q 'bypass permissions'"

# --- send + log + inbox
"$CCS" send $KEY "hello there" --from tester >/dev/null
check "send: typed and answered" until_true 20 transcript_has "ok: [from tester] hello there"
check "send: kept in the inbox" grep -q "hello there" "$CCS_HOME/teams/Lead/inbox/$KEY.md"
check "log: shows the reply" until_true 10 bash -c "'$CCS' log $KEY -n 1 | grep -q 'hello there'"
long=$(printf 'x%.0s' $(seq 500))
until_true 20 idle || true
"$CCS" send $KEY "$long" >/dev/null
check "send: a long message arrives as an inbox pointer" until_true 20 transcript_has "characters): read the last entry of your inbox"

# --- a draft in the input box is never typed over
until_true 20 idle || true
if [ "$MUX" = tmux ]; then tmux -L "$CCS_TMUX_SOCKET" send-keys -t "=ccs-$KEY:" -l "half typed"
else screen -S "ccs-$KEY" -p 0 -X stuff "half typed"; fi
sleep 1
if "$CCS" send $KEY "should not go" --wait 3 >/dev/null 2>&1; then bad "send: refuses while a human draft is in the box"
else ok "send: refuses while a human draft is in the box"; fi
for _ in $(seq 20); do
    if [ "$MUX" = tmux ]; then tmux -L "$CCS_TMUX_SOCKET" send-keys -t "=ccs-$KEY:" BSpace
    else screen -S "ccs-$KEY" -p 0 -X stuff $'\x7f'; fi
done

check "draft cleared again" until_true 15 bash -c "! '$CCS' peek $KEY | grep -q 'half typ'"

# --- wait: fires and is typed in
"$CCS" wait $KEY --for "file:$WORK/flag" --then "the flag is there" >/dev/null
"$CCS" tick watchdog >/dev/null
check "wait: not fired before the file exists" bash -c "! grep -rqF 'the flag is there' '$CCS_CLAUDE_HOME/projects'"
touch "$WORK/flag"
until_true 20 idle || true
check "wait: fired and typed in" until_true 30 bash -c \
    "'$CCS' tick watchdog >/dev/null; grep -rqF 'the flag is there' '$CCS_CLAUDE_HOME/projects'"

# --- watchdog: an API error gets a nudge
until_true 20 idle || true
"$CCS" send $KEY "FAKE_ERROR please" >/dev/null
until_true 20 idle || true
sleep 1
"$CCS" tick watchdog >/dev/null
check "watchdog: nudges after an API error" until_true 20 transcript_has "ended on a connection or API error"

# --- usage: PAUSE near the limit, wake after the reset
until_true 20 idle || true
CCS_FAKE_UTIL=99 CCS_FAKE_RESET=$(($(date +%s) + 3600)) "$CCS" tick usage >/dev/null
check "usage: PAUSE written at 99%" test -f "$CCS_HOME/state/PAUSE"
check "usage: working agent told to pause" until_true 20 transcript_has "[ccs] PAUSE:"
setstate paused
until_true 20 idle || true
python3 - "$CCS_HOME/state/PAUSE" <<'EOF'
import json, sys, time
p = json.load(open(sys.argv[1])); p["resume_after_epoch"] = time.time() - 1; json.dump(p, open(sys.argv[1], "w"))
EOF
CCS_FAKE_UTIL=5 "$CCS" tick usage >/dev/null
check "usage: PAUSE lifted after the reset" test ! -f "$CCS_HOME/state/PAUSE"
check "usage: paused agent woken" until_true 20 transcript_has "PAUSE is cleared"
setstate working

# --- stop (refused while working), reopen
until_true 20 idle || true
if "$CCS" stop $KEY >/dev/null 2>&1; then bad "stop: refused while the checkpoint says working"
else ok "stop: refused while the checkpoint says working"; fi
setstate waiting
"$CCS" stop $KEY >/dev/null
check "stop: line closed" grep -q "^#$KEY|" "$CCS_HOME/sessions"
check "stop: process gone" until_true 10 bash -c "'$CCS' ls --all | grep -qE '^$KEY .* closed'"
"$CCS" reopen $KEY >/dev/null
check "reopen: running again, resumed" until_true 20 idle
check "reopen: line open" grep -q "^$KEY|" "$CCS_HOME/sessions"

# --- boot: a killed session comes back with the recovery prompt
setstate working
"$CCS" kill $KEY --yes >/dev/null
sleep 1
"$CCS" boot >/dev/null
check "boot: restarted" until_true 20 idle
check "boot: recovery prompt typed" until_true 20 transcript_has "The server restarted"

# --- verify (agent rows; the systemd rows need a real user session) and lint
"$CCS" verify $KEY >"$WORK/verify.txt" 2>&1 || true
check "verify: agent rows pass" bash -c "grep -qE '^$KEY .*PASS' '$WORK/verify.txt' && ! grep -E '^$KEY .*FAIL' '$WORK/verify.txt'"
check "lint: clean" "$CCS" lint

# --- order log
id=$("$CCS" order "test order" --by tester)
check "order: recorded with an id" grep -q "^$id .*test order" "$CCS_HOME/orders.log"

setstate waiting
"$CCS" stop $KEY >/dev/null || true
echo "== $MUX: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
