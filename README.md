<div align="center">

# BACKUP*but*SMART

**Zentral verwaltete, deduplizierte Backups für Linux, Windows und macOS**<br>
mit WebUI, Zeitplänen, Wiederherstellung per Klick, Docker-Sicherung und Benachrichtigungen.

[![Version](https://img.shields.io/badge/Version-1.1.2-ff8a1f)](CHANGELOG.md)
[![Lizenz: MIT](https://img.shields.io/badge/Lizenz-MIT-3b82f6)](LICENSE)
![Agents: Linux, Windows, macOS](https://img.shields.io/badge/Agents-Linux%20%C2%B7%20Windows%20%C2%B7%20macOS-22c55e)
[![Docker-Image](https://img.shields.io/badge/ghcr.io-backupbutsmart-0ea5e9?logo=docker&logoColor=white)](https://github.com/users/skydog288/packages/container/package/backupbutsmart)
![amd64 und arm64](https://img.shields.io/badge/amd64%20%C2%B7%20arm64-64748b)

[Schnellstart](#schnellstart) · [Agents](#agents-installieren) · [Ziele](#ziele-einrichten) · [Docker](#docker-container-sichern) · [Zuverlässigkeit](#zuverlässigkeit) · [Fehlersuche](#fehlersuche)

<img src="docs/screenshots/dashboard.webp" alt="Übersicht mit Ampel pro Rechner, Speicherverlauf und Deduplizierung" width="900">

</div>

---

## Auf einen Blick

| | |
|---|---|
| 🧱 **Dedupliziert & verschlüsselt** | restic zerlegt Dateien in Blöcke und speichert jeden nur einmal – auch über mehrere Rechner hinweg. AES-256; der Speicheranbieter sieht nur verschlüsselte Blöcke. |
| 💻 **Linux, Windows, macOS** | Agent mit einem Befehl installiert (systemd, Windows mit VSS-Schattenkopie, launchd) – oder als Container auf NAS und Docker-Hosts. |
| 🎯 **Viele Ziele** | NAS (SMB/NFS), SFTP/SSH, restic REST-Server, S3 (Hetzner, Backblaze B2, AWS, MinIO) und rsync mit Hardlink-Versionen. |
| 🐳 **Docker-Stacks** | Erkennt Stacks samt Volumes und `compose.yaml`, hält sie kurz an oder erstellt Datenbank-Dumps (PostgreSQL, MariaDB/MySQL) – mit garantiertem Neustart. |
| 🚦 **Dashboard mit Ampel** | Status pro Rechner, Speicherverlauf, Dedup-Ersparnis, Erfolgsquote, Laufzeiten und Live-Fortschritt. |
| ✅ **Wiederherstellungstest** | Prüft regelmäßig automatisch, ob sich Daten wirklich zurückholen lassen. |
| 🔔 **Benachrichtigungen** | Webex, ntfy, Gotify, Home Assistant oder beliebiger Webhook – auch bei überfälligen Backups. |
| 🛟 **Für den Ernstfall** | Server-Sicherung, druckbares Notfall-Kit und Export auf jedes andere Gerät. |
| 👥 **Rollen** | Administrator, Wiederherstellen, Nur lesen – auf einzelne Rechner einschränkbar. |

## So funktioniert es

```mermaid
flowchart LR
    A1["🐧 Linux-Agent"]
    A2["🪟 Windows-Agent"]
    A3["🍎 macOS-Agent"]
    A4["🐳 Agent-Container (NAS)"]
    S["🖥️ BACKUPbutSMART<br/>Server + WebUI (Docker)"]
    Z[("🗄️ Ziele<br/>NAS · SFTP · REST · S3 · rsync")]
    A1 & A2 & A3 & A4 -- "Aufträge holen, Status melden (HTTPS)" --> S
    A1 & A2 & A3 & A4 == "Daten direkt" ==> Z
```

* Die Daten fließen **direkt vom Agent zum Ziel** – der Server plant, überwacht und speichert nur Konfiguration und Statistik.
* Agents bauen die Verbindung zum Server selbst auf – **kein offener Port** auf den gesicherten Rechnern.
* Geheimnisse (Repository-Passwörter, SSH-Schlüssel, Zugangsdaten) liegen **verschlüsselt** in der Server-Datenbank.

## Schnellstart

Der Server läuft als Docker-Container. Das Image `ghcr.io/skydog288/backupbutsmart` ist öffentlich (amd64 und arm64), eine Anmeldung an der Registry ist nicht nötig.

```bash
curl -fsSLO https://raw.githubusercontent.com/skydog288/BACKUPbutSMART/main/docker-compose.yml
```

```bash
docker compose up -d
```

Beim ersten Start erzeugt der Server ein zufälliges Admin-Passwort und schreibt es ins Log:

```bash
docker compose logs backupbutsmart
```

1. WebUI öffnen: `http://<docker-host>:8080` und mit `admin` und dem Passwort aus dem Log anmelden. Wer lieber selbst eines vorgibt, setzt vor dem ersten Start `BBS_ADMIN_PASSWORD`.
2. Passwort unter *Einstellungen* ändern.
3. *Ziele → Ziel hinzufügen*, dann *Agents → Agent hinzufügen*, dann *Backup-Jobs → Job anlegen*.

In Dockhand oder Portainer einfach den Inhalt der [`docker-compose.yml`](docker-compose.yml) als Stack anlegen.

> [!IMPORTANT]
> Das Volume `/data` enthält Datenbank und `secret.key`. Ohne beides sind alle gespeicherten Zugangsdaten verloren – richte die eingebaute [Server-Sicherung](#server-sicherung) ein.

<details>
<summary><b>Hinter einem Reverse Proxy</b> (Nginx Proxy Manager, Traefik, Caddy …)</summary>

* In *Einstellungen → Öffentliche URL* z. B. `https://backup.example.com` eintragen, damit die Installationsbefehle die richtige Adresse enthalten.
* `BBS_COOKIE_SECURE=1` setzen, sobald die WebUI nur noch per HTTPS erreichbar ist.
* Für Live-Updates darf der Proxy `/api/events` nicht puffern (siehe [Live-Updates](#live-updates-und-server-log)).

</details>

<details>
<summary><b>Version festlegen und aktualisieren</b></summary>

Jedes Image gibt es als `:latest`, als feste Version (z. B. `:1.1.2`) und als `:1.1` (bekommt nur Fehlerbehebungen innerhalb von 1.1.x). Empfohlen: in der Compose-Datei eine feste Version eintragen und bewusst aktualisieren – dann weißt du immer, was läuft, und kannst bei Problemen zurück. Was sich geändert hat, steht in [CHANGELOG.md](CHANGELOG.md) und in der WebUI unter *Einstellungen → Version*.

</details>

<details>
<summary><b>Selbst bauen</b></summary>

Repository klonen, in der Compose-Datei `image:` auskommentieren und `build: .` aktivieren. In einem eigenen Fork baut die GitHub-Action das Image automatisch als `ghcr.io/<dein-name>/backupbutsmart`.

</details>

### Einstellungen per Umgebungsvariable

| Variable | Standard | Bedeutung |
|---|---|---|
| `BBS_ADMIN_USER` | `admin` | Benutzername des ersten Administrators (nur beim allerersten Start) |
| `BBS_ADMIN_PASSWORD` | zufällig, steht im Log | Passwort des ersten Administrators (nur beim allerersten Start) |
| `BBS_COOKIE_SECURE` | `0` | `1` = Anmelde-Cookie nur über HTTPS |
| `BBS_ACCESS_LOG` | `quiet` | `quiet`, `full` (alle Anfragen) oder `errors` (nur Fehler) |
| `BBS_SECRET_KEY` | – | Schlüssel für die Geheimnisse aus einer Variable statt aus `/data/secret.key` |
| `TZ` | `Europe/Berlin` | Zeitzone für Zeitpläne und Anzeige |

## Backup-Verfahren

| Zieltyp | Technik | Nur Änderungen | Dedup | Verschlüsselt | Windows | Linux | macOS |
|---|---|:---:|:---:|:---:|:---:|:---:|:---:|
| **NAS / Ordner** (SMB, NFS, lokal) | restic | ✅ | ✅ blockweise | ✅ AES-256 | ✅ | ✅ | ✅ |
| **SFTP / SSH** | restic über SSH | ✅ | ✅ | ✅ | ✅ ¹ | ✅ | ✅ |
| **REST-Server** | restic rest-server | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **S3 / Cloud** | restic über S3 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **rsync** (lokal oder über SSH) | rsync `--link-dest` | ✅ Hardlinks | pro Datei | ❌ | ² | ✅ | ✅ |

¹ mit dem OpenSSH-Client von Windows · ² nur mit cwRsync

**restic** speichert jeden Block nur einmal. Eine 20-GB-Freigabe, in der sich täglich 50 MB ändern, wächst pro Tag nur um etwa 50 MB – egal ob du 7 oder 100 Versionen aufhebst. Sichern mehrere Rechner ins **gleiche Ziel**, werden gleiche Daten (z. B. identische Windows-Dateien) nur einmal gespeichert.

**rsync** legt pro Lauf einen vollständigen Ordner `JJJJ-MM-TT_HHMMSS` an. Unveränderte Dateien sind Hardlinks auf die Vorversion und belegen keinen Platz. Vorteil: Die Dateien sind ohne Werkzeug direkt lesbar.

## Agents installieren

In der WebUI *Agents → Agent hinzufügen* klicken. Es erscheinen fertige Einzeiler mit einem Einmal-Token (24 Stunden gültig).

<div align="center"><img src="docs/screenshots/agent-hinzufuegen.webp" alt="Dialog „Agent hinzufügen“ mit Befehlen für Linux, Windows, macOS und Docker" width="820"></div>

#### 🐧 Linux (als root)
```bash
curl -fsSL "https://backup.example.com/install.sh?token=XXXX" | sudo bash
```
Installiert `/usr/local/bin/bbs-agent`, aktuelles restic, rsync und den systemd-Dienst `backupbutsmart-agent`.

#### 🪟 Windows (PowerShell als Administrator, Server 2016–2025, Windows 10/11)
```powershell
iwr -useb "https://backup.example.com/install.ps1?token=XXXX" | iex
```
Installiert nach `C:\Program Files\BACKUPbutSMART` (Agent und restic) und eine geplante Aufgabe *BACKUPbutSMART Agent*, die als **SYSTEM** ab Systemstart läuft. Geöffnete Dateien werden per **VSS-Schattenkopie** gesichert.

#### 🍎 macOS (Terminal, macOS 12 Monterey oder neuer, Intel und Apple Silicon)
```bash
curl -fsSL "https://backup.example.com/install-macos.sh?token=XXXX" | sudo bash
```
Installiert `/usr/local/bin/bbs-agent`, aktuelles restic und den launchd-Dienst `de.backupbutsmart.agent`, der als root ab Systemstart läuft. Konfiguration in `/usr/local/etc/backupbutsmart`, Daten in `/usr/local/var/backupbutsmart`, Log unter `/Library/Logs/BACKUPbutSMART/agent.log`. Der Linux-Befehl erkennt einen Mac ebenfalls und leitet um.

> [!WARNING]
> **macOS braucht Festplattenvollzugriff.** macOS schützt Benutzerordner (Dokumente, Schreibtisch, Downloads, Mail, Fotos …) auch vor root. Unter *Systemeinstellungen → Datenschutz & Sicherheit → Festplattenvollzugriff* mit „+“ `/usr/local/bin/bbs-agent` und `/usr/local/bin/restic` hinzufügen (im Dateidialog `Cmd+Shift+G` und den Pfad eingeben). Ohne diese Freigabe fehlen die Ordner im Backup. Nach einem Agent-Update kann sie erneut nötig sein; auf verwalteten Macs lässt sie sich per MDM (PPPC-Profil) verteilen.

#### 🐳 Als Container (NAS, Docker-Host)
*Agents → Agent hinzufügen → Docker* zeigt eine fertige Compose-Datei mit Token – als Stack anlegen. Details unter [Agent als Container](#agent-als-container).

#### Aktualisieren und entfernen

| | Aktualisieren | Entfernen |
|---|---|---|
| Linux | Installationsbefehl erneut ausführen | `sudo bash install.sh --uninstall` |
| macOS | Installationsbefehl erneut ausführen | `curl … \| sudo bash -s -- --uninstall` |
| Windows | Installationsbefehl erneut ausführen | vor dem Befehl `$env:BBS_UNINSTALL=1` setzen |
| Container | Image neu ziehen und Stack neu starten | Stack entfernen |

Die Registrierung bleibt beim Aktualisieren erhalten. Die WebUI markiert Agents mit älterer Version als der Server mit „Update verfügbar“; braucht eine Funktion einen neueren Agent, lehnt der Server sie mit einem klaren Hinweis ab.

## Ziele einrichten

<details open>
<summary><b>NAS per SMB oder NFS</b></summary>

* **Windows-Agent:** Typ *NAS / Ordner*, Pfad `\\192.168.1.10\backup\restic`, SMB-Benutzer und Passwort eintragen (der Agent läuft als SYSTEM und braucht eigene Zugangsdaten).
* **Linux-Agent (NFS):** Freigabe auf dem Client mounten (z. B. `/mnt/nas`), Typ *NAS / Ordner*, Pfad `/mnt/nas/restic`.
* **macOS-Agent:** Freigabe dauerhaft einbinden (z. B. per Automount nach `/Volumes/backup`) und den lokalen Pfad eintragen. Die Freigabe muss für root erreichbar sein.

</details>

<details>
<summary><b>Offsite-Server über SFTP/SSH</b> (z. B. über WireGuard)</summary>

Typ *SFTP / SSH*, Host = VPN-IP, Benutzer `backup`, Pfad `/srv/backup/restic`. Schlüssel erzeugen:

```bash
ssh-keygen -t ed25519 -N "" -f bbs_key
```

Inhalt von `bbs_key` in die WebUI, `bbs_key.pub` auf dem Ziel in `~backup/.ssh/authorized_keys`.

</details>

<details>
<summary><b>Hetzner Storage Box</b></summary>

Typ *SFTP / SSH*, Host `uXXXXX.your-storagebox.de`, **Port 23**, Benutzer `uXXXXX`, Pfad z. B. `/home/restic`. Den öffentlichen Schlüssel in der Storage Box unter `.ssh/authorized_keys` hinterlegen und den SSH-Zugang in der Hetzner-Konsole aktivieren.

Die Storage Box spricht nur SFTP und WebDAV – REST- und S3-Ziele auf `*.your-storagebox.de` lehnt BACKUPbutSMART mit einem Hinweis ab. S3 bietet Hetzner mit dem eigenen Dienst *Object Storage* an (siehe unten).

</details>

<details>
<summary><b>S3 / Cloud als Kopie außer Haus (3-2-1-Regel)</b></summary>

Typ *S3 / Cloud*, Anbieter-Vorlage wählen (Hetzner Object Storage Falkenstein/Nürnberg/Helsinki, Backblaze B2, AWS Frankfurt, MinIO) – Endpoint und Region werden eingetragen. Dann Bucket, optional einen Ordner im Bucket, Access Key und Secret Key angeben. Der Bucket wird beim ersten *Testen* angelegt, wenn der Schlüssel das darf, sonst vorher beim Anbieter anlegen. Für MinIO, Garage und eigene S3-Server „Path-Style-Adressierung“ anhaken.

</details>

<details>
<summary><b>restic REST-Server einrichten</b> (empfohlen für Offsite)</summary>

*Ziele → ⚡ REST-Server einrichten*: Name, Host/IP, Port und Datenpfad angeben – BACKUPbutSMART erzeugt Benutzer und Passwörter und legt das Ziel an. Installation wahlweise:

* **A – automatisch** über einen Linux-Agent, der auf dem Zielrechner läuft (ein Klick),
* **B – Einzeiler** zum Kopieren: `curl -fsSL "https://backup.example.com/install-restserver.sh?token=…" | sudo bash` (systemd-Dienst `restic-rest-server`, eigener Benutzer `restic`, Link 7 Tage gültig, erneut ausführen = Update),
* **C – Docker** (z. B. auf der NAS), der fertige Befehl wird angezeigt. Alternativ steht ein REST-Server als Profil in der [`docker-compose.yml`](docker-compose.yml): `docker compose --profile restserver up -d`.

Optional „Nur anhängen“ (append-only) als Schutz gegen Löschen – dann greift die Aufbewahrung nicht.

</details>

> [!CAUTION]
> Das **Repository-Passwort** zusätzlich im Passwortmanager speichern (oder das [Notfall-Kit](#notfall-kit) nutzen). Ohne es lassen sich restic-Backups von niemandem wiederherstellen.

## Bedienung

<div align="center"><img src="docs/screenshots/jobs.webp" alt="Liste der Backup-Jobs mit Status, Zeitplan und Aufbewahrung" width="820"></div>

* **Backup-Jobs:** Agent, Ziel, Pfade, Ausschlüsse, Zeitplan (Cron) und Aufbewahrung. *Jetzt sichern* startet sofort, *Live* zeigt Fortschritt und Log.
* **Aufbewahrung:** z. B. 7 letzte / 14 täglich / 8 wöchentlich / 12 monatlich / 2 jährlich. Alte Versionen werden nach jedem Backup automatisch entfernt (`restic forget --prune` bzw. Ordner löschen).
* **Wiederherstellen:** Job → Version → durch Ordner klicken → Dateien/Ordner anhaken → in einen anderen Ordner oder an den Originalort, auch auf einen **anderen Agent**.
* **Prüfen:** `restic check` auf Knopfdruck.
* **Vorher/Nachher-Befehle:** z. B. ein Datenbank-Dump vor dem Backup.
* **Bandbreite begrenzen:** pro Job in KB/s, optional nur in einem **Zeitfenster** (z. B. 07:00–22:00, auch über Mitternacht wie 22:00–06:00). Maßgeblich ist die Startzeit in der Zeitzone des Servers; das Lauf-Log nennt die Regel, die gegriffen hat. Gilt für restic (Upload) und rsync.
* **Benachrichtigungen:** Webex-Incoming-Webhook, ntfy, Gotify, Home Assistant oder beliebiger JSON-Webhook – bei Fehlern, Warnungen oder jedem Lauf, dazu eine Warnung, wenn ein Agent länger als eine Stunde offline ist.

### Übersicht (Dashboard)

* **Ampel pro Rechner:** 🟢 letzte Sicherung ok · 🟡 Warnung oder letzte erfolgreiche Sicherung zu alt (mehr als 2 × Zeitplan-Abstand + 1 Std.) · 🔴 letzter Lauf fehlgeschlagen oder Agent länger als 1 Std. offline · ⚪ inaktiv oder noch nie gelaufen. Klick auf einen Job öffnet den letzten Lauf.
* **Belegter Speicher pro Ziel** über 90 Tage (restic-Ziele) plus aktuelle Größe, Veränderung und Größe der gesicherten Daten.
* **Deduplizierung:** wie viel in 30 Tagen geprüft wurde und wie wenig davon wirklich neu gespeichert werden musste.
* **Erfolgsquote und Laufzeiten pro Job** über 30 Tage, mit Mini-Diagramm der letzten 20 Läufe.
* **Live-Fortschritt:** Prozent, Daten, Dateien, Geschwindigkeit, Restzeit mit voraussichtlichem Ende und die gerade gesicherte Datei.

### Benutzer & Rollen

Unter *Einstellungen → Benutzer & Rollen*:

| Rolle | Darf |
|---|---|
| **Administrator** | alles |
| **Wiederherstellen** | Übersicht, Jobs und Verlauf ansehen, Versionen durchsuchen, Dateien/Ordner wiederherstellen |
| **Nur lesen** | Übersicht, Jobs und Verlauf ansehen |

Für *Wiederherstellen* und *Nur lesen* lassen sich die **sichtbaren Rechner** einschränken – z. B. sieht ein Familienmitglied nur den eigenen Laptop und kann nur dort Dateien zurückholen. Ziele, Agents, Einstellungen und Passwörter bleiben Administratoren vorbehalten; der letzte Administrator kann weder gelöscht noch herabgestuft werden.

**Anmeldeschutz:** Nach 5 Fehlversuchen von einer Adresse oder 10 Fehlversuchen für einen Benutzernamen ist die Anmeldung 5 Minuten gesperrt. Nach einer Passwortänderung werden alle anderen Sitzungen dieses Benutzers abgemeldet.

### Home Assistant

1. *Einstellungen → Home Assistant & API → Token erzeugen* (wird nur einmal angezeigt).
2. Der Dialog zeigt die fertige YAML für `secrets.yaml` und `configuration.yaml` (REST-Sensor auf `/api/ha/status`, Abfrage jede Minute).
3. Danach gibt es u. a.:
   * `sensor.backupbutsmart_status` – `ok` / `warnung` / `fehler` (Attribut `problems` = Liste der Probleme)
   * `binary_sensor.backupbutsmart_problem` – an, sobald ein Rechner rot ist
   * `sensor.backupbutsmart_letztes_backup` – Zeitpunkt
   * pro Rechner `sensor.backup_<name>` (Ampel) und `sensor.backup_<name>_letzte_sicherung`
4. Die mitgelieferte Beispiel-Automation schickt bei einem Problem eine Benachrichtigung – deinen `notify`-Dienst eintragen (z. B. Telegram oder die Home-Assistant-App).

Von Hand abfragen: `curl -H "Authorization: Bearer bbs_…" https://backup.example.com/api/ha/status`. Tokens lassen sich jederzeit widerrufen.

## Docker-Container sichern

Die Job-Art **„Docker-Container und Stacks“** erkennt alle Stacks und Container, ihre Ordner, Docker-Volumes und die `compose.yaml` samt `.env` (auch bei Stacks, die Dockhand verwaltet). Jeder Stack wird **als eigene Version** gesichert, zusätzlich die Container-Konfiguration (`docker inspect`).

| Sicherung | Was passiert | Gut für |
|---|---|---|
| **Laufen lassen** | Dateien werden im laufenden Betrieb gesichert | Konfiguration, Fotos, Dokumente |
| **Anhalten** | Der Stack wird nur für die Dauer **seiner** Sicherung gestoppt (App vor Datenbank, Start umgekehrt nach `depends_on`) und danach **garantiert** wieder gestartet – auch bei Fehler, Abbruch oder nach Ablauf der Höchstdauer | Dienste mit Dateidatenbanken (SQLite) |
| **Datenbank-Dump** | PostgreSQL und MariaDB/MySQL werden per `pg_dumpall` / `mariadb-dump` im laufenden Betrieb gesichert, die Live-Datenbankdateien ausgelassen. Klappt der Dump nicht, wird der Stack stattdessen kurz angehalten | Paperless, Immich, Vaultwarden & Co. |

Der BACKUPbutSMART-Server und der Agent selbst werden nie angehalten (für den Server gibt es die Server-Sicherung). Schreibgeschützt eingebundene Ordner und Systemdateien wie `/etc/localtime` werden ausgelassen.

**Wiederherstellen am Originalort:** Stack anhalten, Dateien zurückspielen, Datenbank starten, Dump einspielen, alle Container starten – automatisch. „In einen anderen Ordner“ liefert nur die Dateien, Dumps (`*.sql`) und die Container-Konfiguration.

### Agent als Container

*Agents → Agent hinzufügen → Docker* zeigt eine fertige Compose-Datei mit Token. Das Image `ghcr.io/skydog288/backupbutsmart-agent` ist öffentlich (amd64 und arm64). Wichtig:

* `/var/run/docker.sock` einbinden (Container erkennen, anhalten, Dumps),
* die Datenordner unter **gleichem Pfad** einbinden – auf Ugreen/Synology einfach `/volume1:/volume1` (enthält auch die Docker-Volumes); auf anderen Hosts alternativ `/:/host` plus `BBS_HOST_ROOT=/host`,
* `hostname:` setzen – unter diesem Namen erscheint der Agent,
* läuft der Server in einem **macvlan-Netz**, erreicht ihn ein Container im Bridge-Netz auf demselben Host nicht – den Agent dann ebenfalls ins macvlan-Netz hängen oder die öffentliche HTTPS-Adresse verwenden.

## Zuverlässigkeit

### Wiederherstellungstest
Ein Backup ist nur so gut wie die Wiederherstellung. Pro Job (Standard **monatlich**, alternativ wöchentlich oder aus) prüft BACKUPbutSMART direkt nach einem geplanten Backup:

1. `restic check` mit Lesen von 2 % der gespeicherten Daten (findet beschädigte oder fehlende Daten),
2. **10 zufällige Dateien** der neuesten Version werden in einen Testordner auf dem Agent wiederhergestellt, geprüft (`--verify`) und mit der erwarteten Größe verglichen – danach wird der Ordner gelöscht.

Das Ergebnis steht im Dashboard („10 Dateien ok, vor 3 Tagen“). Schlägt der Test fehl, wird die Ampel **rot** und es kommt eine Benachrichtigung. Von Hand: *Backup-Jobs → Wiederherstellung testen*. Nur für restic-Ziele – rsync-Kopien sind ohnehin direkt lesbar.

### Server-Sicherung
*Einstellungen → Server-Sicherung*: Agent und restic-Ziel wählen (am besten außer Haus), Zeitplan (Standard täglich 03:30) und Anzahl der Sicherungen. Der Agent holt eine konsistente Kopie von Datenbank und `secret.key` und speichert sie verschlüsselt im Repository (Host `backupbutsmart-server`, Tag `bbs-server`). Zusätzlich lässt sich die Sicherung jederzeit direkt herunterladen.

<details>
<summary><b>Server wiederherstellen</b> (z. B. nach Ausfall der NAS)</summary>

```bash
restic -r <Repository> restore latest --host backupbutsmart-server --tag bbs-server --target /restore
tar xzf /restore/**/backupbutsmart-server.tar.gz      # enthält WIEDERHERSTELLEN.txt mit allen Schritten
```

Dann `backupbutsmart.db` und `secret.key` in das Volume `/data` des neuen Containers kopieren und starten – Benutzer, Ziele und Jobs sind wieder da, die Agents verbinden sich von selbst.

</details>

### Notfall-Kit
*Einstellungen → Notfall-Kit erstellen* (mit Passwort-Abfrage) öffnet eine druckbare Seite mit allen Zielen, Repository-Passwörtern, Zugangsdaten (SMB, REST, S3, SSH-Schlüssel) und den passenden restic-Befehlen – damit kommst du auch **ganz ohne BACKUPbutSMART** an die Daten. Als PDF im Passwortmanager ablegen oder ausdrucken; nach Passwortänderungen neu erstellen.

### Warnung bei überfälligen Backups
Hat ein geplanter Job länger als 2 × seinen Zeitplan-Abstand + 1 Std. keinen erfolgreichen Lauf (z. B. weil der Laptop nachts aus war), kommt **einmal** eine Benachrichtigung – unabhängig davon, ob der Agent online ist. Ebenso für die Server-Sicherung. Abschaltbar unter *Einstellungen → Benachrichtigungen*.

### Gerät verloren oder defekt – Daten exportieren
Die Backups liegen auf dem Ziel, nicht auf dem Rechner. Jeder andere Agent mit Zugriff auf dasselbe Ziel kann sie lesen:

1. Den verlorenen Agent unter *Agents* **deaktivieren** – nicht entfernen (Entfernen löscht auch seine Jobs).
2. Auf dem Ersatz- oder Exportsystem einen Agent installieren – Linux, Windows oder macOS, egal welches System vorher gesichert wurde.
3. *Wiederherstellen* → Job wählen → bei „Zugriff auf die Backups über Agent“ das neue System wählen (wird vorgeschlagen, wenn der Original-Rechner offline ist).
4. Version wählen, nichts anhaken, „In einen anderen Ordner“, Zielordner z. B. `/export` oder `D:\Export` → die komplette Version wird exportiert.

Bei SMB-Zielen braucht das neue System Zugriff auf die Freigabe; bei SFTP und rsync über SSH wird der hinterlegte Schlüssel automatisch genutzt.

### Live-Updates und Server-Log
Der Server meldet Änderungen über eine dauerhafte Verbindung (Server-Sent Events, `/api/events`), die Seite aktualisiert sich nur bei Bedarf – Fortschritt laufender Backups höchstens alle 5 Sekunden. Links unten zeigt **● Live**, dass das klappt. Steht dort **○ Abfrage**, puffert vermutlich ein Proxy die Verbindung; die Oberfläche fragt dann im Intervall ab. Im Hintergrund-Tab wird gar nicht abgefragt.

Im Server-Log (`docker logs backupbutsmart`) erscheinen standardmäßig nur Fehler (Status ab 400) und Aktionen in der WebUI (Anmelden, Speichern, Starten, Löschen) – Routine-Anfragen der Agents, Healthcheck und reine Lese-Abfragen nicht. Umstellbar mit `BBS_ACCESS_LOG`.

## Fehlersuche

| | Linux | macOS | Windows |
|---|---|---|---|
| Agent-Status | `bbs-agent status` | `sudo /usr/local/bin/bbs-agent status` | `& "C:\Program Files\BACKUPbutSMART\bbs-agent.exe" status` |
| Agent-Log | `journalctl -u backupbutsmart-agent -f` | `tail -f /Library/Logs/BACKUPbutSMART/agent.log` | `C:\ProgramData\BACKUPbutSMART\agent.log` |

* **Server-Log:** `docker logs backupbutsmart`
* **„Repository ist gesperrt“** nach einem Absturz: im fehlgeschlagenen Lauf auf *Repository entsperren* klicken.

<details>
<summary><b>REST-Server meldet <code>401 Unauthorized</code></b></summary>

Benutzer oder Passwort im Ziel passen nicht zur `.htpasswd` auf dem REST-Server.

* Assistent mehrfach ausgeführt? Jeder Lauf erzeugt neue Zugangsdaten und ein neues Ziel – auf dem Server gilt nur das zuletzt installierte. Ältere Ziele löschen bzw. Jobs auf das neueste Ziel umstellen.
* Beim Bearbeiten des Ziels ein falsches Passwort eingefügt? REST-Passwort im Ziel neu eintragen (Autofill ist in diesen Feldern abgeschaltet).
* Docker Compose / Dockhand / Portainer: Im bcrypt-Hash muss jedes `$` als `$$` stehen, sonst macht Compose daraus Variablen. Am besten das fertige Compose-Snippet aus dem Assistenten nehmen.
* Prüfen ohne Agent: `curl -u backup:PASSWORT http://HOST:8000/config` → `404` = Anmeldung ok (Repository fehlt nur), `401` = Zugangsdaten falsch.
* Inhalt prüfen: `cat /srv/restic/.htpasswd` (Docker: `docker exec restic-rest-server cat /data/.htpasswd`) – die Zeile muss mit `backup:$2b$` beginnen.

</details>

<details>
<summary><b>REST-Server meldet <code>403 Forbidden</code> oder <code>405</code></b></summary>

* **403:** Läuft der REST-Server mit `--private-repos`, muss die URL auf `/<benutzer>/` enden, z. B. `http://host:8000/backup/`.
* **405 bei einer Hetzner Storage Box:** Die Storage Box ist kein REST- oder S3-Server – als Typ *SFTP / SSH* mit Port 23 einrichten.

</details>

## Projektaufbau

```
agent/            Go-Agent für Linux, Windows und macOS
server/app/       FastAPI-Server, SQLite, Zeitplaner, WebUI (static/) und Installer
tests/            Funktionstests, z. B. `sudo tests/ci.sh robustheit` (laufen auch vor jedem Image-Build)
website/          Projektseite
docs/screenshots/ Bilder für diese README (mit Beispieldaten)
Dockerfile        baut alle Agents und den Server in ein Image
Dockerfile.agent  Agent-Image für NAS und Docker-Hosts
```

Fehler gefunden oder eine Idee? Gern als [Issue](https://github.com/skydog288/BACKUPbutSMART/issues) melden.

---

<div align="center">

MIT-Lizenz · © 2026 ITbutSMART · Die Screenshots zeigen Beispieldaten.

</div>
