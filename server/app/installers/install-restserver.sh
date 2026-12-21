#!/usr/bin/env bash
# BACKUPbutSMART – restic REST-Server auf einem Linux-Ziel einrichten (systemd)
# Erzeugt von der BACKUPbutSMART-WebUI. Kann gefahrlos mehrfach ausgeführt werden.
# Aufruf:  curl -fsSL "<server>/install-restserver.sh?token=..." | sudo bash
#          sudo bash install-restserver.sh --uninstall
set -euo pipefail
# Manche NAS-Systeme (z. B. UGOS) setzen GODEBUG systemweit mit Werten, die neuere Go-Versionen
# entfernt haben – Go-Programme brechen dann sofort ab. Für Installer und Dienst daher ausblenden.
unset GODEBUG

RS_PORT='__RS_PORT__'
RS_PATH='__RS_PATH__'
RS_HTLINE='__RS_HTLINE__'
RS_APPEND='__RS_APPEND__'
RS_USER="${RS_HTLINE%%:*}"
BIN=/usr/local/bin/rest-server
UNIT=/etc/systemd/system/restic-rest-server.service

if [ "${1:-}" = "--uninstall" ]; then
  systemctl disable --now restic-rest-server 2>/dev/null || true
  rm -f "$UNIT" "$BIN"; systemctl daemon-reload || true
  echo "REST-Server entfernt. Die Backup-Daten unter $RS_PATH bleiben erhalten."
  exit 0
fi

[ "$(id -u)" -eq 0 ] || { echo "Bitte als root bzw. mit sudo ausführen."; exit 1; }
command -v systemctl >/dev/null || { echo "systemd wird benötigt."; exit 1; }
command -v curl >/dev/null || { echo "curl fehlt."; exit 1; }
case "$RS_HTLINE" in *__RS_*|"") echo "Ungültiger Einrichtungslink – bitte in der WebUI neu erzeugen."; exit 1;; esac

case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64;;
  aarch64|arm64) ARCH=arm64;;
  armv7l|armv7) ARCH=armv7;;
  *) echo "Architektur $(uname -m) wird nicht unterstützt."; exit 1;;
esac

echo "==> Lade aktuellen restic REST-Server ($ARCH)"
V=$(curl -fsSL https://api.github.com/repos/restic/rest-server/releases/latest 2>/dev/null | sed -n -E 's/.*"tag_name": *"v([^"]+)".*/\1/p' | head -n1 || true)
[ -n "$V" ] || V=0.14.0
TMP=$(mktemp -d)
curl -fsSL "https://github.com/restic/rest-server/releases/download/v$V/rest-server_${V}_linux_${ARCH}.tar.gz" -o "$TMP/rs.tgz"
tar xzf "$TMP/rs.tgz" -C "$TMP"
systemctl stop restic-rest-server 2>/dev/null || true
install -m 755 "$(find "$TMP" -type f -name rest-server | head -n1)" "$BIN"
rm -rf "$TMP"
echo "   $($BIN --version 2>/dev/null | head -n1)"

echo "==> Benutzer und Datenverzeichnis"
id restic >/dev/null 2>&1 || useradd --system --home-dir "$RS_PATH" --shell /usr/sbin/nologin restic
mkdir -p "$RS_PATH"
HT="$RS_PATH/.htpasswd"
touch "$HT"
# Eintrag für den Benutzer ersetzen, andere Benutzer bleiben erhalten
grep -v "^${RS_USER}:" "$HT" > "$HT.new" || true
echo "$RS_HTLINE" >> "$HT.new"
mv "$HT.new" "$HT"
chown -R restic:restic "$RS_PATH"
chmod 700 "$RS_PATH"; chmod 600 "$HT"

PROTECT_HOME=yes; case "$RS_PATH" in /home/*|/root/*) PROTECT_HOME=no;; esac
OPTS="--path $RS_PATH --listen :$RS_PORT"
[ "$RS_APPEND" = "1" ] && OPTS="$OPTS --append-only"

echo "==> systemd-Dienst restic-rest-server"
cat > "$UNIT" <<EOF
[Unit]
Description=restic REST-Server (BACKUPbutSMART)
After=network-online.target
Wants=network-online.target

[Service]
User=restic
Group=restic
ExecStart=$BIN $OPTS
UnsetEnvironment=GODEBUG
Restart=always
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=$PROTECT_HOME
PrivateTmp=yes
ReadWritePaths=$RS_PATH

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable restic-rest-server >/dev/null 2>&1
systemctl restart restic-rest-server

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$RS_PORT"/tcp >/dev/null && echo "   Firewall (ufw): Port $RS_PORT freigegeben"
fi

sleep 2
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$RS_PORT/" || true)
if [ "$CODE" = "401" ] || [ "$CODE" = "200" ] || [ "$CODE" = "404" ]; then
  echo "==> Fertig. REST-Server läuft auf Port $RS_PORT, Daten unter $RS_PATH."
  echo "    In der WebUI beim Ziel auf „Testen“ klicken."
  echo "    Hinweis: Gültig ist jetzt nur das Passwort des Ziels, zu dem dieser Link gehört."
  echo "    Ältere Ziele aus früheren Assistent-Läufen bekommen „401 Unauthorized“ – bitte löschen."
else
  echo "!! Dienst antwortet nicht (HTTP $CODE). Log: journalctl -u restic-rest-server -n 50"
  exit 1
fi
