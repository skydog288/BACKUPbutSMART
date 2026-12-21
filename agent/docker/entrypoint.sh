#!/bin/sh
# Startet den Agent im Container. Beim allerersten Start meldet er sich mit BBS_SERVER + BBS_TOKEN an.
set -e
# Veraltete GODEBUG-Werte vom Host (z. B. UGOS) würden den Agent sofort beenden.
unset GODEBUG
CFG="${BBS_CONFIG:-/data/agent.json}"
if [ ! -f "$CFG" ]; then
  if [ -z "$BBS_SERVER" ] || [ -z "$BBS_TOKEN" ]; then
    echo "Erster Start: BBS_SERVER und BBS_TOKEN setzen (WebUI → Agents → Agent hinzufügen → Docker)."
    exit 1
  fi
  if [ -n "$BBS_INSECURE" ]; then
    bbs-agent enroll -server "$BBS_SERVER" -token "$BBS_TOKEN" -config "$CFG" -insecure
  else
    bbs-agent enroll -server "$BBS_SERVER" -token "$BBS_TOKEN" -config "$CFG"
  fi
fi
exec bbs-agent run -config "$CFG"
