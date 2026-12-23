"""Test: S3-Ziel, Bandbreiten-Zeitfenster, Live-Updates (SSE), ruhiges Access-Log.
Voraussetzung: Server auf 127.0.0.1:8080 (admin / Test12345678, Log nach /tmp/server.log),
S3-Testserver auf 127.0.0.1:9000 (z. B. `moto_server -p 9000`), Agent-Binary in server/downloads, restic im PATH."""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
S = "http://127.0.0.1:8080"
AGENT = os.path.join(os.path.dirname(__file__), "..", "server", "downloads", "bbs-agent-linux-amd64")
fails = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


c = httpx.Client(base_url=S, timeout=60)
c.post("/api/login", json={"username": "admin", "password": "Test12345678"}).raise_for_status()

os.makedirs("/tmp/agent15", exist_ok=True)
cfg = "/tmp/agent15/agent.json"
if os.path.exists(cfg):
    os.remove(cfg)
tok = c.post("/api/enroll-tokens", json={}).json()["token"]
subprocess.run([AGENT, "enroll", "-server", S, "-token", tok, "-config", cfg], check=True, capture_output=True)
conf = json.load(open(cfg)); conf["data_dir"] = "/tmp/agent15/data"; json.dump(conf, open(cfg, "w"))
c.put("/api/settings", json={"poll_interval": 3})
agent = subprocess.Popen([AGENT, "run", "-config", cfg], stdout=open("/tmp/agent15.log", "w"), stderr=subprocess.STDOUT)
time.sleep(4)
aid = c.get("/api/agents").json()[0]["id"]


def wait(rid, t=300):
    for _ in range(t * 2):
        r = c.get(f"/api/runs/{rid}").json()
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.5)
    raise SystemExit("Zeitüberschreitung")


print("S3-Ziel")
base = {"name": "Hetzner S3", "type": "s3"}
bad = c.post("/api/targets", json={**base, "config": {"s3_endpoint": "http://127.0.0.1:9000", "s3_bucket": "Falsch_Name",
                                                       "s3_access_key": "a", "s3_secret_key": "b", "repo_password": "x"}})
check(bad.status_code == 400 and "Bucket" in bad.json()["detail"], "Ungültiger Bucket-Name abgelehnt")
bad = c.post("/api/targets", json={**base, "config": {"s3_endpoint": "http://127.0.0.1:9000", "s3_bucket": "bbs-test",
                                                       "s3_access_key": "a", "repo_password": "x"}})
check(bad.status_code == 400, "Fehlender Secret Key abgelehnt")
s3cfg = {"s3_endpoint": "http://127.0.0.1:9000", "s3_bucket": "bbs-test", "s3_prefix": "fileserver",
         "s3_region": "us-east-1", "s3_access_key": "testing", "s3_secret_key": "testing",
         "s3_path_style": "on", "repo_password": "s3-geheim"}
t = c.post("/api/targets", json={**base, "config": s3cfg}).json()
check(t["config"]["s3_secret_key"] == "" and t["config"]["s3_secret_key_set"], "Secret Key wird nicht zurückgegeben")
check(t["config"]["s3_path_style"] is True, "Path-Style als Ja/Nein gespeichert")
tr = wait(c.post(f"/api/targets/{t['id']}/test", json={"agent_id": aid}).json()["run_id"])
check(tr["status"] == "success", f"Verbindungstest S3 ({tr['status']}) {tr['log'][-300:] if tr['status'] != 'success' else ''}")
os.makedirs("/tmp/src15/docs", exist_ok=True)
open("/tmp/src15/docs/rechnung.txt", "w").write("Rechnung 42\n")
subprocess.run("head -c 20M /dev/urandom > /tmp/src15/daten.bin", shell=True)
now = datetime.now()
win_in = (f"{(now.hour - 1) % 24:02d}:00", f"{(now.hour + 1) % 24:02d}:59")
win_out = (f"{(now.hour + 2) % 24:02d}:00", f"{(now.hour + 3) % 24:02d}:00")
job = c.post("/api/jobs", json={"name": "S3 Job", "agent_id": aid, "target_id": t["id"], "paths": "/tmp/src15",
                                "excludes": "", "schedule": "", "retention": {"last": 3},
                                "options": {"bwlimit_kb": 80000, "bw_start": win_in[0], "bw_end": win_in[1]}}).json()
r1 = wait(c.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
check(r1["status"] == "success", f"Backup nach S3 ({r1['status']}) {r1['log'][-400:] if r1['status'] != 'success' else ''}")
check(r1["stats"].get("repo_size", 0) > 20_000_000, f"Repository-Größe auf S3: {r1['stats'].get('repo_size')}")
check("auf 80000 KB/s begrenzt" in r1["log"], "Im Zeitfenster: Begrenzung im Log vermerkt")

print("Bandbreiten-Zeitfenster")
upd = {"name": "S3 Job", "agent_id": aid, "target_id": t["id"], "paths": "/tmp/src15", "excludes": "", "schedule": "",
       "retention": {"last": 3}, "options": {"bwlimit_kb": 80000, "bw_start": win_out[0], "bw_end": win_out[1]}}
c.put(f"/api/jobs/{job['id']}", json=upd).raise_for_status()
r2 = wait(c.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
check(r2["status"] == "success" and "volle Bandbreite" in r2["log"], "Außerhalb des Zeitfensters: volle Bandbreite")
bad = c.put(f"/api/jobs/{job['id']}", json={**upd, "options": {"bwlimit_kb": 1, "bw_start": "7 Uhr", "bw_end": "22:00"}})
check(bad.status_code == 400, "Falsches Zeitformat abgelehnt")
bad = c.put(f"/api/jobs/{job['id']}", json={**upd, "options": {"bwlimit_kb": 1, "bw_start": "07:00", "bw_end": ""}})
check(bad.status_code == 400, "Nur Beginn ohne Ende abgelehnt")
from app.main import in_window  # noqa: E402
d = lambda h, m=0: datetime(2026, 1, 1, h, m)  # noqa: E731
check(in_window("07:00", "22:00", d(12)) and not in_window("07:00", "22:00", d(23)), "Fenster tagsüber")
check(in_window("22:00", "06:00", d(23)) and in_window("22:00", "06:00", d(3)) and not in_window("22:00", "06:00", d(12)),
      "Fenster über Mitternacht")

print("Wiederherstellen von S3")
sn = wait(c.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).json()["run_id"])
check(sn["status"] == "success" and len(sn["result"]) == 2, "Versionen von S3 gelesen")
subprocess.run(["rm", "-rf", "/tmp/restore15"])
rr = wait(c.post("/api/tasks", json={"kind": "restore", "job_id": job["id"], "params": {
    "snapshot": sn["result"][0]["id"], "paths": ["/tmp/src15/docs/rechnung.txt"], "types": ["file"],
    "snap_paths": ["/tmp/src15"], "target_dir": "/tmp/restore15"}}).json()["run_id"])
found = subprocess.run("cat $(find /tmp/restore15 -name rechnung.txt)", shell=True, capture_output=True, text=True).stdout
check(rr["status"] == "success" and "Rechnung 42" in found, "Datei aus S3 wiederhergestellt")

tok2 = c.post("/api/enroll-tokens", json={}).json()["token"]
old = c.post("/api/agent/enroll", json={"token": tok2, "hostname": "alt-pc", "os": "linux", "version": "0.9.0"}).json()

print("Live-Updates (SSE)")
events = []
stop = threading.Event()


def listen():
    with httpx.Client(base_url=S, cookies=c.cookies, timeout=None) as sc:
        with sc.stream("GET", "/api/events") as resp:
            for line in resp.iter_lines():
                if line.startswith("data: "):
                    events.append((time.time(), json.loads(line[6:])))
                if stop.is_set():
                    break


th = threading.Thread(target=listen, daemon=True)
th.start()
time.sleep(2)
check(len(events) == 1, f"Sofort ein Startereignis ({len(events)})")
rev0 = events[-1][1]["rev"] if events else None
time.sleep(8)  # Agent fragt in dieser Zeit mehrfach nach Aufträgen
check(len(events) == 1, f"Agent-Abfragen lösen keine Neuladung aus ({len(events)} Ereignisse in 8 s)")
t0 = time.time()
c.patch(f"/api/agents/{old['agent_id']}", json={"name": "alt-pc-umbenannt"})
time.sleep(2.5)
check(len(events) == 2 and events[-1][1]["rev"] > rev0 and events[-1][0] - t0 < 2.5,
      f"Änderung kommt innerhalb von 2 s an ({len(events)} Ereignisse)")
lr = c.post(f"/api/jobs/{job['id']}/run").json()["run_id"]
wait(lr)
time.sleep(1.5)
kinds = [e[1] for e in events[2:]]
check(any(e["rev"] > events[1][1]["rev"] for e in kinds), "Backup-Start/-Ende melden Änderungen")
stop.set()
check(httpx.get(S + "/api/events").status_code == 401, "Live-Verbindung nur angemeldet")

print("Access-Log")
httpx.get(S + "/healthz"); time.sleep(0.5)
log = open("/tmp/server.log").read()
check("/api/agent/poll" not in log and "/healthz" not in log and "/api/agent/runs/" not in log,
      "Agent-Abfragen, Fortschritt und Healthcheck nicht im Log")
check("POST /api/jobs" in log, "Normale Aktionen werden weiter protokolliert")
check(" 401" in log, "Fehler (401) werden weiter protokolliert")

agent.terminate()
print("\nERGEBNIS:", "ALLES OK" if not fails else f"{len(fails)} Fehler: {fails}")
raise SystemExit(1 if fails else 0)
