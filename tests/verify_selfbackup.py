"""Test: Wiederherstellungstest, Server-Sicherung, Notfall-Kit, Überfällig-Warnung, Versionen.
Voraussetzung: Server auf 127.0.0.1:8080 (admin / Test12345678, BBS_DATA_DIR=/tmp/bbsdata),
Agent-Binary in server/downloads, restic im PATH."""
import http.server
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time

import httpx

os.environ["BBS_DATA_DIR"] = "/tmp/bbsdata"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
S = "http://127.0.0.1:8080"
AGENT = os.path.join(os.path.dirname(__file__), "..", "server", "downloads", "bbs-agent-linux-amd64")
DB = "/tmp/bbsdata/backupbutsmart.db"
fails = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


def sql(q, a=()):
    c = sqlite3.connect(DB, timeout=10)
    cur = c.execute(q, a)
    c.commit()
    rid = cur.lastrowid
    c.close()
    return rid


# Webhook-Empfänger für Benachrichtigungen
hooks = []


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        hooks.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200); self.end_headers()

    def log_message(self, *a):
        pass


threading.Thread(target=http.server.HTTPServer(("127.0.0.1", 8099), Hook).serve_forever, daemon=True).start()

c = httpx.Client(base_url=S, timeout=60)
c.post("/api/login", json={"username": "admin", "password": "Test12345678"}).raise_for_status()

print("Version")
me = c.get("/api/me").json()
ver = open(os.path.join(os.path.dirname(__file__), "..", "VERSION")).read().strip()
check(me["version"] == ver, f"Server-Version aus Datei VERSION: {me['version']}")
check(f"## {ver}" in c.get("/api/changelog").text, "Changelog enthält aktuelle Version")

os.makedirs("/tmp/agent16", exist_ok=True)
cfg = "/tmp/agent16/agent.json"
if os.path.exists(cfg):
    os.remove(cfg)
tok = c.post("/api/enroll-tokens", json={}).json()["token"]
subprocess.run([AGENT, "enroll", "-server", S, "-token", tok, "-config", cfg], check=True, capture_output=True)
conf = json.load(open(cfg)); conf["data_dir"] = "/tmp/agent16/data"; json.dump(conf, open(cfg, "w"))
c.put("/api/settings", json={"poll_interval": 3, "notify": {"url": "http://127.0.0.1:8099/hook", "on": "failed", "agent_offline": False, "stale": True}})
agent = subprocess.Popen([AGENT, "run", "-config", cfg], stdout=open("/tmp/agent16.log", "w"), stderr=subprocess.STDOUT)
time.sleep(4)
aid = c.get("/api/agents").json()[0]["id"]
tok2 = c.post("/api/enroll-tokens", json={}).json()["token"]
old = c.post("/api/agent/enroll", json={"token": tok2, "hostname": "alt-pc", "os": "linux", "version": "0.9.0"}).json()["agent_id"]
ag = {a["id"]: a for a in c.get("/api/agents").json()}
check(ag[aid]["version"] == ver and not ag[aid]["outdated"], f"Agent meldet {ag[aid]['version']}, nicht veraltet")
check(ag[old]["outdated"], "Agent 0.9.0 als veraltet markiert")
check(c.get("/api/dashboard").json()["outdated_agents"] == 1, "Dashboard zählt veraltete Agents")


def wait(rid, t=300):
    for _ in range(t * 2):
        r = c.get(f"/api/runs/{rid}").json()
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.5)
    raise SystemExit("Zeitüberschreitung")


shutil.rmtree("/tmp/repo16", ignore_errors=True)
shutil.rmtree("/tmp/src16", ignore_errors=True)
os.makedirs("/tmp/src16/a/b", exist_ok=True)
for i in range(30):
    open(f"/tmp/src16/a/b/datei{i}.txt", "w").write(f"Inhalt {i} " * (i * 50 + 1))
subprocess.run("head -c 5M /dev/urandom > /tmp/src16/gross.bin", shell=True)
tid = c.post("/api/targets", json={"name": "NAS", "type": "local", "config": {"path": "/tmp/repo16", "repo_password": "pw16-geheim"}}).json()["id"]
os.makedirs("/tmp/rs16", exist_ok=True)
tr = c.post("/api/targets", json={"name": "rsync", "type": "rsync", "config": {"path": "/tmp/rs16"}}).json()["id"]
job = c.post("/api/jobs", json={"name": "Dokumente", "agent_id": aid, "target_id": tid, "paths": "/tmp/src16", "excludes": "",
                                "schedule": "0 22 * * *", "retention": {"last": 5}, "options": {"verify": "monthly"}}).json()
check(c.post("/api/jobs", json={"name": "x", "agent_id": aid, "target_id": tid, "paths": "/x", "excludes": "", "schedule": "",
                                "retention": {}, "options": {"verify": "täglich"}}).status_code == 400, "Ungültiges Test-Intervall abgelehnt")

print("Wiederherstellungstest automatisch nach geplantem Backup")
now = time.time()
rid = sql("INSERT INTO runs(job_id,agent_id,target_id,kind,trigger,status,created,log) VALUES(?,?,?,?,?,?,?,'')",
          (job["id"], aid, tid, "backup", "schedule", "queued", now))
r = wait(rid)
check(r["status"] == "success", "Geplantes Backup erfolgreich")
time.sleep(1)
vr = c.get("/api/runs", params={"job_id": job["id"]}).json()
v = [x for x in vr if x["kind"] == "verify"]
check(len(v) == 1 and v[0]["trigger"] == "schedule", "Wiederherstellungstest wurde automatisch angelegt")
vres = wait(v[0]["id"]) if v else {}
check(vres.get("status") == "success", f"Wiederherstellungstest erfolgreich ({vres.get('status')})")
st = vres.get("stats") or {}
check(st.get("files_tested", 0) == 10 and st.get("check_ok"), f"10 Dateien getestet, check ok ({st})")
check("Wiederherstellungstest bestanden" in vres.get("log", ""), "Log enthält Ergebnis")
check(not [p for p in os.listdir("/tmp/agent16/data") if p.startswith("verify-")], "Testordner auf dem Agent wieder gelöscht")
rid = sql("INSERT INTO runs(job_id,agent_id,target_id,kind,trigger,status,created,log) VALUES(?,?,?,?,?,?,?,'')",
          (job["id"], aid, tid, "backup", "schedule", "queued", time.time()))
wait(rid); time.sleep(1)
check(len([x for x in c.get("/api/runs", params={"job_id": job["id"]}).json() if x["kind"] == "verify"]) == 1,
      "Kein zweiter Test innerhalb des Intervalls")
d = c.get("/api/dashboard").json()
js = [x for x in d["job_stats"] if x["id"] == job["id"]][0]
check(js["verify"] and js["verify"]["status"] == "success" and js["verify"]["files"] == 10, "Dashboard zeigt Testergebnis")

print("Wiederherstellungstest erkennt beschädigtes Repository")
shutil.copytree("/tmp/repo16", "/tmp/repo16-bak")
packs = [os.path.join(dp, f) for dp, _, fs in os.walk("/tmp/repo16/data") for f in fs]
for p in packs:
    os.remove(p)
bad = wait(c.post("/api/tasks", json={"kind": "verify", "job_id": job["id"]}).json()["run_id"])
check(bad["status"] == "failed", "Test schlägt bei fehlenden Daten fehl")
h = [a for a in c.get("/api/dashboard").json()["health"] if a["id"] == aid][0]
check(h["light"] == "red" and "Wiederherstellungstest" in h["reason"], f"Ampel rot: {h['reason']}")
time.sleep(1)
check(any("Wiederherstellungstest" in json.dumps(x, ensure_ascii=False) for x in hooks), "Benachrichtigung über fehlgeschlagenen Test")
shutil.rmtree("/tmp/repo16"); shutil.move("/tmp/repo16-bak", "/tmp/repo16")
ok = wait(c.post("/api/tasks", json={"kind": "verify", "job_id": job["id"]}).json()["run_id"])
h = [a for a in c.get("/api/dashboard").json()["health"] if a["id"] == aid][0]
check(ok["status"] == "success" and h["light"] == "green", "Nach Reparatur wieder grün")
rj = c.post("/api/jobs", json={"name": "rs", "agent_id": aid, "target_id": tr, "paths": "/tmp/src16", "excludes": "",
                               "schedule": "", "retention": {}, "options": {}}).json()
check(c.post("/api/tasks", json={"kind": "verify", "job_id": rj["id"]}).status_code == 400, "Kein Test für rsync-Ziele")

print("Server-Sicherung")
check(c.get("/api/dashboard").json()["server_backup"]["state"] == "off", "Dashboard: Server-Sicherung nicht eingerichtet")
check(c.put("/api/selfbackup", json={"enabled": True, "agent_id": aid, "target_id": tr}).status_code == 400, "rsync-Ziel abgelehnt")
check(c.put("/api/selfbackup", json={"enabled": True, "agent_id": aid, "target_id": tid, "schedule": "jeden Tag"}).status_code == 400, "Ungültiger Zeitplan abgelehnt")
s = c.put("/api/selfbackup", json={"enabled": True, "agent_id": aid, "target_id": tid, "schedule": "30 3 * * *", "keep": 5}).json()
check(s["enabled"] and s["state"] == "pending" and s["next_run"], "Gespeichert, erster Lauf steht aus")
check(httpx.get(S + "/api/agent/selfbackup/1", headers={"Authorization": "Bearer " + conf["agent_token"]}).status_code == 403,
      "Agent bekommt die Datenbank nur während eines Auftrags")
sr = wait(c.post("/api/selfbackup/run").json()["run_id"])
check(sr["status"] == "success" and sr["stats"].get("snapshot"), f"Server-Sicherung erfolgreich ({sr['status']})")
check(not os.path.exists("/tmp/agent16/data/server-backup"), "Temporäre Kopie auf dem Agent gelöscht")
check(c.get("/api/dashboard").json()["server_backup"]["state"] == "ok", "Dashboard: Server-Sicherung ok")
env = {**os.environ, "RESTIC_REPOSITORY": "/tmp/repo16", "RESTIC_PASSWORD": "pw16-geheim"}
snaps = json.loads(subprocess.run(["restic", "snapshots", "--json", "--host", "backupbutsmart-server", "--tag", "bbs-server"],
                                  env=env, capture_output=True, text=True).stdout)
check(len(snaps) == 1, "Snapshot mit Host backupbutsmart-server im Repository")
shutil.rmtree("/tmp/sbrest", ignore_errors=True)
subprocess.run(["restic", "restore", "latest", "--host", "backupbutsmart-server", "--target", "/tmp/sbrest"], env=env, capture_output=True)
tgz = [os.path.join(dp, f) for dp, _, fs in os.walk("/tmp/sbrest") for f in fs if f.endswith(".tar.gz")]
check(len(tgz) == 1, "Archiv per restic wiederhergestellt")
with tarfile.open(tgz[0]) as t:
    names = t.getnames()
    t.extractall("/tmp/sbrest/x")
check(set(names) >= {"backupbutsmart.db", "secret.key", "WIEDERHERSTELLEN.txt", "VERSION"}, f"Inhalt: {names}")
check(open("/tmp/sbrest/x/secret.key", "rb").read().strip() == open("/tmp/bbsdata/secret.key", "rb").read().strip(), "Schlüssel stimmt")
u = sqlite3.connect("/tmp/sbrest/x/backupbutsmart.db").execute("SELECT username FROM users").fetchall()
check(("admin",) in u, "Datenbank-Kopie lesbar und vollständig")
# Restore-Probe: Server mit wiederhergestellten Dateien entschlüsselt die Ziel-Passwörter
probe = subprocess.run([sys.executable, "-c", "from app import db, security, main; t=db.q1('SELECT * FROM targets WHERE name=?',('NAS',)); "
                        "print(main.target_out(t, reveal=True)['config']['repo_password'])"],
                       cwd=os.path.join(os.path.dirname(__file__), "..", "server"), env={**os.environ, "BBS_DATA_DIR": "/tmp/sbrest/x"},
                       capture_output=True, text=True)
check(probe.stdout.strip().endswith("pw16-geheim"), "Wiederhergestellter Server kann die Passwörter entschlüsseln")
dl = c.get("/api/selfbackup/download")
check(dl.status_code == 200 and "attachment" in dl.headers["content-disposition"], "Direkter Download")
with tarfile.open(fileobj=io.BytesIO(dl.content)) as t:
    check("backupbutsmart.db" in t.getnames(), "Download enthält die Datenbank")
c.post("/api/users", json={"username": "leser", "password": "Leser-Passwort1", "role": "viewer"})
lc = httpx.Client(base_url=S); lc.post("/api/login", json={"username": "leser", "password": "Leser-Passwort1"})
check(lc.get("/api/selfbackup/download").status_code == 403, "Download nur für Admins")
check(lc.post("/api/emergency-kit", json={"password": "Leser-Passwort1"}).status_code == 403, "Notfall-Kit nur für Admins")
check(lc.get("/api/dashboard").json()["server_backup"] is None, "Nicht-Admins sehen den Server-Sicherungsstatus nicht")

print("Notfall-Kit")
check(c.post("/api/emergency-kit", json={"password": "falsch"}).status_code == 403, "Falsches Passwort abgelehnt")
kit = c.post("/api/emergency-kit", json={"password": "Test12345678"})
check(kit.status_code == 200 and "pw16-geheim" in kit.text and "restic restore latest" in kit.text, "Kit enthält Passwort und Befehle")
check("no-store" in kit.headers.get("cache-control", ""), "Kit wird nicht zwischengespeichert")
check("Hier liegt auch die Server-Sicherung" in kit.text, "Kit nennt den Ort der Server-Sicherung")
open("/tmp/kit.html", "w").write(kit.text)

print("Warnung bei überfälligen Backups")
from app import scheduler  # noqa: E402  (gleiche Datenbank wie der Server)
hooks.clear()
sj = c.post("/api/jobs", json={"name": "Laptop nachts", "agent_id": aid, "target_id": tid, "paths": "/tmp/src16", "excludes": "",
                               "schedule": "0 3 * * *", "retention": {}, "options": {"verify": "off"}}).json()
sql("UPDATE jobs SET created=? WHERE id=?", (time.time() - 4 * 86400, sj["id"]))
scheduler.stale_check(time.time())
msgs = [x for x in hooks if "überfällig" in json.dumps(x, ensure_ascii=False)]
check(len(msgs) == 1 and "Laptop nachts" in json.dumps(msgs[0], ensure_ascii=False), "Überfällig-Meldung für den Job")
scheduler.stale_check(time.time())
check(len([x for x in hooks if "überfällig" in json.dumps(x, ensure_ascii=False)]) == 1, "Keine Wiederholung der Meldung")
r = wait(c.post(f"/api/jobs/{sj['id']}/run").json()["run_id"])
scheduler.stale_check(time.time())
check("job-%d" % sj["id"] not in (json.loads(sqlite3.connect(DB).execute(
    "SELECT value FROM settings WHERE key='stale_notified'").fetchone()[0]) or {}), "Nach erfolgreichem Lauf zurückgesetzt")
c.put("/api/settings", json={"notify": {"url": "http://127.0.0.1:8099/hook", "on": "failed", "stale": False}})
sql("UPDATE jobs SET created=? WHERE id=?", (time.time() - 4 * 86400, job["id"]))
hooks.clear()
sql("DELETE FROM runs WHERE job_id=?", (job["id"],))
scheduler.stale_check(time.time())
check(not hooks, "Abschaltbar in den Einstellungen")

agent.terminate()
print("\nERGEBNIS:", "ALLES OK" if not fails else f"{len(fails)} Fehler: {fails}")
raise SystemExit(1 if fails else 0)
