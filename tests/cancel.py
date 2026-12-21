import httpx,time,subprocess,json
c=httpx.Client(base_url="http://127.0.0.1:8080");c.post("/api/login",json={"username":"admin","password":"Test12345678"})
agent=subprocess.Popen([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"),"run","-config","/tmp/agenttest/agent.json"],stdout=open("/tmp/agent.log","a"),stderr=subprocess.STDOUT)
j=[x for x in c.get("/api/jobs").json() if x["target_type"]=="local"][0]
j["options"]["bwlimit_kb"]=2000; j["paths"]=["/tmp/src"]
c.put(f"/api/jobs/{j['id']}",json=j)
subprocess.run("head -c 100M /dev/urandom > /tmp/src/huge.bin",shell=True)
time.sleep(3)
rid=c.post(f"/api/jobs/{j['id']}/run").json()["run_id"]
time.sleep(8); print(c.get(f"/api/runs/{rid}").json()["stats"]); c.post(f"/api/runs/{rid}/cancel")
for _ in range(60):
    r=c.get(f"/api/runs/{rid}").json()
    if r["status"] not in("queued","running"):break
    time.sleep(1)
print(r["status"]); print(r["log"][-400:])
import os; os.remove("/tmp/src/huge.bin"); agent.terminate()
