"""Zeitplaner: legt geplante Backups an und räumt hängende Läufe auf."""
import json
import logging
import os
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from croniter import croniter

from . import db, notify

log = logging.getLogger("bbs.scheduler")
TZ = ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
AGENT_STALE = 15 * 60  # laufender Job ohne Lebenszeichen -> fehlgeschlagen
_started = time.time()
_online = set()
_last_stale_check = 0.0
VERIFY_INTERVALS = {"off": None, "weekly": 7, "monthly": 30}


def enqueue(kind, agent_id, job_id=None, target_id=None, params=None, trigger="manual"):
    if kind not in ("snapshots", "ls", "browse", "docker_ls"):
        db.bump()
    return db.x(
        "INSERT INTO runs(job_id, agent_id, target_id, kind, trigger, status, params, created) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (job_id, agent_id, target_id, kind, trigger, "queued", json.dumps(params or {}), db.now()))


def next_run(schedule: str, base: float) -> float | None:
    if not schedule:
        return None
    try:
        it = croniter(schedule, datetime.fromtimestamp(base, TZ))
        return it.get_next(datetime).timestamp()
    except Exception:
        return None


def tick():
    now = db.now()
    for job in db.q("SELECT j.* FROM jobs j JOIN agents a ON a.id=j.agent_id "
                    "WHERE j.enabled=1 AND a.enabled=1 AND j.schedule IS NOT NULL AND j.schedule != ''"):
        base = job["last_scheduled"] or job["created"]
        nxt = next_run(job["schedule"], base)
        if nxt is None or nxt > now:
            continue
        db.x("UPDATE jobs SET last_scheduled=? WHERE id=?", (now, job["id"]))
        busy = db.q1("SELECT id FROM runs WHERE job_id=? AND kind='backup' AND status IN ('queued','running')",
                     (job["id"],))
        if busy:
            log.info("Job %s läuft noch, geplanter Lauf übersprungen", job["name"])
            continue
        enqueue("backup", job["agent_id"], job["id"], job["target_id"], trigger="schedule")
        log.info("Geplanter Lauf für Job %s angelegt", job["name"])

    # War der Server selbst aus, konnten sich die Agents nicht melden: Zeit erst ab Serverstart zählen
    def seen(ts):
        return max(ts or 0, _started)

    # hängende Läufe abräumen (params.lost: meldet sich der Agent doch noch, läuft der Auftrag weiter)
    for r in db.q("SELECT r.*, a.last_seen FROM runs r JOIN agents a ON a.id=r.agent_id WHERE r.status='running'"):
        if seen(r["last_seen"]) < now - AGENT_STALE:
            db.x("UPDATE runs SET status='failed', finished=?, log=COALESCE(log,'') || ?, "
                 "params=json_set(COALESCE(params,'{}'),'$.lost',1) WHERE id=?",
                 (now, "\n[server] Agent meldet sich nicht mehr – Lauf als fehlgeschlagen markiert.\n", r["id"]))
            db.bump()
            notify.run_finished(db.q1("SELECT * FROM runs WHERE id=?", (r["id"],)))

    # Hilfsaufgaben, die nie zurückgemeldet wurden (z. B. Agent neu gestartet)
    db.x("UPDATE runs SET status='failed', finished=?, log=log || ? WHERE kind IN ('snapshots','ls','browse','docker_ls') "
         "AND status='running' AND started < ?", (now, "\n[server] Keine Antwort vom Agent.\n", now - 600))

    # alte Hilfsläufe (snapshots/ls) nach 1 Tag, Verlauf nach Einstellung löschen
    db.x("DELETE FROM runs WHERE kind IN ('snapshots','ls','browse','docker_ls') AND created < ?", (now - 86400,))
    keep_days = int(db.get_setting("history_days", 90) or 90)
    # Der letzte Lauf und der letzte erfolgreiche Lauf jeder Art bleiben: Ampel, Überfällig-Warnung und
    # Fälligkeit des Wiederherstellungstests hängen daran.
    db.x("DELETE FROM runs WHERE created < ? AND status NOT IN ('queued','running') "
         "AND id NOT IN (SELECT MAX(id) FROM runs WHERE status NOT IN ('queued','running') GROUP BY job_id, kind) "
         "AND id NOT IN (SELECT MAX(id) FROM runs WHERE status IN ('success','warning') GROUP BY job_id, kind)",
         (now - keep_days * 86400,))

    # Server-Sicherung nach Zeitplan
    sb = db.get_setting("selfbackup", {}) or {}
    if sb.get("enabled") and sb.get("agent_id") and sb.get("target_id") and sb.get("schedule"):
        nxt = next_run(sb["schedule"], sb.get("last_scheduled") or now)
        if nxt is not None and nxt <= now:
            sb["last_scheduled"] = now
            db.set_setting("selfbackup", sb)
            if not db.q1("SELECT id FROM runs WHERE kind='selfbackup' AND status IN ('queued','running')"):
                enqueue("selfbackup", sb["agent_id"], None, sb["target_id"], {"keep": sb.get("keep", 30)}, trigger="schedule")
                log.info("Geplante Server-Sicherung angelegt")

    # überfällige Backups melden (alle 5 Minuten prüfen)
    global _last_stale_check
    if now - _last_stale_check > 300:
        _last_stale_check = now
        stale_check(now)

    # Online/Offline-Wechsel an die WebUI melden
    global _online
    online = {a["id"] for a in db.q("SELECT id FROM agents WHERE last_seen>?", (now - 120,))}
    if online != _online:
        _online = online
        db.bump()

    # Offline-Warnung (einmal pro Ausfall)
    cfg = db.get_setting("notify", {}) or {}
    if cfg.get("agent_offline", True) and cfg.get("url"):
        warned = db.get_setting("offline_warned", []) or []
        for a in db.q("SELECT * FROM agents WHERE enabled=1"):
            off = seen(a["last_seen"]) < now - 3600
            if off and a["id"] not in warned:
                notify.send("BACKUPbutSMART", f"🔌 Agent **{a['name']}** ist seit über einer Stunde offline.")
                warned.append(a["id"])
            elif not off and a["id"] in warned:
                warned.remove(a["id"])
        db.set_setting("offline_warned", warned)


def verify_params(job):
    return {"read_data_percent": 2, "files": 10, "max_mb": 1024}


def maybe_schedule_verify(run):
    """Nach einem erfolgreichen geplanten Backup ggf. den fälligen Wiederherstellungstest anstoßen."""
    if not run or run.get("kind") != "backup" or run.get("trigger") != "schedule" or run.get("status") not in ("success", "warning"):
        return None
    job = db.q1("SELECT j.*, t.type ttype, a.version aversion FROM jobs j JOIN targets t ON t.id=j.target_id "
                "JOIN agents a ON a.id=j.agent_id WHERE j.id=?", (run.get("job_id"),))
    if not job or job["ttype"] == "rsync":
        return None
    days = VERIFY_INTERVALS.get((json.loads(job["options"] or "{}") or {}).get("verify", "monthly"))
    if not days:
        return None
    last = db.q1("SELECT created FROM runs WHERE job_id=? AND kind='verify' AND status!='cancelled' ORDER BY id DESC LIMIT 1",
                 (job["id"],))
    if last and last["created"] > db.now() - days * 86400 + 3600:
        return None
    rid = enqueue("verify", job["agent_id"], job["id"], job["target_id"], verify_params(job), trigger="schedule")
    log.info("Wiederherstellungstest für Job %s angelegt", job["name"])
    return rid


def _ago(sec):
    sec = int(sec)
    if sec < 7200:
        return f"{sec // 60} Minuten"
    if sec < 172800:
        return f"{sec // 3600} Stunden"
    return f"{sec // 86400} Tagen"


def stale_check(now):
    """Meldet einmal, wenn ein geplanter Job (oder die Server-Sicherung) überfällig ist."""
    from . import insights  # hier importieren (insights importiert scheduler)
    cfg = db.get_setting("notify", {}) or {}
    if not cfg.get("url") or cfg.get("stale", True) is False:
        return
    notified = db.get_setting("stale_notified", {}) or {}
    before = dict(notified)
    for job in db.q("SELECT j.*, a.name agent_name, a.last_seen FROM jobs j JOIN agents a ON a.id=j.agent_id "
                    "WHERE j.enabled=1 AND a.enabled=1 AND j.schedule IS NOT NULL AND j.schedule != ''"):
        lim = insights.stale_after(job["schedule"])
        if not lim:
            continue
        ok = db.q1("SELECT finished FROM runs WHERE job_id=? AND kind='backup' AND status IN ('success','warning') "
                   "ORDER BY id DESC LIMIT 1", (job["id"],))
        ref = ok["finished"] if ok else job["created"]
        key = f"job-{job['id']}"
        if now - ref > lim:
            if notified.get(key) != ref:
                off = (job["last_seen"] or 0) < now - 600
                notify.send("BACKUPbutSMART", (
                    f"⏰ **Backup überfällig:** `{job['name']}` auf **{job['agent_name']}** – "
                    + (f"letzte erfolgreiche Sicherung vor {_ago(now - ref)}." if ok else "noch keine erfolgreiche Sicherung.")
                    + (" Der Agent ist offline." if off else "")), {"job_id": job["id"], "status": "stale"})
                notified[key] = ref
        else:
            notified.pop(key, None)
    sb = db.get_setting("selfbackup", {}) or {}
    lim = insights.stale_after(sb.get("schedule")) if sb.get("enabled") else None
    if lim:
        ok = db.q1("SELECT finished FROM runs WHERE kind='selfbackup' AND status IN ('success','warning') ORDER BY id DESC LIMIT 1")
        ref = ok["finished"] if ok else (sb.get("saved") or now)
        if now - ref > lim:
            if notified.get("selfbackup") != ref:
                notify.send("BACKUPbutSMART", f"⏰ **Server-Sicherung überfällig** – letzte erfolgreiche vor {_ago(now - ref)}."
                            if ok else "⏰ **Server-Sicherung** ist eingerichtet, hat aber noch nie geklappt.")
                notified["selfbackup"] = ref
        else:
            notified.pop("selfbackup", None)
    if notified != before:
        db.set_setting("stale_notified", notified)


def _loop():
    while True:
        try:
            tick()
        except Exception as e:  # noqa
            log.exception("Scheduler-Fehler: %s", e)
        time.sleep(20)


def start():
    t = threading.Thread(target=_loop, daemon=True, name="scheduler")
    t.start()
