"""Test: Docker-Sicherung (Stacks erkennen, anhalten, Datenbank-Dumps, garantierter Neustart,
Wiederherstellung mit Dump-Import). Läuft gegen tests/fake_docker.py statt echtem Docker.
Voraussetzung: Server auf 127.0.0.1:8080 (admin / Test12345678, BBS_DATA_DIR=/tmp/bbsdata), Agent-Binary in server/downloads, restic."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
S = "http://127.0.0.1:8080"
AGENT = os.path.join(HERE, "..", "server", "downloads", "bbs-agent-linux-amd64")
DK = "/tmp/dk"
fails = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


shutil.rmtree(DK, ignore_errors=True)
fake = subprocess.Popen([sys.executable, os.path.join(HERE, "fake_docker.py")], stdout=subprocess.PIPE, text=True)
fake.stdout.readline()
D = httpx.Client(transport=httpx.HTTPTransport(uds=f"{DK}/docker.sock"), base_url="http://docker")
events = lambda: D.get("/_events").json()  # noqa: E731
state = lambda n: [x for x in D.get("/containers/json").json() if x["Names"][0] == "/" + n][0]["State"]  # noqa: E731

c = httpx.Client(base_url=S, timeout=60)
c.post("/api/login", json={"username": "admin", "password": "Test12345678"}).raise_for_status()
os.makedirs("/tmp/agent17", exist_ok=True)
cfg = "/tmp/agent17/agent.json"
if os.path.exists(cfg):
    os.remove(cfg)
tok = c.post("/api/enroll-tokens", json={}).json()["token"]
env = {**os.environ, "BBS_DOCKER_SOCKET": f"{DK}/docker.sock", "BBS_DATA_DIR": "/tmp/agent17/data"}
subprocess.run([AGENT, "enroll", "-server", S, "-token", tok, "-config", cfg], check=True, capture_output=True, env=env)
c.put("/api/settings", json={"poll_interval": 3})
agent = subprocess.Popen([AGENT, "run", "-config", cfg], stdout=open("/tmp/agent17.log", "w"), stderr=subprocess.STDOUT, env=env)
time.sleep(4)
a = c.get("/api/agents").json()[0]
aid = a["id"]
check(a["docker"] == 1, "Agent meldet: Docker erreichbar")
check(json.load(open(cfg))["data_dir"] == "/tmp/agent17/data", "Datenordner per BBS_DATA_DIR (für den Agent-Container)")


def wait(rid, t=300):
    for _ in range(t * 2):
        r = c.get(f"/api/runs/{rid}").json()
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.5)
    raise SystemExit("Zeitüberschreitung")


print("Container erkennen")
r = wait(c.post(f"/api/agents/{aid}/docker").json()["run_id"])
check(r["status"] == "success", "Docker-Übersicht geladen")
g = {x["name"]: x for x in r["result"]["groups"]}
check(set(g) >= {"paperless", "heimdall", "jellyfin", "dockhand", "backupbutsmart", "bitwarden"}, f"Stacks: {sorted(g)}")
dbs = {cc["name"]: cc["db"] for cc in g["paperless"]["containers"]}
check(dbs == {"paperless-webserver-1": "", "paperless-db-1": "postgres", "paperless-broker-1": "cache"}, f"Datenbanken erkannt: {dbs}")
check(g["bitwarden"]["containers"][0]["db"] == "mysql", "MariaDB erkannt")
check(g["paperless"]["workdir_resolved"] == f"{DK}/dockhand/data/stacks/paperless",
      f"Compose-Ordner von Dockhand-Stacks aufgelöst: {g['paperless']['workdir_resolved']}")
check(g["backupbutsmart"]["containers"][0]["server"], "BACKUPbutSMART-Server erkannt")
check(g["jellyfin"]["kind"] == "container", "Einzelcontainer ohne Compose")
check(any(m["skip"] for m in g["heimdall"]["containers"][0]["mounts"]), "/etc/localtime als Systemdatei markiert")

print("Job anlegen")
shutil.rmtree("/tmp/repo17", ignore_errors=True)
tid = c.post("/api/targets", json={"name": "NAS", "type": "local", "config": {"path": "/tmp/repo17", "repo_password": "dk-geheim"}}).json()["id"]
os.makedirs("/tmp/rs17", exist_ok=True)
trs = c.post("/api/targets", json={"name": "rs", "type": "rsync", "config": {"path": "/tmp/rs17"}}).json()["id"]
groups = [{"name": "paperless", "mode": "dump"}, {"name": "heimdall", "mode": "stop"}, {"name": "jellyfin", "mode": "running"},
          {"name": "bitwarden", "mode": "dump"}, {"name": "backupbutsmart", "mode": "stop"}]
base = {"name": "NAS-Container", "agent_id": aid, "target_id": tid, "paths": "", "excludes": "", "schedule": "0 3 * * *",
        "retention": {"last": 5}, "options": {"docker": {"groups": groups, "skip_readonly": True, "max_stop_min": 30}}}
check(c.post("/api/jobs", json={**base, "options": {"docker": {"groups": []}}}).status_code == 400, "Ohne Auswahl abgelehnt")
check(c.post("/api/jobs", json={**base, "target_id": trs}).status_code == 400, "rsync-Ziel abgelehnt")
check(c.post("/api/jobs", json={**base, "options": {"docker": {"groups": [{"name": "x", "mode": "kaputt"}]}}}).status_code == 400, "Unbekannte Art abgelehnt")
job = c.post("/api/jobs", json=base).json()
check(job["paths"] == [] and job["options"]["docker"]["groups"][0]["mode"] == "dump", "Docker-Job gespeichert")

print("Backup")
D.post("/_reset")
run = wait(c.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
log = run["log"]
check(run["status"] == "success", f"Backup erfolgreich ({run['status']})")
ev = events()
acts = [(e["action"], e["name"]) for e in ev]
check(("dump", "paperless-db-1") in acts, "PostgreSQL-Dump von Paperless")
check(not any(a == "stop" and n.startswith("paperless") for a, n in acts), "Paperless läuft während des Dumps weiter")
check(("stop", "heimdall") in acts and ("start", "heimdall") in acts, "Heimdall angehalten und wieder gestartet")
i_stop, i_snap, i_start = log.find("⏸ heimdall angehalten"), log.find("Sichere", log.find("[2/5] heimdall")), log.find("▶ heimdall gestartet")
check(0 < i_stop < i_snap < i_start, "Reihenfolge: anhalten → sichern → starten")
check(("stop", "bitwarden-db-1") in acts and "Dump von bitwarden-db-1 fehlgeschlagen" in log,
      "Bitwarden: Dump fehlgeschlagen → stattdessen angehalten")
bw = [n for a, n in acts if a == "stop" and n.startswith("bitwarden")]
check(bw == ["bitwarden-bitwarden-1", "bitwarden-db-1"], f"Erst App, dann Datenbank angehalten: {bw}")
bs = [n for a, n in acts if a == "start" and n.startswith("bitwarden")]
check(bs == ["bitwarden-db-1", "bitwarden-bitwarden-1"], f"Erst Datenbank, dann App gestartet: {bs}")
check(not any(n == "backupbutsmart" for a, n in acts) and "BACKUPbutSMART-Server – läuft weiter" in log, "Server-Container wird nie angehalten")
check(not any(n == "jellyfin" for a, n in acts), "Jellyfin (laufen lassen) nicht angehalten")
check(all(state(n) == "running" for n in ["heimdall", "bitwarden-db-1", "bitwarden-bitwarden-1", "paperless-db-1"]), "Alle Container laufen wieder")
check(not os.path.exists("/tmp/agent17/data/docker-dumps/paperless"), "Dump-Ordner auf dem Agent gelöscht")

renv = {**os.environ, "RESTIC_REPOSITORY": "/tmp/repo17", "RESTIC_PASSWORD": "dk-geheim"}
snaps = json.loads(subprocess.run(["restic", "snapshots", "--json"], env=renv, capture_output=True, text=True).stdout)
tags = {t for s in snaps for t in s["tags"] if t.startswith("stack-")}
check(tags == {"stack-paperless", "stack-heimdall", "stack-jellyfin", "stack-bitwarden", "stack-backupbutsmart"}, f"Ein Snapshot pro Stack: {sorted(tags)}")


def files(tag):
    sid = [s for s in snaps if tag in s["tags"]][-1]["id"]
    out = subprocess.run(["restic", "ls", "--json", sid], env=renv, capture_output=True, text=True).stdout
    return [json.loads(l)["path"] for l in out.splitlines() if l.startswith("{") and '"node"' in l]


pf = files("stack-paperless")
check(any(p.endswith("paperless-db-1.postgres.sql") for p in pf), "Dump im Paperless-Snapshot")
check(any(p.endswith("paperless-db-1.inspect.json") for p in pf), "Container-Konfiguration im Snapshot")
check(any(p.endswith("dockhand/data/stacks/paperless/compose.yaml") for p in pf) and any(p.endswith("/.env") for p in pf),
      "compose.yaml und .env im Snapshot")
check(any(p.endswith("rechnung-2026.pdf") for p in pf), "Paperless-Dokumente im Snapshot")
check(not any("/pgdata" in p for p in pf), "Live-Datenbankdateien ausgelassen (Dump statt Dateien)")
check(any("redis/_data/dump.rdb" in p for p in pf), "Docker-Volume (Redis) gesichert")
hf = files("stack-heimdall")
check(any(p.endswith("heimdall/config/app.sqlite") for p in hf) and not any("localtime" in p for p in hf), "Heimdall ohne /etc/localtime")
jf = files("stack-jellyfin")
check(any(p.endswith("system.xml") for p in jf) and not any("film.mkv" in p for p in jf), "Jellyfin ohne schreibgeschützten Filmordner")
bf = files("stack-bitwarden")
check(any(p.endswith("bitwarden/mysql/ibdata1") for p in bf), "Bitwarden nach Rückfall mit Datenbankdateien (angehalten)")
d = c.get("/api/dashboard").json()
check([x for x in d["health"] if x["id"] == aid][0]["light"] == "green", "Ampel grün")

print("Abbruch während ein Stack angehalten ist")
D.post("/_reset")
subprocess.run(f"head -c 300M /dev/urandom > {DK}/heimdall/config/gross.bin", shell=True)
j2 = c.post("/api/jobs", json={**base, "name": "Heimdall langsam", "options": {"bwlimit_kb": 20000,
            "docker": {"groups": [{"name": "heimdall", "mode": "stop"}]}}}).json()
rid = c.post(f"/api/jobs/{j2['id']}/run").json()["run_id"]
for _ in range(60):
    if state("heimdall") == "exited":
        break
    time.sleep(0.5)
check(state("heimdall") == "exited", "Heimdall ist während der Sicherung angehalten")
time.sleep(2)
c.post(f"/api/runs/{rid}/cancel")
r = wait(rid)
time.sleep(1)
check(r["status"] == "cancelled", f"Lauf abgebrochen ({r['status']})")
check(state("heimdall") == "running", "Heimdall nach dem Abbruch automatisch wieder gestartet")

print("Agent stirbt, während ein Stack angehalten ist")
subprocess.run(f"head -c 300M /dev/urandom > {DK}/heimdall/config/gross.bin", shell=True)
rid = c.post(f"/api/jobs/{j2['id']}/run").json()["run_id"]
for _ in range(60):
    if state("heimdall") == "exited":
        break
    time.sleep(0.5)
agent.kill(); agent.wait()
con = sqlite3.connect("/tmp/bbsdata/backupbutsmart.db", timeout=10)  # Karenzzeit (60 s) überspringen
con.execute("UPDATE runs SET started=started-120 WHERE id=?", (rid,)); con.commit(); con.close()
check(state("heimdall") == "exited", "Heimdall ist beim Absturz des Agents angehalten")
agent = subprocess.Popen([AGENT, "run", "-config", cfg], stdout=open("/tmp/agent17.log", "a"), stderr=subprocess.STDOUT, env=env)
time.sleep(3)
check(state("heimdall") == "running", "Heimdall nach dem Neustart des Agents wieder gestartet")
check(not os.path.exists("/tmp/agent17/data/docker-stopped.json"), "Vermerk gelöscht")
r = wait(rid, 90)
check(r["status"] == "failed", f"Unterbrochener Lauf als fehlgeschlagen markiert ({r['status']})")
os.remove(f"{DK}/heimdall/config/gross.bin")

print("Wiederherstellung am Originalort mit Dump-Import")
D.post("/_reset")
os.remove(f"{DK}/paperless/media/rechnung-2026.pdf")
sn = wait(c.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).json()["run_id"])["result"]
ps = [s for s in sn if "stack-paperless" in (s.get("tags") or [])][0]
rr = wait(c.post("/api/tasks", json={"kind": "restore", "job_id": job["id"], "params": {
    "snapshot": ps["id"], "paths": [], "types": [], "snap_paths": ps["paths"], "in_place": True, "import_dumps": True}}).json()["run_id"])
check(rr["status"] == "success", f"Wiederherstellung erfolgreich ({rr['status']}) {'' if rr['status'] == 'success' else rr['log'][-500:]}")
check(os.path.exists(f"{DK}/paperless/media/rechnung-2026.pdf"), "Gelöschtes Dokument zurück")
acts = [(e["action"], e["name"]) for e in events()]
stops = [n for a, n in acts if a == "stop"]
check(stops[0] == "paperless-webserver-1" and set(stops) == {"paperless-webserver-1", "paperless-db-1", "paperless-broker-1"},
      f"Stack für die Wiederherstellung angehalten, App zuerst: {stops}")
i_db = acts.index(("start", "paperless-db-1"))
i_imp = acts.index(("import", "paperless-db-1"))
i_web = acts.index(("start", "paperless-webserver-1"))
check(i_db < i_imp < i_web, "Datenbank gestartet → Dump eingespielt → App gestartet")
imp = open(f"{DK}/imported-paperless-db-1.sql").read()
check(imp.startswith("-- PostgreSQL database cluster dump") and imp.count("Rechnung") == 2000, "Eingespielter Dump ist vollständig")
check(all(state(n) == "running" for n in ["paperless-webserver-1", "paperless-db-1", "paperless-broker-1"]), "Alle Paperless-Container laufen")

print("Wiederherstellungstest für Docker-Job")
v = wait(c.post("/api/tasks", json={"kind": "verify", "job_id": job["id"]}).json()["run_id"])
check(v["status"] == "success", f"Wiederherstellungstest ({v['status']})")

agent.terminate(); fake.terminate()
print("\nERGEBNIS:", "ALLES OK" if not fails else f"{len(fails)} Fehler: {fails}")
raise SystemExit(1 if fails else 0)
