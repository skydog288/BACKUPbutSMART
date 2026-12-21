import httpx, time, subprocess, json, os, hashlib
B = __import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64")
c = httpx.Client(base_url="http://127.0.0.1:8080", timeout=60)
c.post("/api/login", json={"username": "admin", "password": "Test12345678"})
# Ersatzrechner registrieren
tok = c.post("/api/enroll-tokens", json={}).json()["token"]
cfg2 = "/tmp/agent2/agent.json"; os.makedirs("/tmp/agent2", exist_ok=True)
if os.path.exists(cfg2): os.remove(cfg2)
subprocess.run([B, "enroll", "-server", "http://127.0.0.1:8080", "-token", tok, "-config", cfg2], check=True, capture_output=True)
d = json.load(open(cfg2)); d["data_dir"] = "/tmp/agent2/data"; json.dump(d, open(cfg2, "w"))
a2 = subprocess.Popen([B, "run", "-config", cfg2], stdout=open("/tmp/agent2.log", "w"), stderr=subprocess.STDOUT)
time.sleep(2)
agents = {a["name"]: a for a in c.get("/api/agents").json()}
print({n: a["online"] for n, a in agents.items()})
old, new = agents["vm"], [a for n, a in agents.items() if n != "vm"][0]
c.patch(f"/api/agents/{old['id']}", json={"enabled": False})  # "Gerät verloren"
def task(body):
    rid = c.post("/api/tasks", json=body).json()["run_id"]
    for _ in range(300):
        r = c.get(f"/api/runs/{rid}").json()
        if r["status"] not in ("queued", "running"): return r
        time.sleep(0.3)
h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
for job in c.get("/api/jobs").json():
    snaps = task({"kind": "snapshots", "job_id": job["id"], "agent_id": new["id"]})
    s = sorted(snaps["result"], key=lambda x: x["time"])[-1]
    ls = task({"kind": "ls", "job_id": job["id"], "agent_id": new["id"], "params": {"snapshot": s["id"], "path": "/tmp/src"}})
    dst = f"/tmp/export/{job['id']}"; subprocess.run(["rm", "-rf", dst])
    rr = task({"kind": "restore", "job_id": job["id"], "agent_id": new["id"], "params": {"snapshot": s["id"], "paths": [], "snap_paths": s["paths"], "target_dir": dst}})
    ok = h(dst + "/tmp/src/big.bin") == h("/tmp/src/big.bin")
    print(f"{job['name']:<18} über {new['name']}: {len(snaps['result'])} Versionen, ls={[e['name'] for e in ls['result']['entries']]}, Export {rr['status']}, identisch={ok}, ausgeführt von Agent {rr['agent_name']}")
c.patch(f"/api/agents/{old['id']}", json={"enabled": True})
a2.terminate()
