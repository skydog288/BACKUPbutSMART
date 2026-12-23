"""Test: Verhalten bei Neustarts, Umbenennungen, Sonderzeichen und eingeschränkten Rechten.
Startet einen eigenen Server (Port 8091) mit Daten in einem temporären Ordner.
Voraussetzung: Pakete aus server/requirements.txt + httpx, restic und rsync im PATH,
Agent-Binary in server/downloads (oder BBS_TEST_AGENT=/pfad/zum/agent)."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.environ.get("BBS_TEST_AGENT") or os.path.join(HERE, "..", "server", "downloads", "bbs-agent-linux-amd64")
PORT = int(os.environ.get("BBS_TEST_PORT", "8091"))
S = f"http://127.0.0.1:{PORT}"
T = tempfile.mkdtemp(prefix="bbs-robust-")
DB = f"{T}/srv/backupbutsmart.db"
fails = []
procs = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg, flush=True)
    if not cond:
        fails.append(msg)


def sql(q, a=()):
    con = sqlite3.connect(DB, timeout=10)
    cur = con.execute(q, a)
    rows = cur.fetchall()
    con.commit()
    con.close()
    return rows


def server():
    env = {**os.environ, "BBS_DATA_DIR": f"{T}/srv", "BBS_ADMIN_PASSWORD": "Test12345678"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], env=env,
                         cwd=os.path.join(HERE, "..", "server"), stdout=open(f"{T}/server.log", "a"), stderr=subprocess.STDOUT)
    procs.append(p)
    for _ in range(100):
        try:
            httpx.get(S + "/healthz")
            return p
        except httpx.HTTPError:
            time.sleep(0.1)
    raise SystemExit("Server startet nicht: " + open(f"{T}/server.log").read())


def agent():
    p = subprocess.Popen([AGENT, "run", "-config", f"{T}/agent.json"], env=AENV,
                         stdout=open(f"{T}/agent.log", "a"), stderr=subprocess.STDOUT)
    procs.append(p)
    return p


def login(user, pw):
    cl = httpx.Client(base_url=S, timeout=60)
    cl.post("/api/login", json={"username": user, "password": pw}).raise_for_status()
    return cl


def run(rid):
    return c.get(f"/api/runs/{rid}").json()


def wait(rid, t=60, until=lambda r: r["status"] not in ("queued", "running")):
    end = time.time() + t
    while time.time() < end:
        r = run(rid)
        if until(r):
            return r
        time.sleep(0.2)
    return run(rid)


def task(cl, kind, job, **params):
    r = cl.post("/api/tasks", json={"kind": kind, "job_id": job["id"], "params": params})
    return (r.status_code, r.json()["run_id"]) if r.status_code == 200 else (r.status_code, None)


def backup(job):
    return wait(c.post(f"/api/jobs/{job['id']}/run").json()["run_id"])


def new_job(name, target, paths, **options):
    return c.post("/api/jobs", json={"name": name, "agent_id": aid, "target_id": target, "paths": paths, "excludes": "",
                                     "schedule": "", "retention": {"last": 5}, "options": options}).json()


AENV = {**os.environ, "BBS_DATA_DIR": f"{T}/agent", "BBS_DOCKER_SOCKET": f"{T}/kein-docker.sock"}
os.makedirs(f"{T}/src/sub")
open(f"{T}/src/normal.txt", "w").write("normal")
open(f"{T}/src/Foto [2024].jpg", "w").write("klammern")
open(f"{T}/src/sub/a.txt", "w").write("a")
try:
    server()
    c = login("admin", "Test12345678")
    tok = c.post("/api/enroll-tokens", json={}).json()["token"]
    subprocess.run([AGENT, "enroll", "-server", S, "-token", tok, "-config", f"{T}/agent.json"], check=True,
                   capture_output=True, env=AENV)
    ap = agent()
    aid = c.get("/api/agents").json()[0]["id"]
    tid = c.post("/api/targets", json={"name": "restic", "type": "local",
                                       "config": {"path": f"{T}/repo", "repo_password": "geheim"}}).json()["id"]
    trs = c.post("/api/targets", json={"name": "rsync", "type": "rsync", "config": {"path": f"{T}/rs"}}).json()["id"]

    print("Sonderzeichen in Dateinamen")
    job = new_job("Daten", tid, f"{T}/src")
    check(backup(job)["status"] == "success", "Backup erfolgreich")
    snap = wait(task(c, "snapshots", job)[1])["result"][0]
    r = wait(task(c, "restore", job, snapshot=snap["id"], paths=[f"{T}/src/Foto [2024].jpg"], types=["file"],
                  target_dir=f"{T}/out")[1])
    check(os.path.exists(f"{T}/out{T}/src/Foto [2024].jpg"), f"Datei mit [Klammern] wiederhergestellt ({r['status']})")
    check(not os.path.exists(f"{T}/out{T}/src/normal.txt"), "Nur die ausgewählte Datei")
    v = wait(c.post("/api/tasks", json={"kind": "verify", "job_id": job["id"]}).json()["run_id"])
    check(v["status"] == "success", f"Wiederherstellungstest mit [Klammern] im Namen ({v['status']})")

    print("Umbenennen")
    jrs = new_job("Kopie", trs, f"{T}/src")
    check(backup(jrs)["status"] == "success", "rsync-Backup erfolgreich")
    c.patch(f"/api/agents/{aid}", json={"name": "neuer-name"})
    check(len(wait(task(c, "snapshots", job)[1])["result"]) == 1, "restic: alte Versionen nach Umbenennen des Agents sichtbar")
    check(len(wait(task(c, "snapshots", jrs)[1])["result"]) == 1, "rsync: alte Versionen nach Umbenennen des Agents sichtbar")
    full = {k: jrs[k] for k in ("agent_id", "target_id", "paths", "excludes", "retention", "options")}
    c.put(f"/api/jobs/{jrs['id']}", json={**full, "name": "Neuer Jobname", "schedule": ""}).raise_for_status()
    check(len(wait(task(c, "snapshots", jrs)[1])["result"]) == 1, "rsync: alte Versionen nach Umbenennen des Jobs sichtbar")

    print("Befehle vorher/nachher")
    hook = new_job("Hook", tid, f"{T}/src", pre_cmd="sleep 30", post_cmd=f"touch {T}/nachher")
    rid = c.post(f"/api/jobs/{hook['id']}/run").json()["run_id"]
    wait(rid, until=lambda r: "pre_cmd" in (r["log"] or ""))
    # Während ein Backup läuft: Status-Befehl darf keine Aufträge wegnehmen, Docker-Liste muss trotzdem kommen
    dl = c.post(f"/api/agents/{aid}/docker").json()["run_id"]
    check(wait(dl, 8)["status"] == "failed", "Docker-Liste wird auch während eines Backups beantwortet")
    c.post(f"/api/runs/{rid}/cancel")
    check(wait(rid)["status"] == "cancelled", "Backup abgebrochen")
    check(os.path.exists(f"{T}/nachher"), "Befehl nachher läuft auch nach einem Abbruch")

    print("Agent-Neustart während eines Backups")
    slow = new_job("Langsam", tid, f"{T}/src", pre_cmd="sleep 40")
    rid = c.post(f"/api/jobs/{slow['id']}/run").json()["run_id"]
    wait(rid, until=lambda r: r["status"] == "running")
    subprocess.run([AGENT, "status", "-config", f"{T}/agent.json"], env=AENV, capture_output=True)
    check(run(rid)["status"] == "running", "bbs-agent status stört das laufende Backup nicht")
    ap.kill(); ap.wait()
    q = c.post(f"/api/jobs/{job['id']}/run").json()["run_id"]
    subprocess.run([AGENT, "status", "-config", f"{T}/agent.json"], env=AENV, capture_output=True)
    check(run(q)["status"] == "queued", "bbs-agent status nimmt keine wartenden Aufträge weg")
    sql("UPDATE runs SET started=started-120 WHERE id=?", (rid,))
    ap = agent()
    r = wait(rid, 8)
    check(r["status"] == "failed", f"Verwaister Lauf wird beendet statt ewig zu laufen ({r['status']})")
    check(wait(q)["status"] == "success", "Wartender Auftrag läuft nach dem Neustart")
    check(c.post(f"/api/jobs/{slow['id']}/run").status_code == 200, "Job lässt sich wieder starten")

    print("Agent war länger weg (z. B. Laptop im Ruhezustand)")
    rid = c.get("/api/runs", params={"job_id": slow["id"]}).json()[0]["id"]
    wait(rid, until=lambda r: r["status"] == "running")
    ap.send_signal(19)  # SIGSTOP
    time.sleep(1)
    subprocess.run([sys.executable, "-c", "import sys,time; from app import db,scheduler; scheduler._started=0; "
                    "db.x('UPDATE agents SET last_seen=?',(time.time()-3000,)); scheduler.tick()"], check=True,
                   cwd=os.path.join(HERE, "..", "server"), env={**os.environ, "BBS_DATA_DIR": f"{T}/srv"}, capture_output=True)
    check(run(rid)["status"] == "failed", "Lauf nach 15 Min. ohne Lebenszeichen als fehlgeschlagen markiert")
    ap.send_signal(18)  # SIGCONT
    r = wait(rid, 45, until=lambda r: r["status"] in ("success", "cancelled"))
    check(r["status"] == "success", f"Backup läuft nach dem Aufwachen zu Ende statt abgebrochen zu werden ({r['status']})")

    print("Eingeschränkte Benutzer")
    c.post("/api/users", json={"username": "anna", "password": "Anna-Passwort1", "role": "restore", "agent_ids": [aid]})
    anna = login("anna", "Anna-Passwort1")
    subprocess.run(["restic", "-r", f"{T}/repo", "backup", "--host", "fremd", "/etc/hostname"], check=True, capture_output=True,
                   env={**os.environ, "RESTIC_PASSWORD": "geheim"})
    fremd = json.loads(subprocess.run(["restic", "-r", f"{T}/repo", "snapshots", "--host", "fremd", "--json"], capture_output=True,
                                      env={**os.environ, "RESTIC_PASSWORD": "geheim"}).stdout)[0]["id"]
    for s, what in (("latest", "latest"), (fremd, "fremde Version")):
        code, _ = task(anna, "ls", job, snapshot=s, path="/")
        check(code in (400, 403), f"Version eines anderen Rechners gesperrt: {what} ({code})")
    code, rr = task(anna, "ls", job, snapshot=f"--password-command=touch {T}/eingeschleust", path="/")
    if rr:
        wait(rr, 15)
    check(code == 400 and not os.path.exists(f"{T}/eingeschleust"), f"Kein Einschleusen von restic-Optionen ({code})")
    s = wait(task(anna, "snapshots", job)[1])["result"][0]["id"]
    code, rr = task(anna, "ls", job, snapshot=s, path=f"{T}/src")
    check(code == 200 and wait(rr)["status"] == "success", "Eigene Versionen weiterhin durchsuchbar")
    check(task(anna, "restore", job, snapshot=s, target_dir="--rsync-path=x")[0] == 400, "Zielordner muss absolut sein")
    check(all("pre_cmd" not in x["options"] for x in anna.get("/api/jobs").json()), "Befehle vorher/nachher nur für Admins sichtbar")

    print("Einstellungen und Verlauf")
    for bad in ({"history_days": "abc"}, {"history_days": -1}, {"poll_interval": "x"}, {"poll_interval": 0}):
        check(c.put("/api/settings", json=bad).status_code == 400, f"Ungültige Einstellung abgelehnt: {bad}")
    c.put("/api/settings", json={"history_days": 90, "poll_interval": 20}).raise_for_status()
    n = sql("SELECT COUNT(*) FROM runs WHERE job_id=? AND kind='backup' AND status='success'", (jrs["id"],))[0][0]
    sql("UPDATE runs SET created=created-400*86400 WHERE job_id=?", (jrs["id"],))
    subprocess.run([sys.executable, "-c", "from app import scheduler; scheduler.tick()"], check=True, capture_output=True,
                   cwd=os.path.join(HERE, "..", "server"), env={**os.environ, "BBS_DATA_DIR": f"{T}/srv"})
    left = sql("SELECT COUNT(*) FROM runs WHERE job_id=? AND kind='backup' AND status='success'", (jrs["id"],))[0][0]
    check(n >= 1 and left == 1, "Letzter erfolgreicher Lauf bleibt trotz Verlaufs-Bereinigung erhalten")
finally:
    for p in procs:
        p.kill()
    if fails:
        print(f"Logs: {T}")
    else:
        shutil.rmtree(T, ignore_errors=True)
print("\nERGEBNIS:", "ALLES OK" if not fails else f"{len(fails)} Fehler")
sys.exit(1 if fails else 0)
