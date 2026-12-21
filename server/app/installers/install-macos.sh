#!/bin/bash
# BACKUPbutSMART Agent – Installer für macOS (launchd, macOS 12 Monterey oder neuer, Intel und Apple Silicon)
# Aufruf:  curl -fsSL "__SERVER_URL__/install-macos.sh?token=TOKEN" | sudo bash
#          curl -fsSL "__SERVER_URL__/install-macos.sh" | sudo bash -s -- --uninstall
# Hinweis: macOS liefert bash 3.2 aus – das Skript verzichtet daher auf neuere Bash-Funktionen.
set -euo pipefail
unset GODEBUG

SERVER_URL="${BBS_SERVER:-__SERVER_URL__}"
TOKEN="${BBS_TOKEN:-__ENROLL_TOKEN__}"
BIN_DIR=/usr/local/bin
BIN=$BIN_DIR/bbs-agent
RESTIC=$BIN_DIR/restic
CONF_DIR=/usr/local/etc/backupbutsmart
CONF=$CONF_DIR/agent.json
DATA_DIR=/usr/local/var/backupbutsmart
LOG_DIR=/Library/Logs/BACKUPbutSMART
LABEL=de.backupbutsmart.agent
PLIST=/Library/LaunchDaemons/$LABEL.plist
INSECURE=""

stop_agent() {
  launchctl bootout "system/$LABEL" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
}

for a in "$@"; do
  case "$a" in
    --uninstall)
      [ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo ausführen."; exit 1; }
      stop_agent
      rm -f "$PLIST" "$BIN"
      echo "Agent entfernt. Konfiguration ($CONF_DIR), Daten ($DATA_DIR) und restic ($RESTIC) bleiben erhalten."
      exit 0;;
    --insecure) INSECURE="-insecure";;
    --reenroll) rm -f "$CONF";;
  esac
done

[ "$(uname -s)" = Darwin ] || { echo "Dieses Skript ist für macOS. Für Linux: install.sh"; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo ausführen."; exit 1; }
CURL="curl -fsSL"; [ -n "$INSECURE" ] && CURL="curl -fsSLk"

case "$(uname -m)" in
  x86_64) ARCH=amd64;;
  arm64)  ARCH=arm64;;
  *) echo "Architektur $(uname -m) wird nicht unterstützt."; exit 1;;
esac

mkdir -p "$BIN_DIR" "$CONF_DIR" "$DATA_DIR" "$LOG_DIR"
chmod 700 "$CONF_DIR" "$DATA_DIR"

echo "==> Stoppe laufenden Agent (falls vorhanden)"
stop_agent

echo "==> Lade BACKUPbutSMART Agent (macOS $ARCH) von $SERVER_URL"
$CURL "$SERVER_URL/downloads/bbs-agent-darwin-$ARCH" -o "$BIN.new"
chmod 755 "$BIN.new"
xattr -c "$BIN.new" 2>/dev/null || true
# Apple Silicon startet nur signierte Programme – ad-hoc-Signatur reicht.
codesign --force --sign - "$BIN.new" >/dev/null 2>&1 || true
mv -f "$BIN.new" "$BIN"

# Version als Zahl (0.18.1 -> 18001), da macOS kein "sort -V" kennt
vnum() { echo "$1" | awk -F. '{printf "%d", $1*1000000 + $2*1000 + $3}'; }

need_restic=1
if [ -x "$RESTIC" ]; then
  v=$("$RESTIC" version 2>/dev/null | awk '{print $2}' || true)
  if [ -n "$v" ] && [ "$(vnum "$v")" -ge "$(vnum 0.16.0)" ]; then need_restic=0; fi
fi
if [ $need_restic -eq 1 ]; then
  echo "==> Installiere aktuelles restic von GitHub"
  RV=$(curl -fsSL https://api.github.com/repos/restic/restic/releases/latest 2>/dev/null | sed -n -E 's/.*"tag_name": *"v([^"]+)".*/\1/p' | head -n1 || true)
  [ -n "$RV" ] || RV=0.18.1
  curl -fsSL "https://github.com/restic/restic/releases/download/v$RV/restic_${RV}_darwin_${ARCH}.bz2" | bunzip2 > "$RESTIC.new"
  chmod 755 "$RESTIC.new"
  xattr -c "$RESTIC.new" 2>/dev/null || true
  codesign --force --sign - "$RESTIC.new" >/dev/null 2>&1 || true
  mv -f "$RESTIC.new" "$RESTIC"
fi
echo "   restic $("$RESTIC" version | awk '{print $2}')"
command -v rsync >/dev/null || echo "   Hinweis: rsync fehlt (nur für rsync-Ziele nötig)."

if [ ! -f "$CONF" ]; then
  case "$TOKEN" in ""|"__ENROLL""_TOKEN__") echo "Kein Registrierungs-Token – bitte BBS_TOKEN=... setzen."; exit 1;; esac
  echo "==> Registriere Agent am Server"
  "$BIN" enroll -server "$SERVER_URL" -token "$TOKEN" $INSECURE
else
  echo "==> Agent ist bereits registriert ($CONF) – nur Update."
fi

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$BIN</string><string>run</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>10</integer>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>$LOG_DIR/agent.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/agent.log</string>
</dict>
</plist>
EOF
chown root:wheel "$PLIST"; chmod 644 "$PLIST"
launchctl bootstrap system "$PLIST" 2>/dev/null || launchctl load -w "$PLIST"
launchctl enable "system/$LABEL" 2>/dev/null || true
launchctl kickstart -k "system/$LABEL" 2>/dev/null || true

echo "==> Fertig. Status: sudo launchctl print system/$LABEL  |  Log: tail -f $LOG_DIR/agent.log"
echo
echo "WICHTIG: macOS schützt Benutzerordner (Dokumente, Schreibtisch, Mail, Fotos …)."
echo "Unter Systemeinstellungen → Datenschutz & Sicherheit → Festplattenvollzugriff mit „+“"
echo "  $BIN  und  $RESTIC  hinzufügen (im Dateidialog Cmd+Shift+G, Pfad eingeben)."
echo "Nach einem Agent-Update kann das erneut nötig sein. Ohne diese Freigabe fehlen Dateien im Backup."
