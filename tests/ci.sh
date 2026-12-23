#!/usr/bin/env bash
# Startet einen frischen Server auf Port 8080 und führt eine Testreihe dagegen aus.
# Aufruf (als root, in einer Wegwerf-Umgebung – löscht /tmp/bbsdata, /tmp/src und weitere Testordner):
#   sudo tests/ci.sh <robustheit|docker_backup|rollen_dashboard|verify_selfbackup|e2e>
# Voraussetzung: Python-Pakete aus server/requirements.txt + httpx, Go, restic, rsync; für e2e auch sshd.
set -euo pipefail
suite=${1:?Testreihe fehlt}
cd "$(dirname "$0")/.."
root=$PWD

mkdir -p server/downloads
(cd agent && CGO_ENABLED=0 go build -ldflags "-X main.Version=$(cat ../VERSION)" -o ../server/downloads/bbs-agent-linux-amd64 .)

if [ "$suite" = robustheit ]; then # bringt seinen eigenen Server mit
  exec python tests/robustheit.py
fi

pids=()
cleanup() {
  code=$?
  if [ $code -ne 0 ]; then
    for f in /tmp/bbs-server.log /tmp/agent*.log; do [ -f "$f" ] && { echo "== $f"; tail -n 60 "$f"; }; done
  fi
  [ -z "${test_pid:-}" ] || kill -- "-$test_pid" 2>/dev/null || true # samt Agent, falls der Test abbrach
  [ ${#pids[@]} -eq 0 ] || { kill "${pids[@]}" 2>/dev/null || true; wait "${pids[@]}" 2>/dev/null || true; }
  exit $code
}
trap cleanup EXIT

rm -rf /tmp/bbsdata /tmp/src /tmp/agenttest /tmp/agent17 /tmp/agent*.log
mkdir -p /tmp/bbsdata /tmp/src/docs/sub
echo "Hallo Welt" > /tmp/src/docs/hello.txt
echo "unten" > /tmp/src/docs/sub/a.txt
echo "ausgeschlossen" > /tmp/src/x.tmp
size=20M
[ "$suite" != rollen_dashboard ] || size=450M # Live-Fortschritt braucht ein Backup von einigen Sekunden
head -c $size /dev/urandom > /tmp/src/big.bin

if [ "$suite" = e2e ]; then
  rm -rf /tmp/bbs-sshd /tmp/bbskey /tmp/bbskey.pub
  mkdir -p /tmp/bbs-sshd /run/sshd
  ssh-keygen -q -t ed25519 -N '' -f /tmp/bbskey
  ssh-keygen -q -t ed25519 -N '' -f /tmp/bbs-sshd/host
  cp /tmp/bbskey.pub /tmp/bbs-sshd/authorized_keys
  "$(command -v sshd || echo /usr/sbin/sshd)" -D -e -f /dev/null -p 2222 -h /tmp/bbs-sshd/host \
    -o ListenAddress=127.0.0.1 -o PermitRootLogin=prohibit-password -o StrictModes=no -o PidFile=none \
    -o AuthorizedKeysFile=/tmp/bbs-sshd/authorized_keys -o "Subsystem=sftp internal-sftp" 2> /tmp/bbs-sshd/log &
  pids+=($!)
fi

(cd server && BBS_DATA_DIR=/tmp/bbsdata BBS_DOWNLOADS="$root/server/downloads" BBS_ADMIN_PASSWORD=Test12345678 \
  exec python -m uvicorn app.main:app --port 8080) > /tmp/bbs-server.log 2>&1 &
pids+=($!)
for _ in $(seq 100); do
  curl -fs --noproxy '*' http://127.0.0.1:8080/healthz > /dev/null && break
  sleep 0.2
done
setsid python "tests/$suite.py" &
test_pid=$!
wait "$test_pid"
if grep -q "^Traceback" /tmp/bbs-server.log; then
  echo "Fehler im Server-Log"
  exit 1
fi
