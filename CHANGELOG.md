# Änderungen

## 1.1.2 – 23.12.2026
- **Kein bekanntes Standardpasswort mehr:** Die Beispiel-`docker-compose.yml` enthält kein Admin-Passwort mehr, der Server erzeugt beim ersten Start ein zufälliges (steht im Log). Verwendet ein Benutzer noch eines der alten Beispiel-Passwörter, warnt der Server bei jedem Start im Log.
- rsync-Backups mit dem mitgelieferten rsync von macOS (openrsync) brachen sofort mit „unrecognized option“ ab.
- Wiederherstellen aus rsync-Versionen legt die Dateien auch mit openrsync am richtigen Ort ab.
- rsync-Ziele: Versionen lassen sich auch durchsuchen, wenn das Ziel auf macOS oder auf einem NAS mit BusyBox liegt (bisher blieb die Ansicht leer).
- Images werden erst veröffentlicht, wenn die Funktionstests bestanden sind.

## 1.1.1 – 23.12.2026
Fehlerbehebungen für Server und Agent – bitte beides aktualisieren.

**Zuverlässigkeit**
- Wurde ein Agent während eines Backups neu gestartet (z. B. durch ein Update), blieb der Lauf für immer auf „Läuft“ und der Job startete nicht mehr. Solche Läufe werden jetzt als fehlgeschlagen beendet.
- Angehaltene Docker-Container starten auch dann wieder, wenn der Agent während der Sicherung beendet wird oder der Rechner neu startet.
- Laufende Backups überstehen einen längeren Ausfall des Servers oder Ruhezustand des Rechners; das Ergebnis wird nachgemeldet.
- Nach dem Umbenennen eines Agents (oder eines rsync-Jobs) bleiben die bisherigen Versionen sichtbar und unterliegen weiter der Aufbewahrung.
- „Befehl nachher“ läuft auch nach einem Abbruch, Fehler darin stehen im Log.
- Der letzte erfolgreiche Lauf bleibt im Verlauf, auch wenn er älter als die eingestellte Aufbewahrung ist.

**Wiederherstellen**
- Dateien mit Sonderzeichen wie `[ ]` im Namen wurden beim gezielten Wiederherstellen stillschweigend ausgelassen und ließen den Wiederherstellungstest fälschlich fehlschlagen.
- Bricht das Einlesen einer Version ab, wird keine unvollständige Dateiliste mehr angezeigt.

**Sicherheit**
- Benutzer mit eingeschränkten Rechnern konnten über die API Versionen anderer Rechner im selben Repository öffnen und über eingeschleuste restic-Optionen Befehle auf dem Agent ausführen (Rolle „Wiederherstellen“).
- „Befehl vorher/nachher“ sehen nur noch Administratoren.

**Sonstiges**
- Die Docker-Auswahl funktioniert auch, während ein Backup läuft.
- `bbs-agent status` nimmt keine wartenden Aufträge mehr weg.
- Ungültige Werte bei Verlauf und Abfrageintervall werden abgelehnt.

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
