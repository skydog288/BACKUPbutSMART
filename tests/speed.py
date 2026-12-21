import httpx, time, subprocess
c = httpx.Client(base_url="http://127.0.0.1:8080", timeout=60)
c.post("/api/login", json={"username": "admin", "password": "Test12345678"})
c.put("/api/settings", json={"poll_interval": 20})  # realistischer Standardwert
agent = subprocess.Popen([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"), "run", "-config", "/tmp/agenttest/agent.json"], stdout=open("/tmp/agent.log", "a"), stderr=subprocess.STDOUT)
time.sleep(3)
def task(body, url="/api/tasks"):
    t0 = time.time(); rid = c.post(url, json=body).json()["run_id"]
    while True:
        r = c.get(f"/api/runs/{rid}").json()
        if r["status"] not in ("queued", "running"): return r, time.time() - t0
        time.sleep(0.2)
aid = c.get("/api/agents").json()[0]["id"]
r, dt = task({"path": ""}, f"/api/agents/{aid}/browse"); print(f"browse /: {dt:.2f}s, {len(r['result']['entries'])} Einträge, vorab {len(r['result']['children'])} Unterordner")
r, dt = task({"path": "/tmp/src"}, f"/api/agents/{aid}/browse"); print(f"browse /tmp/src: {dt:.2f}s {[e['name'] for e in r['result']['entries']]}")
job = [j for j in c.get("/api/jobs").json() if j["target_type"] == "local"][0]
snaps = task({"kind": "snapshots", "job_id": job["id"]})[0]["result"]
snap = sorted(snaps, key=lambda s: s["time"])[-1]["id"]
for p in ["/", "/tmp", "/tmp/src", "/tmp/src/docs", "/tmp/src/docs/sub"]:
    r, dt = task({"kind": "ls", "job_id": job["id"], "params": {"snapshot": snap, "path": p}})
    print(f"ls {p}: {dt:.2f}s, Einträge {len(r['result']['entries'])}, vorab {list(r['result']['children'].keys())}")
# Während eines laufenden Backups
j2 = dict(job); j2["options"] = {**job["options"], "bwlimit_kb": 1500}
c.put(f"/api/jobs/{job['id']}", json=j2)
subprocess.run("head -c 60M /dev/urandom > /tmp/src/huge.bin", shell=True)
rid = c.post(f"/api/jobs/{job['id']}/run").json()["run_id"]; time.sleep(4)
print("Backup läuft:", c.get(f"/api/runs/{rid}").json()["status"])
r, dt = task({"kind": "ls", "job_id": job["id"], "params": {"snapshot": snap, "path": "/tmp/src/docs"}}); print(f"ls während Backup: {dt:.2f}s ({r['status']})")
c.post(f"/api/runs/{rid}/cancel"); import os; os.remove("/tmp/src/huge.bin")
j2["options"]["bwlimit_kb"] = 0; c.put(f"/api/jobs/{job['id']}", json=j2)
time.sleep(3); agent.terminate()
