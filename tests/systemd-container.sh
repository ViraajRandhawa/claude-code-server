#!/usr/bin/env bash
# Run tests/systemd-e2e.sh inside a throwaway container that boots systemd, as an unprivileged user with linger on.
#   tests/systemd-container.sh [debian:12|ubuntu:24.04|...]
# Needs docker on a cgroup v2 host. The container gets the host's cgroup tree (needed by systemd) but no --privileged.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
BASE=${1:-debian:12}
TAG=ccs-systemd-test:$(echo "$BASE" | tr ':/' '--')
NAME=ccs-systemd-test-$$

docker build -q -t "$TAG" - >/dev/null <<EOF
FROM $BASE
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -yqq systemd systemd-sysv dbus dbus-user-session python3 curl tmux procps \
    && apt-get clean && useradd -m -s /bin/bash tester
CMD ["/sbin/init"]
EOF

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker run -d --name "$NAME" --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock \
    --cap-add SYS_ADMIN -v "$REPO:/src:ro" "$TAG" >/dev/null

for _ in $(seq 60); do
    state=$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)
    case $state in running|degraded) break ;; esac
    sleep 1
done
echo "container systemd: $state"
docker exec "$NAME" bash -c 'cp -r /src /home/tester/claude-code-server && chown -R tester: /home/tester/claude-code-server \
    && loginctl enable-linger tester && for _ in $(seq 30); do [ -S /run/user/$(id -u tester)/bus ] && break; sleep 1; done'
docker exec -u tester -e XDG_RUNTIME_DIR=/run/user/1000 -e DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
    -e USER=tester -e HOME=/home/tester -w /home/tester/claude-code-server "$NAME" tests/systemd-e2e.sh
