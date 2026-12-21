import httpx, time, subprocess, hashlib, os
B = __import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64")
c = httpx.Client(base_url="http://127.0.0.1:8080", timeout=120)
c.post("/api/login", json={"username": "admin", "password": "Test12345678"})
subprocess.run("rm -rf /srv/restic-test", shell=True)
r = c.post("/api/restserver-setups", json={"name": "REST Test", "host": "127.0.0.1", "port": 8099, "path": "/srv/restic-test", "user": "backup"}).json()
print("Ziel angelegt:", r["url"], "| Befehl:", r["script"][:60], "…")
print("Docker-Variante:\n" + r["docker"])
# Fehlerfälle
print("ungültiger Pfad:", c.post("/api/restserver-setups", json={"name": "x", "host": "h", "path": "/a b; rm -rf"}).status_code)
print("falscher Token:", c.get("/install-restserver.sh?token=nope").status_code)
agent = subprocess.Popen([B, "run", "-config", "/tmp/agenttest/agent.json"], stdout=open("/tmp/agent.log", "a"), stderr=subprocess.STDOUT)
time.sleep(2)
c.patch("/api/agents/1", json={"enabled": True})
def wait(rid):
    for _ in range(400):
        x = c.get(f"/api/runs/{rid}").json()
        if x["status"] not in ("queued", "running"): return x
        time.sleep(0.5)
x = wait(c.post(f"/api/restserver-setups/{r['token']}/agent-install", json={"agent_id": 1}).json()["run_id"])
print("Installation über Agent:", x["status"]); print("   " + "\n   ".join(x["log"].strip().splitlines()[-6:]))
print("ohne Login:", subprocess.run("curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8099/", shell=True, capture_output=True, text=True).stdout)
tid = r["target_id"]
t = wait(c.post(f"/api/targets/{tid}/test", json={"agent_id": 1}).json()["run_id"])
print("Ziel testen:", t["status"])
job = c.post("/api/jobs", json={"name": "Test REST", "agent_id": 1, "target_id": tid, "paths": "/tmp/src", "excludes": "", "schedule": "", "retention": {"last": 3}, "options": {}}).json()
for i in range(2):
    b = wait(c.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
    print(f"Backup {i}: {b['status']} neu={b['stats'].get('data_added')}")
snaps = wait(c.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).json()["run_id"])["result"]
s = snaps[-1]
rr = wait(c.post("/api/tasks", json={"kind": "restore", "job_id": job["id"], "params": {"snapshot": s["id"], "paths": [], "snap_paths": s["paths"], "target_dir": "/tmp/restore-rest"}}).json()["run_id"])
h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
print("Wiederherstellung:", rr["status"], "identisch:", h("/tmp/restore-rest/tmp/src/big.bin") == h("/tmp/src/big.bin"))
# zweiter Lauf des Skripts = Update, darf nichts kaputt machen
x = wait(c.post(f"/api/restserver-setups/{r['token']}/agent-install", json={"agent_id": 1}).json()["run_id"])
print("Erneute Installation (Update):", x["status"], "| htpasswd-Zeilen:", open("/srv/restic-test/.htpasswd").read().count("\n"))
agent.terminate()
