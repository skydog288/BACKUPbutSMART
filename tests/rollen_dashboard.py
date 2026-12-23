"""Test: Rollen, Dashboard-Auswertungen, Live-Fortschritt, Home-Assistant-API.
Voraussetzung: Server läuft auf 127.0.0.1:8080 (admin / Test12345678), Agent-Binary in server/downloads, restic im PATH."""
import json
import os
import subprocess
import time

import httpx

S = "http://127.0.0.1:8080"
AGENT = os.path.join(os.path.dirname(__file__), "..", "server", "downloads", "bbs-agent-linux-amd64")
fails = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


admin = httpx.Client(base_url=S, timeout=60)
admin.post("/api/login", json={"username": "admin", "password": "Test12345678"}).raise_for_status()
check(admin.get("/api/me").json()["role"] == "admin", "Bestehender/erster Benutzer ist Administrator")

# Agent registrieren
os.makedirs("/tmp/agenttest", exist_ok=True)
cfg = "/tmp/agenttest/agent.json"
if os.path.exists(cfg):
    os.remove(cfg)
tok = admin.post("/api/enroll-tokens", json={}).json()["token"]
subprocess.run([AGENT, "enroll", "-server", S, "-token", tok, "-config", cfg], check=True, capture_output=True)
c = json.load(open(cfg)); c["data_dir"] = "/tmp/agenttest/data"; json.dump(c, open(cfg, "w"))
admin.put("/api/settings", json={"poll_interval": 3})
agent = subprocess.Popen([AGENT, "run", "-config", cfg], stdout=open("/tmp/agent.log", "w"), stderr=subprocess.STDOUT)
time.sleep(4)
aid = admin.get("/api/agents").json()[0]["id"]
# zweiter (nur registrierter, nie online) Agent für die Rechte-Tests
tok2 = admin.post("/api/enroll-tokens", json={}).json()["token"]
aid2 = admin.post("/api/agent/enroll", json={"token": tok2, "hostname": "fremder-pc", "os": "windows"}).json()["agent_id"]

subprocess.run(["rm", "-rf", "/tmp/repo-v14", "/tmp/restore-v14"])
tid = admin.post("/api/targets", json={"name": "Ugreen NAS", "type": "local",
                                       "config": {"path": "/tmp/repo-v14", "repo_password": "geheim123"}}).json()["id"]
job = admin.post("/api/jobs", json={"name": "Laptop Daten", "agent_id": aid, "target_id": tid, "paths": "/tmp/src",
                                     "excludes": "", "schedule": "0 22 * * *", "retention": {"last": 5},
                                     "options": {"bwlimit_kb": 40000}}).json()
job2 = admin.post("/api/jobs", json={"name": "Fremder Job", "agent_id": aid2, "target_id": tid, "paths": "C:\\Users",
                                      "excludes": "", "schedule": "", "retention": {}, "options": {}}).json()


def wait(rid, t=300, watch=None):
    for _ in range(t * 2):
        r = admin.get(f"/api/runs/{rid}").json()
        if watch:
            watch(r)
        if r["status"] not in ("queued", "running"):
            return r
        time.sleep(0.5)
    raise SystemExit("Zeitüberschreitung")


print("Live-Fortschritt")
seen = {}


def watch(r):
    s = r.get("stats") or {}
    if s.get("running"):
        for k in ("percent", "seconds_remaining", "current_file", "seconds_elapsed", "bytes_done"):
            if s.get(k) not in (None, ""):
                seen[k] = s[k]


r = wait(admin.post(f"/api/jobs/{job['id']}/run").json()["run_id"], watch=watch)
check(r["status"] == "success", f"Erstes Backup erfolgreich ({r['status']})")
for k in ("percent", "seconds_remaining", "current_file", "bytes_done"):
    check(k in seen, f"Fortschritt meldet {k} = {str(seen.get(k))[:50]}")
check(r["stats"].get("repo_size", 0) > 0, f"Repository-Größe gemeldet: {r['stats'].get('repo_size')}")
check(r["stats"].get("snapshots") == 1, f"Anzahl Versionen gemeldet: {r['stats'].get('snapshots')}")
open("/tmp/src/docs/hello.txt", "a").write(f"Änderung {time.time()}\n")
r2 = wait(admin.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
check(r2["status"] == "success" and r2["stats"]["data_added"] < 1_000_000, "Zweites Backup: nur Änderungen")

print("Dashboard")
d = admin.get("/api/dashboard").json()
h = {a["name"]: a for a in d["health"]}
me = [a for a in d["health"] if a["id"] == aid][0]
check(me["light"] == "green", f"Ampel Agent grün ({me['light']}: {me['reason']})")
check(h["fremder-pc"]["light"] == "grey", f"Ampel Job ohne Lauf grau ({h['fremder-pc']['light']})")
st = [t for t in d["storage"] if t["id"] == tid][0]
check(st["size"] and st["series"], f"Speicherverlauf: {st['size']} B, {len(st['series'])} Punkte")
check(st["logical"] > 400_000_000, f"Logische Größe {st['logical']}")
check(d["dedup"]["saved_pct"] and d["dedup"]["saved_pct"] > 0.4, f"Dedup-Ersparnis {d['dedup']['saved_pct']:.2f}")
js = [x for x in d["job_stats"] if x["id"] == job["id"]][0]
check(js["runs"] == 2 and js["rate"] == 1 and js["avg_duration"] > 0, f"Job-Statistik {js['runs']} Läufe, Ø {js['avg_duration']}s")

# Fehler → rot
admin.put(f"/api/targets/{tid}", json={"name": "Ugreen NAS", "type": "local",
                                       "config": {"path": "/tmp/repo-v14", "repo_password": "falsch"}})
rf = wait(admin.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
check(rf["status"] == "failed", "Backup mit falschem Passwort schlägt fehl")
me = [a for a in admin.get("/api/dashboard").json()["health"] if a["id"] == aid][0]
check(me["light"] == "red", f"Ampel danach rot ({me['reason']})")
admin.put(f"/api/targets/{tid}", json={"name": "Ugreen NAS", "type": "local",
                                       "config": {"path": "/tmp/repo-v14", "repo_password": "geheim123"}})

print("Rollen")
admin.post("/api/users", json={"username": "anna", "password": "Anna-Passwort1", "role": "restore", "agent_ids": [aid]}).raise_for_status()
admin.post("/api/users", json={"username": "gast", "password": "Gast-Passwort1", "role": "viewer"}).raise_for_status()
check(admin.post("/api/users", json={"username": "kurz", "password": "123", "role": "viewer"}).status_code == 400, "Zu kurzes Passwort abgelehnt")
anna = httpx.Client(base_url=S, timeout=60)
anna.post("/api/login", json={"username": "anna", "password": "Anna-Passwort1"}).raise_for_status()
gast = httpx.Client(base_url=S, timeout=60)
gast.post("/api/login", json={"username": "gast", "password": "Gast-Passwort1"}).raise_for_status()

check([j["id"] for j in anna.get("/api/jobs").json()] == [job["id"]], "Anna sieht nur den Job ihres Rechners")
check([a["id"] for a in anna.get("/api/agents").json()] == [aid], "Anna sieht nur ihren Agent")
check(all(r["agent_id"] == aid for r in anna.get("/api/runs").json()), "Anna sieht nur Läufe ihres Rechners")
check(len(anna.get("/api/dashboard").json()["health"]) == 1, "Dashboard von Anna eingeschränkt")
check(len(gast.get("/api/jobs").json()) == 2, "Gast (ohne Einschränkung) sieht alle Jobs")
for cl, who in ((anna, "Anna"), (gast, "Gast")):
    check(cl.post(f"/api/jobs/{job['id']}/run").status_code == 403, f"{who} darf kein Backup starten")
    check(cl.get("/api/targets").status_code == 403, f"{who} sieht keine Ziele")
    check(cl.get("/api/settings").status_code == 403, f"{who} sieht keine Einstellungen")
    check(cl.post("/api/users", json={"username": "x", "password": "xxxxxxxxxxxx"}).status_code == 403, f"{who} darf keine Benutzer anlegen")
    check(cl.delete(f"/api/jobs/{job['id']}").status_code == 403, f"{who} darf keinen Job löschen")
    check(cl.post("/api/agent/enroll", json={}).status_code == 403, f"{who}: Enroll ohne Token abgelehnt")
check(gast.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).status_code == 403, "Gast darf keine Versionen laden")
check(anna.post("/api/tasks", json={"kind": "check", "job_id": job["id"]}).status_code == 403, "Anna darf kein restic check")
check(anna.post("/api/tasks", json={"kind": "snapshots", "job_id": job2["id"]}).status_code == 403, "Anna: fremder Job gesperrt")
check(anna.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"], "agent_id": aid2}).status_code == 403,
      "Anna: Zugriff über fremden Agent gesperrt")
check(anna.get(f"/api/runs/{rf['id']}").status_code == 200, "Anna kann Läufe ihres Rechners öffnen")

snaps = anna.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).json()["run_id"]
sr = wait(snaps)
check(sr["status"] == "success" and len(sr["result"]) == 2, "Anna lädt Versionen")
rr = anna.post("/api/tasks", json={"kind": "restore", "job_id": job["id"], "params": {
    "snapshot": sr["result"][0]["id"], "paths": ["/tmp/src/docs/hello.txt"], "types": ["file"],
    "snap_paths": ["/tmp/src"], "target_dir": "/tmp/restore-v14"}}).json()["run_id"]
rr = wait(rr)
restored = subprocess.run(["find", "/tmp/restore-v14", "-name", "hello.txt"], capture_output=True, text=True).stdout
check(rr["status"] == "success" and "hello.txt" in restored, "Anna stellt eine Datei wieder her")

# letzten Admin schützen
uid_admin = admin.get("/api/me").json()["id"]
check(admin.put(f"/api/users/{uid_admin}", json={"role": "viewer"}).status_code == 400, "Letzter Admin kann sich nicht herabstufen")
check(admin.delete(f"/api/users/{uid_admin}").status_code == 400, "Admin kann sich nicht selbst löschen")
# Rechte entziehen wirkt sofort
users = admin.get("/api/users").json()["users"]
anna_id = [u for u in users if u["username"] == "anna"][0]["id"]
admin.put(f"/api/users/{anna_id}", json={"role": "viewer", "agent_ids": [aid]})
check(anna.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).status_code == 403, "Herabgestufte Anna sofort ohne Restore-Recht")

print("Home Assistant")
check(httpx.get(S + "/api/ha/status").status_code == 401, "Ohne Token: 401")
check(httpx.get(S + "/api/ha/status", headers={"Authorization": "Bearer falsch"}).status_code == 401, "Falscher Token: 401")
t = admin.post("/api/api-tokens", json={"name": "Home Assistant"}).json()
ha = httpx.get(S + "/api/ha/status", headers={"Authorization": "Bearer " + t["token"]})
check(ha.status_code == 200, "Mit Token: 200")
hj = ha.json()
check(hj["summary"]["state"] in ("ok", "warnung", "fehler"), f"Gesamtstatus {hj['summary']['state']}")
check(any(a["name"] == "fremder-pc" for a in hj["agents"].values()), f"Agents als Sensoren: {list(hj['agents'])}")
check(hj["summary"]["last_backup"] and "+01:00" in hj["summary"]["last_backup"], f"Zeitstempel mit Zeitzone {hj['summary']['last_backup']}")
check(admin.get("/api/api-tokens").json()[0]["last_used"], "Token-Nutzung protokolliert")
check(anna.get("/api/ha/preview").status_code == 403, "HA-Vorschau nur für Admins")
admin.delete(f"/api/api-tokens/{t['id']}")
check(httpx.get(S + "/api/ha/status", headers={"Authorization": "Bearer " + t["token"]}).status_code == 401, "Widerrufener Token: 401")

agent.terminate()
print("\nERGEBNIS:", "ALLES OK" if not fails else f"{len(fails)} Fehler: {fails}")
raise SystemExit(1 if fails else 0)
