#!/usr/bin/env bash
# Prove a clean install works: fresh Debian and Ubuntu containers, an unprivileged user, install.sh (twice, to check
# it is idempotent), unit tests, the end-to-end test under tmux and screen, then --uninstall.
#   tests/docker-e2e.sh [image...]        default: debian:12 debian:13 ubuntu:22.04 ubuntu:24.04
# Needs docker. The repo is mounted read-only; nothing is written outside the containers.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
IMAGES=("$@")
[ ${#IMAGES[@]} -gt 0 ] || IMAGES=(debian:12 debian:13 ubuntu:22.04 ubuntu:24.04)

# shellcheck disable=SC2016  # expanded inside the container
INNER='
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null && apt-get install -yqq python3 curl tmux screen procps >/dev/null
useradd -m -s /bin/bash tester
cp -r /src /home/tester/claude-code-server && chown -R tester: /home/tester/claude-code-server
su - tester -c "
set -eo pipefail
cd ~/claude-code-server
export CCS_SKIP_CLAUDE_CHECK=1 PATH=\$HOME/.local/bin:\$PATH
./install.sh --no-systemd >/dev/null && ./install.sh --no-systemd | tail -4
test -L ~/.local/bin/ccs && test -f ~/agent-teams/ccs.conf && test -f ~/agent-teams/RULES.md && test -L ~/.claude/skills/ccs
echo custom=1 >>~/agent-teams/ccs.conf && ./install.sh --no-systemd >/dev/null && grep -q custom=1 ~/agent-teams/ccs.conf
echo \"install: idempotent, config kept\"
python3 -m unittest discover -s tests 2>&1 | tail -1
tests/e2e.sh tmux ~/e2e-tmux | grep -E \"^FAIL|passed\"
tests/e2e.sh screen ~/e2e-screen | grep -E \"^FAIL|passed\"
./install.sh --uninstall >/dev/null && ! test -e ~/.local/bin/ccs && test -d ~/agent-teams && echo \"uninstall: ok\"
"
'

fail=0
for img in "${IMAGES[@]}"; do
    echo "=== $img"
    if docker run --rm -v "$REPO:/src:ro" "$img" bash -c "$INNER"; then
        echo "=== $img: OK"
    else
        echo "=== $img: FAILED"
        fail=1
    fi
done
exit $fail
