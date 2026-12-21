# Änderungen

## 1.1.0 – 21.12.2026
- **Assistent „Hetzner Storage Box“** unter Ziele: erzeugt einen eigenen SSH-Schlüssel und das Repository-Passwort, legt das SFTP-Ziel (Port 23) an und hinterlegt den Schlüssel auf Wunsch automatisch über einen Agent (einmalige Anmeldung mit dem Box-Passwort, das nicht gespeichert wird). Alternativ als Befehl zum Kopieren.
- Storage Box als REST- oder S3-Ziel wird abgelehnt bzw. mit klarer Meldung statt `405 Method Not Allowed` beantwortet.

## 1.0.0 – 21.12.2026
Erste öffentliche Version.

**Sichern**
- Zentral verwaltete, deduplizierte Backups für **Linux, Windows und macOS** (macOS 12+, Intel und Apple Silicon) mit WebUI, Zeitplänen, Aufbewahrungsregeln und Wiederherstellung per Klick – auch auf einen anderen Agent.
- Verfahren: **restic** (blockweise dedupliziert, AES-256-verschlüsselt) und **rsync** mit Hardlink-Versionen.
- Ziele: NAS / Ordner (SMB, NFS, lokal), SFTP / SSH, restic REST-Server, S3 / Cloud (Hetzner Object Storage, Backblaze B2, AWS, MinIO), rsync lokal oder über SSH.
- **Docker-Container und Stacks sichern**: Stacks samt Ordnern, Volumes und compose.yaml werden erkannt (auch aus Dockhand). Pro Stack wählbar: laufen lassen, kurz anhalten (garantierter Neustart) oder Datenbank-Dump (PostgreSQL, MariaDB/MySQL). Wiederherstellung inklusive Dump-Import.
- Bandbreitenbegrenzung mit Zeitfenster pro Job.
- restic REST-Server einrichten: Assistent, Installation über Agent, Skript oder Docker.

**Agents**
- Installation mit einem Befehl (Linux: systemd, Windows: Dienst, macOS: launchd) oder als **Container** (`ghcr.io/skydog288/backupbutsmart-agent`) für NAS und Docker-Hosts.
- Agents bauen die Verbindung zum Server auf – kein offener Port auf den Clients. Die Daten gehen direkt vom Agent zum Ziel.
- Veraltete Agents werden in der WebUI markiert.

**Überwachen**
- Dashboard mit Ampel pro Rechner, Speicherverlauf pro Ziel, Dedup-Ersparnis, Erfolgsquote und Laufzeiten.
- Live-Fortschritt (Geschwindigkeit, Restzeit, aktuelle Datei) und Live-Updates per Server-Sent Events.
- **Wiederherstellungstest**: prüft automatisch (monatlich oder wöchentlich), ob sich Daten wirklich zurückholen lassen.
- Warnung bei überfälligen Backups.
- Benachrichtigungen über Webex, ntfy, Gotify und Webhook; Home-Assistant-Anbindung mit API-Token.

**Server**
- **Server-Sicherung**: Datenbank und Schlüssel täglich über einen Agent in ein restic-Ziel, zusätzlich herunterladbar.
- **Notfall-Kit**: druckbare Seite mit allen Zielen, Passwörtern und restic-Befehlen für den Zugriff ohne BACKUPbutSMART.
- Benutzer mit Rollen (Administrator / Wiederherstellen / Nur lesen), auf Rechner einschränkbar.
- Sicherheit: Geheimnisse verschlüsselt in der Datenbank, Login-Sperre pro Adresse und Benutzername, Abmeldung anderer Sitzungen nach Passwortänderung.
- Ruhiges Server-Log (`BBS_ACCESS_LOG=quiet|full|errors`).
- Docker-Image für amd64 und arm64 als `:latest`, `:1.0.0` und `:1.0`.
