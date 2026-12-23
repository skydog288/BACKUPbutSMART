"""Selbstsicherung des Servers (Datenbank + Schlüssel) und Notfall-Kit."""
import html
import io
import json
import os
import sqlite3
import tarfile
import tempfile
import time

from . import db, security

RESTORE_TXT = """BACKUPbutSMART – Server-Sicherung wiederherstellen
====================================================

Inhalt:
  backupbutsmart.db   Datenbank (Agents, Ziele, Jobs, Verlauf, Benutzer)
  secret.key          Schlüssel, mit dem die Passwörter in der Datenbank verschlüsselt sind

So geht's (neuer oder leerer Server):
  1. Container anlegen wie gewohnt (docker-compose.yml), aber noch NICHT starten
     – oder stoppen: docker stop backupbutsmart
  2. Beide Dateien in das Volume /data kopieren. Der Name des Volumes hängt vom Stack-Namen ab
     (meist <stack>_bbs-data) – nachsehen mit: docker volume ls
       docker run --rm -v <NAME-DES-VOLUMES>:/data -v "$PWD":/in alpine \\
         sh -c "cp /in/backupbutsmart.db /in/secret.key /data/ && chown 1000:1000 /data/* && rm -f /data/*-wal /data/*-shm"
  3. Container starten: docker start backupbutsmart
  4. Anmelden mit den bisherigen Benutzern. Agents verbinden sich von selbst wieder.

Ist BBS_SECRET_KEY in der docker-compose.yml gesetzt, diese Variable entfernen –
die Datei secret.key enthält bereits den passenden Schlüssel.
"""


def build_archive(version: str) -> bytes:
    """tar.gz mit konsistenter Kopie der Datenbank, dem Schlüssel und einer Anleitung."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "backupbutsmart.db")
        dst = sqlite3.connect(copy)
        with db._lock:
            db.conn().backup(dst)  # Online-Backup: konsistent auch während Schreibzugriffen
        dst.close()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            tar.add(copy, arcname="backupbutsmart.db")
            for name, data in (("secret.key", security.master_key() + b"\n"),
                               ("WIEDERHERSTELLEN.txt", RESTORE_TXT.encode()),
                               ("VERSION", f"{version}\n{time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mtime = int(time.time())
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()


def _cfg(t):
    c = json.loads(t["config"] or "{}")
    for k in ("repo_password", "ssh_key", "smb_password", "rest_password", "s3_secret_key"):
        if c.get(k):
            c[k] = security.decrypt(c[k])
    return c


def _repo(t, c):
    tp = t["type"]
    if tp == "local":
        return c.get("path", "")
    if tp == "sftp":
        p = c.get("path", "")
        return f"sftp:{c.get('user', '')}@{c.get('host', '')}:{p if p.startswith('/') else '/' + p}"
    if tp == "rest":
        return "rest:" + c.get("url", "")
    if tp == "s3":
        ep = c.get("s3_endpoint", "")
        ep = ep if "://" in ep else "https://" + ep
        pfx = (c.get("s3_prefix") or "").strip("/")
        return f"s3:{ep.rstrip('/')}/{c.get('s3_bucket', '')}" + (f"/{pfx}" if pfx else "")
    return ""


def emergency_kit(server_url: str, version: str, user: str) -> str:
    """Druckbare HTML-Seite mit allem, was man braucht, um ohne BACKUPbutSMART an die Daten zu kommen."""
    e = html.escape
    sb = db.get_setting("selfbackup", {}) or {}
    rows = []
    for t in db.q("SELECT * FROM targets ORDER BY name"):
        c = _cfg(t)
        repo = _repo(t, c)
        jobs = db.q("SELECT j.name, a.name agent FROM jobs j LEFT JOIN agents a ON a.id=j.agent_id WHERE j.target_id=? ORDER BY j.name", (t["id"],))
        creds = []
        if t["type"] == "rsync":
            creds.append(("Art", "rsync – normale Ordner, ohne Werkzeug lesbar (Ordner JJJJ-MM-TT_HHMMSS)"))
            creds.append(("Ort", f"{c.get('user', '') + '@' if c.get('user') else ''}{c.get('host') or 'lokal'}:{c.get('path', '')}"))
        else:
            creds.append(("Repository", repo))
            creds.append(("Repository-Passwort", c.get("repo_password", "")))
        if t["type"] == "local" and c.get("smb_user"):
            creds += [("SMB-Benutzer", c.get("smb_user", "")), ("SMB-Passwort", c.get("smb_password", ""))]
        if t["type"] in ("sftp", "rsync") and c.get("host"):
            creds.append(("SSH-Port", c.get("port") or "22"))
        if t["type"] == "rest" and c.get("rest_user"):
            creds += [("REST-Benutzer", c.get("rest_user", "")), ("REST-Passwort", c.get("rest_password", ""))]
        if t["type"] == "s3":
            creds += [("Region", c.get("s3_region", "") or "–"), ("Access Key", c.get("s3_access_key", "")),
                      ("Secret Key", c.get("s3_secret_key", ""))]
        key = c.get("ssh_key", "")
        env = []
        if t["type"] == "s3":
            env = [f"export AWS_ACCESS_KEY_ID='{c.get('s3_access_key', '')}'",
                   f"export AWS_SECRET_ACCESS_KEY='{c.get('s3_secret_key', '')}'"]
        cmds = "" if t["type"] == "rsync" else "\n".join(env + [
            f"export RESTIC_REPOSITORY='{repo}'",
            "export RESTIC_PASSWORD='…Repository-Passwort von oben…'",
            "restic snapshots                       # alle Versionen anzeigen",
            "restic restore latest --target /restore   # neueste Version zurückholen",
            "restic restore <ID> --target /restore --include /pfad/datei   # einzelne Datei"])
        if t["type"] == "sftp" and key:
            cmds += "\n# SSH-Schlüssel unten als Datei speichern (chmod 600) und angeben:\n" \
                    f"restic -o sftp.command='ssh -p {c.get('port') or '22'} -i ./bbs_key {c.get('user', '')}@{c.get('host', '')} -s sftp' snapshots"
        sbhere = sb.get("target_id") == t["id"] and sb.get("enabled")
        rows.append(f"""<section><h2>{e(t['name'])} <small>{e(t['type'])}</small></h2>
          <table>{''.join(f'<tr><th>{e(k)}</th><td><code>{e(str(v))}</code></td></tr>' for k, v in creds)}</table>
          <p class="muted">Jobs: {e(', '.join(f"{j['name']} ({j['agent'] or '–'})" for j in jobs) or 'keine')}
          {'<br><b>Hier liegt auch die Server-Sicherung</b> (Host <code>backupbutsmart-server</code>, Tag <code>bbs-server</code>).' if sbhere else ''}</p>
          {f'<pre>{e(cmds)}</pre>' if cmds else ''}
          {f'<details open><summary>SSH-Schlüssel</summary><pre class="key">{e(key)}</pre></details>' if key else ''}
        </section>""")
    sb_txt = ("Die Server-Konfiguration wird automatisch gesichert (siehe Ziel oben). Wiederherstellen: "
              "<code>restic restore latest --host backupbutsmart-server --tag bbs-server --target /restore</code>, "
              "dann die Datei <code>backupbutsmart-server.tar.gz</code> entpacken und der Anleitung "
              "<code>WIEDERHERSTELLEN.txt</code> darin folgen.") if sb.get("enabled") else \
        "<b>Die Server-Sicherung ist nicht eingerichtet.</b> Ohne sie müssen Agents, Ziele und Jobs nach einem Ausfall neu angelegt werden – die Backups selbst bleiben aber mit den Angaben oben lesbar."
    return f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>BACKUPbutSMART Notfall-Kit</title>
<style>
 body {{ font: 13px/1.45 system-ui, sans-serif; color:#111; max-width: 900px; margin: 24px auto; padding: 0 18px; }}
 h1 {{ margin: 0 0 4px; }} h2 {{ margin: 22px 0 6px; font-size: 17px; border-bottom: 2px solid #f28c28; padding-bottom: 3px; }}
 h2 small {{ color:#666; font-weight: 400; font-size: 12px; }}
 table {{ border-collapse: collapse; width: 100%; }} th {{ text-align: left; width: 190px; color:#444; font-weight: 600; vertical-align: top; }}
 th, td {{ padding: 3px 6px; border-bottom: 1px solid #ddd; }} code {{ word-break: break-all; }}
 pre {{ background: #f4f4f4; padding: 8px; white-space: pre-wrap; word-break: break-all; font-size: 11.5px; }}
 .key {{ font-size: 9.5px; }} .muted {{ color:#555; }}
 .warn {{ border: 2px solid #c0392b; padding: 8px 12px; margin: 12px 0; }}
 section {{ break-inside: avoid; }} .bar button {{ font-size: 14px; padding: 6px 14px; }}
 @media print {{ .bar {{ display: none; }} body {{ margin: 0; }} }}
</style></head><body>
<div class="bar"><button onclick="print()">Drucken / als PDF speichern</button></div>
<h1>BACKUPbutSMART – Notfall-Kit</h1>
<div class="muted">Erstellt {time.strftime('%d.%m.%Y %H:%M')} von {e(user)} · Server {e(server_url)} · Version {e(version)}</div>
<div class="warn"><b>Streng vertraulich.</b> Dieses Dokument enthält alle Passwörter und Schlüssel, um die Backups zu lesen.
Sicher ablegen (z. B. als Anhang in Bitwarden oder ausgedruckt im Tresor) und nicht per E-Mail verschicken.
Nach einer Passwortänderung an einem Ziel neu erstellen.</div>
<h2>Was tun, wenn der BACKUPbutSMART-Server weg ist?</h2>
<ol>
 <li>Die Backups liegen auf den Zielen unten, nicht auf dem Server – sie sind weiterhin vollständig.</li>
 <li>Auf einem beliebigen Rechner <a href="https://restic.net">restic</a> installieren (Linux: <code>apt install restic</code>, Windows: restic.exe).</li>
 <li>Mit den Befehlen beim jeweiligen Ziel die Versionen anzeigen und wiederherstellen.</li>
 <li>{sb_txt}</li>
</ol>
{''.join(rows) or '<p>Noch keine Ziele angelegt.</p>'}
</body></html>"""
