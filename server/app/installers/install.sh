#!/usr/bin/env bash
# BACKUPbutSMART Agent – Installer für Linux (systemd)
# Aufruf:  curl -fsSL "__SERVER_URL__/install.sh?token=TOKEN" | sudo bash
#          sudo bash install.sh --uninstall
set -euo pipefail
# Manche NAS-Systeme (z. B. UGOS) setzen GODEBUG systemweit mit Werten, die neuere Go-Versionen
# entfernt haben – Go-Programme brechen dann sofort ab. Für Installer und Dienst daher ausblenden.
unset GODEBUG

SERVER_URL="${BBS_SERVER:-__SERVER_URL__}"
TOKEN="${BBS_TOKEN:-__ENROLL_TOKEN__}"
BIN=/usr/local/bin/bbs-agent
CONF=/etc/backupbutsmart/agent.json
UNIT=/etc/systemd/system/backupbutsmart-agent.service
INSECURE=""

# Auf einem Mac den passenden Installer (launchd statt systemd) vom gleichen Server holen.
if [ "$(uname -s)" = Darwin ]; then
  K=""; case " $* " in *" --insecure "*) K=k;; esac
  curl -fsSL$K "$SERVER_URL/install-macos.sh?token=$TOKEN" | BBS_SERVER="$SERVER_URL" BBS_TOKEN="$TOKEN" bash -s -- "$@"
  exit $?
fi

for a in "$@"; do
  case "$a" in
    --uninstall)
      systemctl disable --now backupbutsmart-agent 2>/dev/null || true
      rm -f "$UNIT" "$BIN"; systemctl daemon-reload || true
      echo "Agent entfernt. Konfiguration (/etc/backupbutsmart) und Daten (/var/lib/backupbutsmart) bleiben erhalten."
      exit 0;;
    --insecure) INSECURE="-insecure";;
    --reenroll) rm -f "$CONF";;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }
command -v curl >/dev/null || { echo "curl fehlt."; exit 1; }
CURL="curl -fsSL"; [ -n "$INSECURE" ] && CURL="curl -fsSLk"

case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64;;
  aarch64|arm64) ARCH=arm64;;
  *) echo "Architektur $(uname -m) wird nicht unterstützt."; exit 1;;
esac

echo "==> Lade BACKUPbutSMART Agent ($ARCH) von $SERVER_URL"
$CURL "$SERVER_URL/downloads/bbs-agent-linux-$ARCH" -o "$BIN.new"
chmod 755 "$BIN.new"; mv -f "$BIN.new" "$BIN"

pkg_install() {
  if command -v apt-get >/dev/null; then DEBIAN_FRONTEND=noninteractive apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
  elif command -v dnf >/dev/null; then dnf install -y -q "$@"
  elif command -v zypper >/dev/null; then zypper -q install -y "$@"
  elif command -v apk >/dev/null; then apk add -q "$@"
  elif command -v pacman >/dev/null; then pacman -Sy --noconfirm "$@"
  else return 1; fi
}

echo "==> Prüfe Werkzeuge (restic, rsync, ssh, bzip2)"
command -v rsync >/dev/null || pkg_install rsync || echo "   rsync konnte nicht installiert werden (nur für rsync-Ziele nötig)."
command -v ssh   >/dev/null || pkg_install openssh-client || pkg_install openssh-clients || true
command -v bzip2 >/dev/null || pkg_install bzip2 || true

need_restic=1
if command -v restic >/dev/null; then
  v=$(restic version | awk '{print $2}')
  # mindestens 0.16 benötigt
  if printf '0.16.0\n%s\n' "$v" | sort -V -C; then need_restic=0; fi
fi
if [ $need_restic -eq 1 ]; then
  echo "==> Installiere aktuelles restic von GitHub"
  RV=$(curl -fsSL https://api.github.com/repos/restic/restic/releases/latest 2>/dev/null | sed -n -E 's/.*"tag_name": *"v([^"]+)".*/\1/p' | head -n1 || true)
  [ -n "$RV" ] || RV=0.18.1
  curl -fsSL "https://github.com/restic/restic/releases/download/v$RV/restic_${RV}_linux_${ARCH}.bz2" | bunzip2 > /usr/local/bin/restic
  chmod 755 /usr/local/bin/restic
fi
echo "   restic $(restic version | awk '{print $2}')"

mkdir -p /etc/backupbutsmart /var/lib/backupbutsmart
chmod 700 /etc/backupbutsmart /var/lib/backupbutsmart

if [ ! -f "$CONF" ]; then
  case "$TOKEN" in ""|"__ENROLL""_TOKEN__") echo "Kein Registrierungs-Token – bitte BBS_TOKEN=... setzen."; exit 1;; esac
  echo "==> Registriere Agent am Server"
  "$BIN" enroll -server "$SERVER_URL" -token "$TOKEN" $INSECURE
else
  echo "==> Agent ist bereits registriert ($CONF) – nur Update."
fi

cat > "$UNIT" <<EOF
[Unit]
Description=BACKUPbutSMART Agent
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$BIN run
UnsetEnvironment=GODEBUG
Restart=always
RestartSec=15
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=7

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable backupbutsmart-agent >/dev/null 2>&1
systemctl restart backupbutsmart-agent
echo "==> Fertig. Status: systemctl status backupbutsmart-agent  |  Log: journalctl -u backupbutsmart-agent -f"
