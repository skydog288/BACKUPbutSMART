"""Auswertungen für Dashboard und Home Assistant: Ampel, Speicherverlauf, Dedup, Laufzeiten."""
import json
import time
from datetime import datetime

from croniter import croniter

from . import db
from .scheduler import TZ

ONLINE_SECONDS = 120
OFFLINE_ALARM = 3600          # Agent gilt erst nach 1 Std. als Problem (rot)
STATS_DAYS = 30

LIGHT_ORDER = {"grey": 0, "green": 1, "yellow": 2, "red": 3}


def _j(v, default=None):
    try:
        return json.loads(v) if v else default
    except Exception:
        return default


def _in(scope, col="agent_id"):
    """SQL-Bedingung für eine Agent-Einschränkung (scope=None → alles)."""
    if scope is None:
        return "1=1", []
    if not scope:
        return "1=0", []
    return f"{col} IN ({','.join('?' * len(scope))})", list(scope)


def cron_interval(schedule):
    """Abstand zwischen zwei geplanten Läufen in Sekunden (None = kein Zeitplan)."""
    if not schedule:
        return None
    try:
        it = croniter(schedule, datetime.now(TZ))
        a = it.get_next(datetime).timestamp()
        b = it.get_next(datetime).timestamp()
        # bei unregelmäßigen Plänen (z. B. werktags) den längsten Abstand der nächsten Läufe nehmen
        gaps = [b - a]
        for _ in range(6):
            c = it.get_next(datetime).timestamp()
            gaps.append(c - b)
            b = c
        return max(gaps)
    except Exception:
        return None


def stale_after(schedule):
    iv = cron_interval(schedule)
    return None if iv is None else 2 * iv + 3600


def job_health(job, now=None):
    """Ampel für einen Job: green | yellow | red | grey, mit Begründung."""
    now = now or db.now()
    last = db.q1("SELECT id,status,started,finished,stats FROM runs WHERE job_id=? AND kind='backup' "
                 "AND status IN ('success','warning','failed') ORDER BY id DESC LIMIT 1", (job["id"],))
    ok = db.q1("SELECT finished FROM runs WHERE job_id=? AND kind='backup' AND status IN ('success','warning') "
               "ORDER BY id DESC LIMIT 1", (job["id"],))
    running = db.q1("SELECT id,status FROM runs WHERE job_id=? AND kind='backup' AND status IN ('queued','running') "
                    "ORDER BY id DESC LIMIT 1", (job["id"],))
    last_ok = ok["finished"] if ok else None
    ver = db.q1("SELECT id, status, finished, stats FROM runs WHERE job_id=? AND kind='verify' "
                "AND status IN ('success','warning','failed') ORDER BY id DESC LIMIT 1", (job["id"],))
    out_verify = None
    if ver:
        vs = _j(ver["stats"], {}) or {}
        out_verify = {"id": ver["id"], "status": ver["status"], "finished": ver["finished"],
                      "files": vs.get("files_tested"), "bytes": vs.get("bytes_tested")}
    out = {"last_verify": out_verify, "id": job["id"], "name": job["name"], "enabled": bool(job["enabled"]),
           "last_status": last["status"] if last else None, "last_run_id": last["id"] if last else None,
           "last_finished": last["finished"] if last else None, "last_success": last_ok,
           "running": bool(running and running["status"] == "running"),
           "active_run_id": running["id"] if running else None}
    if not job["enabled"]:
        out.update(light="grey", reason="pausiert")
    elif not last:
        out.update(light="grey", reason="noch nie gelaufen")
    elif last["status"] == "failed":
        out.update(light="red", reason="letzter Lauf fehlgeschlagen")
    elif out_verify and out_verify["status"] == "failed":
        out.update(light="red", reason="Wiederherstellungstest fehlgeschlagen")
    else:
        lim = stale_after(job["schedule"])
        if lim and (not last_ok or now - last_ok > lim):
            out.update(light="yellow", reason="letzte erfolgreiche Sicherung ist zu alt")
        elif last["status"] == "warning":
            out.update(light="yellow", reason="letzter Lauf mit Warnungen")
        else:
            out.update(light="green", reason="Sicherung in Ordnung")
    return out


def agent_health(scope=None, now=None):
    now = now or db.now()
    cond, args = _in(scope, "id")
    out = []
    for a in db.q(f"SELECT * FROM agents WHERE {cond} ORDER BY name", args):
        jobs = [job_health(jb, now) for jb in db.q("SELECT * FROM jobs WHERE agent_id=? ORDER BY name", (a["id"],))]
        online = (a["last_seen"] or 0) > now - ONLINE_SECONDS
        active = [x for x in jobs if x["enabled"]]
        item = {"id": a["id"], "name": a["name"], "os": a["os"], "online": online, "enabled": bool(a["enabled"]),
                "last_seen": a["last_seen"], "version": a["version"], "jobs": jobs}
        if not a["enabled"]:
            item.update(light="grey", reason="deaktiviert")
        elif active and (a["last_seen"] or 0) < now - OFFLINE_ALARM:
            item.update(light="red", reason="seit über 1 Std. offline")
        elif not active:
            item.update(light="grey", reason="keine aktiven Jobs")
        else:
            worst = max(active, key=lambda x: LIGHT_ORDER[x["light"]])
            if worst["light"] == "green":
                item.update(light="green", reason="Alle Sicherungen in Ordnung" + ("" if online else " (Agent gerade nicht verbunden)"))
            else:
                item.update(light=worst["light"],
                            reason=worst["reason"] if worst["light"] == "green" else f"{worst['name']}: {worst['reason']}")
        last_ok = [x["last_success"] for x in jobs if x["last_success"]]
        item["last_success"] = max(last_ok) if last_ok else None
        out.append(item)
    return out


def target_storage(scope=None, days=90, now=None):
    """Belegter Speicher pro Ziel über die Zeit (aus repo_size, das der Agent nach jedem Backup meldet)."""
    now = now or db.now()
    since = now - days * 86400
    cond, args = _in(scope, "j.agent_id")
    targets = db.q(f"SELECT DISTINCT t.id, t.name, t.type FROM targets t JOIN jobs j ON j.target_id=t.id "
                   f"WHERE {cond} ORDER BY t.name", args)
    out = []
    for t in targets:
        rows = db.q("SELECT finished, stats FROM runs WHERE target_id=? AND kind='backup' "
                    "AND status IN ('success','warning') AND finished>? ORDER BY finished", (t["id"], since))
        per_day = {}
        for r in rows:
            s = _j(r["stats"], {}) or {}
            if s.get("repo_size") is None:
                continue
            day = time.strftime("%Y-%m-%d", time.localtime(r["finished"]))
            per_day[day] = {"t": r["finished"], "size": s["repo_size"]}
        series = [per_day[d] for d in sorted(per_day)]
        # logische Größe = Summe der letzten Version jedes Jobs auf diesem Ziel
        logical = 0
        jobs_n = 0
        for jb in db.q("SELECT id FROM jobs WHERE target_id=?", (t["id"],)):
            r = db.q1("SELECT stats FROM runs WHERE job_id=? AND kind='backup' AND status IN ('success','warning') "
                      "ORDER BY id DESC LIMIT 1", (jb["id"],))
            if r:
                logical += (_j(r["stats"], {}) or {}).get("total_bytes_processed") or 0
                jobs_n += 1
        size = series[-1]["size"] if series else None
        first = series[0]["size"] if series else None
        out.append({"id": t["id"], "name": t["name"], "type": t["type"], "size": size,
                    "growth": (size - first) if (size is not None and first is not None and len(series) > 1) else None,
                    "logical": logical, "jobs": jobs_n, "series": series})
    return out


def dedup_summary(scope=None, days=STATS_DAYS, now=None):
    """Wie viel restic/rsync durch „nur Änderungen + Deduplizierung“ gespart hat."""
    now = now or db.now()
    cond, args = _in(scope)
    processed = added = n = 0
    for r in db.q(f"SELECT stats FROM runs WHERE kind='backup' AND status IN ('success','warning') "
                  f"AND finished>? AND {cond}", [now - days * 86400] + args):
        s = _j(r["stats"], {}) or {}
        if s.get("total_bytes_processed") is None:
            continue
        processed += s.get("total_bytes_processed") or 0
        added += s.get("data_added") or 0
        n += 1
    saved = max(0, processed - added)
    return {"days": days, "runs": n, "processed": processed, "added": added, "saved": saved,
            "saved_pct": (saved / processed) if processed else None}


def job_stats(scope=None, days=STATS_DAYS, now=None):
    """Erfolgsquote und Laufzeiten pro Job."""
    now = now or db.now()
    cond, args = _in(scope, "j.agent_id")
    out = []
    for jb in db.q(f"SELECT j.id, j.name, j.enabled, a.name agent_name FROM jobs j LEFT JOIN agents a "
                   f"ON a.id=j.agent_id WHERE {cond} ORDER BY j.name", args):
        rows = db.q("SELECT id, status, started, finished, stats FROM runs WHERE job_id=? AND kind='backup' "
                    "AND status IN ('success','warning','failed') AND finished>? ORDER BY id",
                    (jb["id"], now - days * 86400))
        cnt = {"success": 0, "warning": 0, "failed": 0}
        durs = []
        for r in rows:
            cnt[r["status"]] += 1
            if r["started"] and r["finished"] and r["status"] != "failed":
                durs.append({"id": r["id"], "t": r["finished"], "d": round(r["finished"] - r["started"], 1),
                             "added": (_j(r["stats"], {}) or {}).get("data_added")})
        total = sum(cnt.values())
        ds = [x["d"] for x in durs]
        ver = db.q1("SELECT id, status, finished, stats FROM runs WHERE job_id=? AND kind='verify' "
                    "AND status IN ('success','warning','failed') ORDER BY id DESC LIMIT 1", (jb["id"],))
        vinfo = None
        if ver:
            vs = _j(ver["stats"], {}) or {}
            vinfo = {"id": ver["id"], "status": ver["status"], "finished": ver["finished"], "files": vs.get("files_tested")}
        out.append({"verify": vinfo, "id": jb["id"], "name": jb["name"], "agent_name": jb["agent_name"], "enabled": bool(jb["enabled"]),
                    "runs": total, **cnt,
                    "rate": ((cnt["success"] + cnt["warning"]) / total) if total else None,
                    "avg_duration": (sum(ds) / len(ds)) if ds else None,
                    "max_duration": max(ds) if ds else None,
                    "last_duration": ds[-1] if ds else None,
                    "durations": durs[-20:]})
    return out
