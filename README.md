# BACKUPbutSMART

Zentral verwaltete, **deduplizierte** Backups für **Linux, Windows und macOS** – mit WebUI, Zeitplänen, Versionierung, Wiederherstellung per Klick und Benachrichtigung (Webex, ntfy, Gotify, Webhook).

```
┌──────────────────────┐   Aufträge (HTTPS-Polling)   ┌───────────────────────┐
│  BACKUPbutSMART      │ ◄─────────────────────────── │  Agent (Lin/Win/Mac)  │
│  Server + WebUI      │ ───────────────────────────► │  restic · rsync · ssh │
│  (Docker)            │   Status, Logs, Statistik    └──────────┬────────────┘
└──────────────────────┘                                         │ Daten gehen direkt
                                                                 ▼ vom Agent zum Ziel
                         NAS (SMB/NFS) · SFTP/SSH (SCP) · restic REST-Server · rsync-Ziel
```

* Die Daten fließen **direkt vom Agent zum Ziel** – der Server verwaltet nur.
* Agents bauen die Verbindung zum Server auf (kein offener Port auf den Clients nötig).
* Geheimnisse (Repository-Passwörter, SSH-Schlüssel) liegen verschlüsselt in der Server-DB.

## Backup-Verfahren

| Zieltyp | Technik | Nur Änderungen | Dedup | Verschlüsselt | Windows | Linux | macOS |
|---|---|---|---|---|---|---|---|
| **NAS / Ordner** (SMB, NFS, lokal) | restic | ✅ | ✅ blockweise, auch über Rechner hinweg | ✅ AES-256 | ✅ | ✅ | ✅ |
| **SFTP / SSH** (SCP-Weg) | restic über ssh | ✅ | ✅ | ✅ | ✅ (OpenSSH-Client) | ✅ | ✅ |
| **REST-Server** | restic rest-server | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **S3 / Cloud** (Hetzner Object Storage, Backblaze B2, AWS, MinIO) | restic über S3 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **rsync** (lokal oder über SSH) | rsync `--link-dest` | ✅ (Hardlinks) | Datei-Ebene | ❌ | nur mit cwRsync | ✅ | ✅ |

**restic** zerlegt Dateien in Blöcke und speichert jeden Block nur einmal. Eine 20-GB-Freigabe, in der sich täglich 50 MB ändern, wächst also pro Tag nur um ca. 50 MB – auch wenn man 100 Versionen aufhebt. Sichern mehrere Rechner ins **gleiche Ziel**, werden gleiche Daten (z. B. identische Windows-Dateien) nur einmal gespeichert.

**rsync** legt pro Lauf einen vollständigen Ordner `JJJJ-MM-TT_HHMMSS` an. Unveränderte Dateien sind Hardlinks auf die Vorversion → belegen keinen Platz. Vorteil: Die Dateien sind ohne Werkzeug direkt lesbar.

## Installation Server (Docker / Dockhand)

1. [`docker-compose.yml`](docker-compose.yml) herunterladen. Das fertige Image `ghcr.io/skydog288/backupbutsmart` ist öffentlich (amd64 und arm64) – keine Anmeldung an der Registry nötig.
2. In `docker-compose.yml` `BBS_ADMIN_PASSWORD` setzen.
3. In Dockhand als Stack anlegen (oder `docker compose up -d`).
4. WebUI öffnen: `http://<docker-host>:8080`, mit `admin` anmelden, Passwort unter *Einstellungen* ändern.

Selbst bauen: Repository klonen, in der Compose-Datei `image:` auskommentieren und `build: .` aktivieren. Mit einem eigenen Fork baut die GitHub-Action das Image automatisch als `ghcr.io/<dein-name>/backupbutsmart`.

**Hinter einem Reverse Proxy** (z. B. Nginx Proxy Manager, Traefik, Node64): in *Einstellungen → Öffentliche URL* z. B. `https://backup.example.com` eintragen, damit die Installationsbefehle die richtige Adresse enthalten. Dann `BBS_COOKIE_SECURE=1` setzen.

**Wichtig:** Das Volume `/data` (Datenbank + `secret.key`) muss gesichert sein – am einfachsten mit der eingebauten **Server-Sicherung** (siehe unten).

**Version festlegen:** Jedes Image gibt es als `:latest`, als feste Version (z. B. `:1.0.0`) und als `:1.0` (bekommt nur Fehlerbehebungen). Empfohlen: in der Compose-Datei eine feste Version eintragen und bewusst aktualisieren – dann weißt du immer, was läuft, und kannst bei Problemen auf die vorherige Version zurück. Was sich geändert hat, steht in [CHANGELOG.md](CHANGELOG.md) und in der WebUI unter *Einstellungen → Version*.

## Agent installieren

In der WebUI *Agents → Agent hinzufügen* klicken. Es erscheinen fertige Einzeiler (mit Einmal-Token, 24 h gültig):

**Linux** (als root):
```bash
curl -fsSL "http://server:8080/install.sh?token=XXXX" | sudo bash
```
Installiert `/usr/local/bin/bbs-agent`, aktuelles restic, rsync und einen systemd-Dienst `backupbutsmart-agent`.

**Windows** (PowerShell als Administrator, Server 2016–2025, Win 10/11):
```powershell
iwr -useb "http://server:8080/install.ps1?token=XXXX" | iex
```
Installiert nach `C:\Program Files\BACKUPbutSMART` (Agent + restic) und eine geplante Aufgabe *BACKUPbutSMART Agent*, die als **SYSTEM** ab Systemstart läuft. Geöffnete Dateien werden per **VSS-Schattenkopie** gesichert.

**macOS** (Terminal, macOS 12 Monterey oder neuer, Intel und Apple Silicon):
```bash
curl -fsSL "http://server:8080/install-macos.sh?token=XXXX" | sudo bash
```
Installiert `/usr/local/bin/bbs-agent`, aktuelles restic (`/usr/local/bin/restic`) und einen launchd-Dienst `de.backupbutsmart.agent`, der als root ab Systemstart läuft. Konfiguration in `/usr/local/etc/backupbutsmart`, Daten in `/usr/local/var/backupbutsmart`, Log unter `/Library/Logs/BACKUPbutSMART/agent.log`. Der Linux-Befehl (`install.sh`) erkennt einen Mac ebenfalls und leitet auf den macOS-Installer um.

**Wichtig unter macOS – Festplattenvollzugriff:** macOS schützt Benutzerordner (Dokumente, Schreibtisch, Downloads, Mail, Fotos …) auch vor root. Unter *Systemeinstellungen → Datenschutz & Sicherheit → Festplattenvollzugriff* mit „+“ `/usr/local/bin/bbs-agent` und `/usr/local/bin/restic` hinzufügen (im Dateidialog `Cmd+Shift+G` und den Pfad eingeben). Ohne diese Freigabe fehlen diese Ordner im Backup. Nach einem Agent-Update kann die Freigabe erneut nötig sein. Für verwaltete Macs lässt sie sich per MDM (PPPC-Profil) verteilen.

Update: gleichen Befehl erneut ausführen (Registrierung bleibt erhalten). Deinstallation: Linux `sudo bash install.sh --uninstall`, macOS `… | sudo bash -s -- --uninstall`, Windows `$env:BBS_UNINSTALL=1` vor dem Befehl setzen.

## Ziele einrichten – Beispiele

**NAS per SMB (Windows-Agent):** Typ *NAS / Ordner*, Pfad `\\192.168.1.10\backup\restic`, SMB-Benutzer + Passwort eintragen (der Agent läuft als SYSTEM und braucht eigene Zugangsdaten).

**NAS per SMB (macOS-Agent):** Freigabe dauerhaft einbinden (z. B. per Automount nach `/Volumes/backup` bzw. eigenem Mountpunkt) und als Typ *NAS / Ordner* den lokalen Pfad eintragen. Der Agent läuft als root – die Freigabe muss für root erreichbar sein.

**NAS per NFS (Linux-Agent):** Freigabe auf dem Client mounten (z. B. `/mnt/nas`), Typ *NAS / Ordner*, Pfad `/mnt/nas/restic`.

**Offsite-Server über VPN (z. B. WireGuard):** Typ *SFTP / SSH*, Host = VPN-IP, Benutzer `backup`, Pfad `/srv/backup/restic`. Schlüssel erzeugen mit `ssh-keygen -t ed25519 -N "" -f bbs_key`, Inhalt von `bbs_key` in die WebUI, `bbs_key.pub` beim Ziel in `~backup/.ssh/authorized_keys`.

**Hetzner Storage Box:** Typ *SFTP / SSH*, Host `uXXXXX.your-storagebox.de`, **Port 23**, Benutzer `uXXXXX`, Pfad z. B. `/home/restic`. Den öffentlichen Schlüssel in der Storage Box unter `.ssh/authorized_keys` hinterlegen (SSH-Zugang in der Hetzner-Konsole aktivieren).

**S3 / Cloud als dritte Kopie (3-2-1-Regel):** Typ *S3 / Cloud*, Anbieter-Vorlage wählen (Hetzner Object Storage Falkenstein/Nürnberg/Helsinki, Backblaze B2, AWS Frankfurt, MinIO) – Endpoint und Region werden eingetragen. Dann Bucket, optional einen Ordner im Bucket, Access Key und Secret Key angeben. Der Bucket wird beim ersten *Testen* angelegt, wenn der Schlüssel das darf, sonst vorher beim Anbieter anlegen. Für MinIO, Garage und eigene S3-Server „Path-Style-Adressierung“ anhaken. Der Anbieter sieht nur verschlüsselte Blöcke.

**restic REST-Server einrichten (empfohlen für Offsite):** *Ziele → ⚡ REST-Server einrichten*. Name, Host/IP, Port und Datenpfad angeben – BACKUPbutSMART erzeugt Benutzer, Passwörter und legt das Ziel an. Installation dann wahlweise:
* **A – automatisch** über einen Linux-Agent, der auf dem Zielrechner läuft (ein Klick),
* **B – Einzeiler** zum Kopieren: `curl -fsSL "http://server:8080/install-restserver.sh?token=…" | sudo bash` (systemd-Dienst `restic-rest-server`, eigener Benutzer `restic`, Link 7 Tage gültig, erneut ausführen = Update),
* **C – Docker** (z. B. auf der NAS), fertiger `docker run`-Befehl wird angezeigt.

Optional „Nur anhängen“ (append-only) als Schutz gegen Löschen – dann greift die Aufbewahrung nicht.

> ⚠️ Das **Repository-Passwort** zusätzlich in Bitwarden speichern. Ohne es sind restic-Backups nicht wiederherstellbar – auch nicht für uns.

## Bedienung

* **Backup-Jobs:** Agent + Ziel + Pfade + Ausschlüsse + Zeitplan (Cron) + Aufbewahrung. *Jetzt sichern* startet sofort, *Live* zeigt Fortschritt und Log.
* **Aufbewahrung:** z. B. 7 letzte / 14 täglich / 8 wöchentlich / 12 monatlich / 2 jährlich. Alte Versionen werden nach jedem Backup automatisch entfernt (`restic forget --prune` bzw. Ordner löschen).
* **Wiederherstellen:** Job → Version → durch Ordner klicken → Dateien/Ordner anhaken → in anderen Ordner oder an den Originalort, auch auf einen **anderen Agent**.
* **Prüfen:** `restic check` auf Knopfdruck (Integrität des Repositorys).
* **Vorher/Nachher-Befehle:** z. B. Datenbank-Dump vor dem Backup.
* **Bandbreite begrenzen:** pro Job in KB/s, optional nur in einem **Zeitfenster** (z. B. 07:00–22:00, auch über Mitternacht wie 22:00–06:00). Außerhalb des Fensters läuft das Backup mit voller Geschwindigkeit. Maßgeblich ist die Startzeit des Backups in der Zeitzone des Servers; im Log des Laufs steht, welche Regel gegriffen hat. Gilt für restic-Ziele (Upload) und rsync.
* **Benachrichtigungen:** Webex-Incoming-Webhook, ntfy, Gotify, Home Assistant oder beliebiger JSON-Webhook – bei Fehlern, Warnungen oder jedem Lauf, plus Warnung wenn ein Agent > 1 Std. offline ist.

## Übersicht (Dashboard)

* **Ampel pro Rechner:** 🟢 letzte Sicherung ok · 🟡 Warnung oder letzte erfolgreiche Sicherung zu alt (mehr als 2 × Zeitplan-Abstand + 1 Std.) · 🔴 letzter Lauf fehlgeschlagen oder Agent > 1 Std. offline · ⚪ inaktiv / noch nie gelaufen. Klick auf einen Job öffnet den letzten Lauf.
* **Belegter Speicher pro Ziel** über 90 Tage (Diagramm mit Tooltip) plus Tabelle mit aktueller Größe, Veränderung und Größe der gesicherten Daten.
* **Deduplizierung:** wie viel in 30 Tagen geprüft wurde und wie wenig davon wirklich neu gespeichert werden musste.
* **Erfolgsquote und Laufzeiten pro Job:** Quote der letzten 30 Tage, Ø / letzte / längste Dauer und ein Mini-Diagramm der letzten 20 Läufe.
* **Live-Fortschritt** beim laufenden Backup: Prozent, Daten, Dateien, aktuelle und durchschnittliche Geschwindigkeit, Restzeit mit voraussichtlichem Ende und die gerade gesicherte Datei.

> Der Speicherverlauf gilt für restic-Ziele (NAS, SFTP, REST, S3).

## Benutzer & Rollen

Nach einer Passwortänderung werden alle anderen Sitzungen dieses Benutzers abgemeldet. Nach 5 Fehlversuchen von einer Adresse bzw. 10 Fehlversuchen für einen Benutzernamen ist die Anmeldung 5 Minuten gesperrt.

Unter *Einstellungen → Benutzer & Rollen*:

| Rolle | Darf |
|---|---|
| **Administrator** | alles |
| **Wiederherstellen** | Übersicht, Jobs und Verlauf ansehen, Versionen durchsuchen, Dateien/Ordner wiederherstellen |
| **Nur lesen** | Übersicht, Jobs und Verlauf ansehen |

Für *Wiederherstellen* und *Nur lesen* lassen sich die **sichtbaren Rechner** einschränken – z. B. sieht ein Familienmitglied nur den eigenen Laptop und kann nur dort Dateien zurückholen. Ziele, Agents, Einstellungen und Passwörter bleiben Administratoren vorbehalten. Der letzte Administrator kann weder gelöscht noch herabgestuft werden.

## Home Assistant (und Benachrichtigung z. B. per Telegram)

1. *Einstellungen → Home Assistant & API → Token erzeugen* (wird nur einmal angezeigt – in Bitwarden ablegen).
2. Der Dialog zeigt die fertige YAML für `secrets.yaml` und `configuration.yaml` (REST-Sensor auf `/api/ha/status`, Abfrage jede Minute).
3. Danach gibt es in Home Assistant u. a.:
   * `sensor.backupbutsmart_status` – `ok` / `warnung` / `fehler` (Attribut `problems` = Liste der Probleme)
   * `binary_sensor.backupbutsmart_problem` – an, sobald ein Rechner rot ist
   * `sensor.backupbutsmart_letztes_backup` – Zeitpunkt
   * pro Rechner `sensor.backup_<name>` (Ampel) und `sensor.backup_<name>_letzte_sicherung`
4. Die mitgelieferte Beispiel-Automation schickt bei einem Problem eine Benachrichtigung – deinen `notify`-Dienst eintragen (z. B. Telegram oder die Home-Assistant-App).

Abfrage von Hand: `curl -H "Authorization: Bearer bbs_…" https://backup.example.com/api/ha/status`. Tokens lassen sich jederzeit widerrufen.

## Docker-Container sichern

Für Docker-Hosts wie die NAS gibt es die Job-Art **„Docker-Container und Stacks“**. Der Agent erkennt alle Stacks und Container, ihre Ordner, Docker-Volumes und die `compose.yaml` samt `.env` (auch bei Stacks, die Dockhand verwaltet) und sichert **jeden Stack als eigene Version**, zusätzlich die Container-Konfiguration (`docker inspect`).

Pro Stack wählbar:

| Sicherung | Was passiert | Gut für |
|---|---|---|
| **Laufen lassen** | Dateien werden im laufenden Betrieb gesichert | Konfiguration, Fotos, Dokumente (Heimdall, Immich-Bibliothek) |
| **Anhalten** | Stack wird nur für die Dauer **seiner** Sicherung gestoppt (App vor Datenbank, Start umgekehrt nach `depends_on`) und danach **garantiert** wieder gestartet – auch bei Fehler, Abbruch oder nach Ablauf der Höchstdauer | Dienste mit eigenen Dateidatenbanken (SQLite), MeshCentral |
| **Datenbank-Dump** | PostgreSQL und MariaDB/MySQL werden per `pg_dumpall` / `mariadb-dump` im laufenden Betrieb sauber gesichert – kein Ausfall. Die Live-Datenbankdateien werden dann ausgelassen. Klappt der Dump nicht (z. B. Passwort fehlt), wird der Stack stattdessen kurz angehalten | Paperless, Immich-DB, Bitwarden, Mail-Archiver |

Der BACKUPbutSMART-Server und der Agent selbst werden nie angehalten (für den Server gibt es die Server-Sicherung). Schreibgeschützt eingebundene Ordner (z. B. ein Filmarchiv) und Systemdateien wie `/etc/localtime` werden ausgelassen.

**Wiederherstellen am Originalort:** Der Stack wird angehalten, die Dateien werden zurückgespielt, die Datenbank gestartet, ihr Dump eingespielt und danach starten alle Container wieder. „In einen anderen Ordner“ liefert nur die Dateien, Dumps (`*.sql`) und die Container-Konfiguration.

### Agent als Container (NAS)
*Agents → Agent hinzufügen → Docker* zeigt eine fertige Compose-Datei mit Token – in Dockhand als Stack anlegen. Wichtig:
* `/var/run/docker.sock` einbinden (Container erkennen, anhalten, Dumps),
* die Datenordner unter **gleichem Pfad** einbinden – auf Ugreen/Synology einfach `/volume1:/volume1` (enthält auch die Docker-Volumes unter `/volume1/@docker/volumes`); auf anderen Hosts alternativ `/:/host` plus `BBS_HOST_ROOT=/host`,
* `hostname:` setzen – unter diesem Namen erscheint der Agent,
* läuft der BACKUPbutSMART-Server in einem **macvlan-Netz**, kann ein Container im normalen Bridge-Netz ihn auf demselben Host nicht erreichen – den Agent dann ebenfalls ins macvlan-Netz hängen (oder die öffentliche HTTPS-Adresse verwenden).

Das Image `ghcr.io/skydog288/backupbutsmart-agent` ist ebenfalls öffentlich (amd64 und arm64).

## Zuverlässigkeit

### Wiederherstellungstest
Ein Backup ist nur so gut wie die Wiederherstellung. Pro Job (Standard: **monatlich**, alternativ wöchentlich oder aus) prüft BACKUPbutSMART direkt nach einem geplanten Backup automatisch:
1. `restic check` mit Lesen von 2 % der gespeicherten Daten (findet beschädigte oder fehlende Daten auf dem Ziel),
2. **10 zufällige Dateien** der neuesten Version werden in einen Testordner auf dem Agent wiederhergestellt, von restic geprüft (`--verify`) und mit der erwarteten Größe verglichen – danach wird der Ordner gelöscht.

Das Ergebnis steht im Dashboard („Wiederherstellungstest: 10 Dateien ok, vor 3 Tagen“). Schlägt der Test fehl, wird die Ampel des Rechners **rot** und es kommt eine Benachrichtigung. Von Hand: *Backup-Jobs → Wiederherstellung testen*. Nur für restic-Ziele; rsync-Kopien sind ohnehin direkt lesbar.

### Server-Sicherung
*Einstellungen → Server-Sicherung*: Agent und restic-Ziel wählen (am besten außer Haus: Offsite-Server oder S3), Zeitplan (Standard täglich 03:30) und Anzahl der aufzubewahrenden Sicherungen. Der Agent holt sich eine konsistente Kopie von Datenbank und `secret.key` vom Server und speichert sie verschlüsselt im Repository (Host `backupbutsmart-server`, Tag `bbs-server`). Zusätzlich lässt sich die Sicherung jederzeit direkt herunterladen.

**Wiederherstellen** (z. B. nach Ausfall der NAS):
```bash
restic -r <Repository> restore latest --host backupbutsmart-server --tag bbs-server --target /restore
tar xzf /restore/**/backupbutsmart-server.tar.gz      # enthält WIEDERHERSTELLEN.txt mit allen Schritten
```
Dann `backupbutsmart.db` und `secret.key` in das Volume `/data` des neuen Containers kopieren und starten – Benutzer, Ziele und Jobs sind wieder da, die Agents verbinden sich von selbst.

### Notfall-Kit
*Einstellungen → Notfall-Kit erstellen* (Passwort-Abfrage) öffnet eine druckbare Seite mit allen Zielen, Repository-Passwörtern, Zugangsdaten (SMB, REST, S3, SSH-Schlüssel) und den passenden restic-Befehlen – damit kommst du auch **ganz ohne BACKUPbutSMART** an die Daten. Als PDF speichern und in Bitwarden ablegen oder ausdrucken. Nach Passwortänderungen neu erstellen.

### Warnung bei überfälligen Backups
Hat ein geplanter Job länger als 2 × seinen Zeitplan-Abstand + 1 Std. keinen erfolgreichen Lauf (z. B. weil der Laptop nachts aus war), kommt **einmal** eine Benachrichtigung – unabhängig davon, ob der Agent online ist. Ebenso für die Server-Sicherung. Abschaltbar unter *Einstellungen → Benachrichtigungen*.

### Agent-Versionen
Die WebUI markiert Agents mit älterer Version als der Server („Update verfügbar“), das Dashboard zeigt einen Hinweis. Update: Installationsbefehl auf dem Rechner erneut ausführen. Braucht eine Funktion einen neueren Agent, lehnt der Server sie bei alten Agents mit einem klaren Hinweis ab.

## Gerät verloren oder defekt – Daten exportieren

Die Backups liegen auf dem Ziel, nicht auf dem Rechner. Jeder andere Agent mit Zugriff auf dasselbe Ziel kann sie lesen:

1. Den verlorenen Agent unter *Agents* **deaktivieren** – nicht entfernen (Entfernen löscht auch seine Jobs).
2. Auf dem Ersatz- oder Exportsystem einen Agent installieren (Linux oder Windows, egal welches System vorher gesichert wurde).
3. *Wiederherstellen* → Job wählen → bei „Zugriff auf die Backups über Agent“ das neue System wählen (wird automatisch vorgeschlagen, wenn der Original-Rechner offline ist).
4. Version wählen, nichts anhaken, „In einen anderen Ordner“, Zielordner z. B. `/export` oder `D:\Export` → komplette Version wird exportiert.

Bei SMB-Zielen braucht das neue System Zugriff auf die Freigabe, bei SFTP/rsync über SSH wird der hinterlegte Schlüssel automatisch genutzt.

## Live-Updates und Server-Log

Die WebUI lädt nicht mehr alle paar Sekunden alles neu: Der Server meldet Änderungen über eine dauerhafte Verbindung (Server-Sent Events, `/api/events`), und die Seite aktualisiert sich nur dann – Fortschritt laufender Backups höchstens alle 5 Sekunden. Links unten zeigt **● Live**, dass das klappt. Steht dort **○ Abfrage**, puffert vermutlich ein Proxy die Verbindung; die Oberfläche fragt dann wie früher im Intervall ab. Ist der Browser-Tab im Hintergrund, wird gar nicht abgefragt.

Im Server-Log (`docker logs backupbutsmart`) erscheinen die Routine-Anfragen der Agents, Fortschrittsmeldungen, der Healthcheck und reine Lese-Abfragen der WebUI nicht mehr – Fehler (Status ab 400) und Aktionen in der WebUI (Anmelden, Speichern, Starten, Löschen) weiterhin. Umstellbar mit `BBS_ACCESS_LOG`: `quiet` (Standard), `full` (alles wie früher) oder `errors` (nur Fehler).

## Fehlersuche

* Agent prüfen: `bbs-agent status` (Linux), `sudo /usr/local/bin/bbs-agent status` (macOS) bzw. `& "C:\Program Files\BACKUPbutSMART\bbs-agent.exe" status`
* Logs: `journalctl -u backupbutsmart-agent -f`, macOS `tail -f /Library/Logs/BACKUPbutSMART/agent.log` bzw. `C:\ProgramData\BACKUPbutSMART\agent.log`
* „Repository ist gesperrt“ nach Absturz: im fehlgeschlagenen Lauf auf *Repository entsperren* klicken.
* Server-Log: `docker logs backupbutsmart`
* **REST-Server meldet `401 Unauthorized`:** Benutzer/Passwort im Ziel passen nicht zur `.htpasswd` auf dem REST-Server.
  * Assistent mehrfach ausgeführt? Jeder Lauf erzeugt neue Zugangsdaten und ein neues Ziel – auf dem Server gilt nur das zuletzt installierte. Ältere Ziele löschen bzw. Jobs auf das neueste Ziel umstellen.
  * Beim Bearbeiten des Ziels hat der Browser/Passwortmanager ein falsches Passwort eingefüllt? REST-Passwort im Ziel neu eintragen (in diesen Feldern ist Autofill abgeschaltet).
  * Docker Compose / Dockhand / Portainer: Im bcrypt-Hash muss jedes `$` als `$$` stehen, sonst macht Compose daraus Variablen. Am besten das fertige Compose-Snippet aus dem Assistenten nehmen.
  * Prüfen ohne Agent: `curl -u backup:PASSWORT http://HOST:8000/config` → `404` = Login ok (Repo fehlt nur), `401` = Zugangsdaten falsch.
  * Inhalt prüfen: `cat /srv/restic/.htpasswd` (Docker: `docker exec restic-rest-server cat /data/.htpasswd`) – die Zeile muss mit `backup:$2b$` beginnen.
* **REST-Server meldet `403 Forbidden`:** Läuft er mit `--private-repos`, muss die URL auf `/<benutzer>/` enden, z. B. `http://host:8000/backup/`.

## Projektaufbau

```
agent/        Go-Agent (eine Datei pro OS, keine Abhängigkeiten)
server/app/   FastAPI-Server, SQLite, Zeitplaner, WebUI (static/), Installer
Dockerfile    baut Agents + Server in einem Image
```

Lizenz: MIT · © ITbutSMART
