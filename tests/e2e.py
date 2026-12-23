import json, os, subprocess, sys, time, hashlib
import httpx

S = "http://127.0.0.1:8080"
c = httpx.Client(base_url=S, timeout=30)
r = c.post("/api/login", json={"username": "admin", "password": "Test12345678"}); r.raise_for_status()

tok = c.post("/api/enroll-tokens", json={}).json()["token"]
cfg = "/tmp/agenttest/agent.json"
os.makedirs("/tmp/agenttest", exist_ok=True)
if os.path.exists(cfg): os.remove(cfg)
out = subprocess.run([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"), "enroll", "-server", S, "-token", tok, "-config", cfg], capture_output=True, text=True)
print(out.stdout, out.stderr)
# Token darf nur einmal funktionieren
out2 = subprocess.run([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"), "enroll", "-server", S, "-token", tok, "-config", "/tmp/agenttest/x.json"], capture_output=True, text=True)
assert out2.returncode != 0, "Token wiederverwendbar!"
c2 = json.load(open(cfg)); c2["data_dir"] = "/tmp/agenttest/data"; json.dump(c2, open(cfg, "w"))
agent = subprocess.Popen([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"), "run", "-config", cfg], stdout=open("/tmp/agent.log", "w"), stderr=subprocess.STDOUT)
c.put("/api/settings", json={"poll_interval": 3})
time.sleep(4)
agents = c.get("/api/agents").json(); print("agents", [(a["name"], a["online"], a["restic_version"]) for a in agents])
aid = agents[0]["id"]

key = open("/tmp/bbskey").read()
targets = {
  "local": {"name": "NAS lokal", "type": "local", "config": {"path": "/tmp/repo-local", "repo_password": "geheim123"}},
  "sftp": {"name": "Offsite SFTP", "type": "sftp", "config": {"host": "127.0.0.1", "port": "2222", "user": "root", "path": "/tmp/repo-sftp", "ssh_key": key, "repo_password": "geheim456"}},
  "rsync_local": {"name": "rsync lokal", "type": "rsync", "config": {"path": "/tmp/rsync-local"}},
  "rsync_ssh": {"name": "rsync SSH", "type": "rsync", "config": {"host": "127.0.0.1", "port": "2222", "user": "root", "path": "/tmp/rsync-remote", "ssh_key": key}},
}
for p in ["/tmp/repo-local", "/tmp/repo-sftp", "/tmp/rsync-local", "/tmp/rsync-remote", "/tmp/restore"]:
    subprocess.run(["rm", "-rf", p])

def wait(rid, t=180):
    for _ in range(t):
        r = c.get(f"/api/runs/{rid}").json()
        if r["status"] not in ("queued", "running"): return r
        time.sleep(1)
    raise SystemExit(f"timeout run {rid}")

ok = True
for k, t in targets.items():
    tid = c.post("/api/targets", json=t).json()["id"]
    # Test
    rr = wait(c.post(f"/api/targets/{tid}/test", json={"agent_id": aid}).json()["run_id"])
    print(f"[{k}] test: {rr['status']}")
    job = c.post("/api/jobs", json={"name": f"Test {k}", "agent_id": aid, "target_id": tid, "paths": "/tmp/src", "excludes": "*.tmp",
        "schedule": "0 22 * * *", "retention": {"last": 2}, "options": {}}).json()
    res = []
    for i in range(3):
        if i == 1:
            open("/tmp/src/docs/hello.txt", "a").write(f"Änderung {time.time()}\n")
        time.sleep(1.1)
        r = wait(c.post(f"/api/jobs/{job['id']}/run").json()["run_id"])
        res.append(r)
        print(f"[{k}] backup {i}: {r['status']} added={r['stats'].get('data_added')} total={r['stats'].get('total_bytes_processed')}")
        if r["status"] not in ("success",):
            print(r["log"][-2000:]); ok = False
    # snapshots
    sr = wait(c.post("/api/tasks", json={"kind": "snapshots", "job_id": job["id"]}).json()["run_id"])
    snaps = sr["result"]; print(f"[{k}] snapshots: {len(snaps)} (erwartet 2 nach Aufbewahrung)")
    if len(snaps) != 2: ok = False
    snaps.sort(key=lambda s: s["time"])
    latest = snaps[-1]
    lr = wait(c.post("/api/tasks", json={"kind": "ls", "job_id": job["id"], "params": {"snapshot": latest["id"], "path": "/tmp/src/docs"}}).json()["run_id"])
    names = sorted(e["name"] for e in lr["result"]["entries"]); print(f"[{k}] ls docs: {names}")
    if names != ["hello.txt", "sub"]: ok = False; print(lr["log"])
    # restore einzelner Datei in anderen Ordner
    dst = f"/tmp/restore/{k}"
    rr = wait(c.post("/api/tasks", json={"kind": "restore", "job_id": job["id"], "params": {"snapshot": latest["id"], "paths": ["/tmp/src/docs/hello.txt"], "types": ["file"], "snap_paths": latest["paths"], "target_dir": dst}}).json()["run_id"])
    f = dst + "/tmp/src/docs/hello.txt"
    same = os.path.exists(f) and open(f).read() == open("/tmp/src/docs/hello.txt").read()
    print(f"[{k}] restore: {rr['status']} identisch={same}")
    if not same: ok = False; print(rr["log"][-1500:])
    # restore komplett
    rr = wait(c.post("/api/tasks", json={"kind": "restore", "job_id": job["id"], "params": {"snapshot": latest["id"], "paths": [], "snap_paths": latest["paths"], "target_dir": dst + "-full"}}).json()["run_id"])
    h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    full_ok = os.path.exists(dst + "-full/tmp/src/big.bin") and h(dst + "-full/tmp/src/big.bin") == h("/tmp/src/big.bin") and not os.path.exists(dst + "-full/tmp/src/x.tmp")
    print(f"[{k}] restore komplett: {rr['status']} ok={full_ok}")
    if not full_ok: ok = False; print(rr["log"][-1500:])

# Abbruch testen
subprocess.run("head -c 300M /dev/urandom > /tmp/src/huge.bin", shell=True)
jobs = c.get("/api/jobs").json()
j = [x for x in jobs if x["target_type"] == "local"][0]
rid = c.post(f"/api/jobs/{j['id']}/run").json()["run_id"]
time.sleep(4); c.post(f"/api/runs/{rid}/cancel")
r = wait(rid); print("cancel:", r["status"])
os.remove("/tmp/src/huge.bin")
d = c.get("/api/dashboard").json(); print("dashboard runs24", d["runs24"], "added24", d["added24"])
print("Benachrichtigung/Jobs next_run:", [x["next_run"] for x in jobs][:2])
agent.terminate()
print("ALLES OK" if ok else "FEHLER")
sys.exit(0 if ok else 1)
