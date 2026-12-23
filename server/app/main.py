"""BACKUPbutSMART – Management-Server."""
import asyncio
import json
import logging
import os
import re
import time

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from croniter import croniter
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import db, insights, notify, scheduler, security, selfbackup

BASE = os.path.dirname(__file__)


def _read_file(name, default=""):
    """VERSION/CHANGELOG.md liegen im Repo-Wurzelordner, im Docker-Image unter /app."""
    for d in (os.path.dirname(BASE), os.path.dirname(os.path.dirname(BASE))):
        p = os.path.join(d, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return f.read()
    return default


VERSION = _read_file("VERSION", "0.0.0").strip()
# Letzte Version, in der sich der Agent geändert hat. Ältere Agents gelten als „Update verfügbar“.
# Bei reinen Server-Updates hier NICHT erhöhen, sonst werden alle Agents unnötig als veraltet markiert.
AGENT_CURRENT = "1.1.2"
DOWNLOADS = os.environ.get("BBS_DOWNLOADS", os.path.join(os.path.dirname(BASE), "downloads"))
ONLINE_SECONDS = 120

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bbs")


class QuietAccessLog(logging.Filter):
    """Blendet Routine-Anfragen (Agent-Abfragen, Fortschritt, Healthcheck, Live-Updates und reine
    Lese-Abfragen der WebUI) im Access-Log aus – Aktionen (POST/PUT/PATCH/DELETE) und Fehler bleiben.
    BBS_ACCESS_LOG=full zeigt alles, =errors nur noch Fehler (Status >= 400)."""
    QUIET = ("/api/agent/poll", "/api/agent/runs/", "/healthz", "/api/events", "/static/", "/favicon")
    mode = os.environ.get("BBS_ACCESS_LOG", "quiet").lower()

    def filter(self, record):
        if self.mode == "full":
            return True
        try:
            method, path, status = str(record.args[1]), str(record.args[2]), int(record.args[4])
        except Exception:
            return True
        if status >= 400:
            return True
        if self.mode == "errors":
            return False
        if method in ("GET", "HEAD"):
            return path == "/"  # Seitenaufruf der WebUI bleibt sichtbar, Abfragen nicht
        return not path.startswith(self.QUIET)


logging.getLogger("uvicorn.access").addFilter(QuietAccessLog())

app = FastAPI(title="BACKUPbutSMART", version=VERSION, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=security.session_secret(), session_cookie="bbs_session",
                   max_age=12 * 3600, same_site="strict",
                   https_only=os.environ.get("BBS_COOKIE_SECURE", "0") == "1")
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")


class BumpOnChange:
    """Reine ASGI-Middleware: jede erfolgreiche ändernde Aktion der WebUI zählt als Änderung (Live-Update)."""
    SKIP = ("/api/agent/", "/api/login", "/api/logout", "/api/tasks")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH", "DELETE") \
                or not scope["path"].startswith("/api/") or scope["path"].startswith(self.SKIP):
            return await self.app(scope, receive, send)
        status = {}

        async def _send(msg):
            if msg["type"] == "http.response.start":
                status["code"] = msg["status"]
            await send(msg)

        await self.app(scope, receive, _send)
        if status.get("code", 500) < 400:
            db.bump()


app.add_middleware(BumpOnChange)

SECRET_FIELDS = {"repo_password", "ssh_key", "smb_password", "rest_password", "s3_secret_key"}
TARGET_TYPES = {"local", "sftp", "rest", "rsync", "s3"}
MIN_AGENT = {}   # z. B. {"s3": "1.1.0"} – Zieltypen, die einen neueren Agent brauchen
MIN_AGENT_KIND = {"storagebox": "1.1.0"}  # z. B. {"docker": "1.1.0"} – Auftragsarten, die einen neueren Agent brauchen
KINDS_TASK = {"snapshots", "ls", "restore", "check", "unlock", "verify"}
KINDS_RESTORE_ROLE = {"snapshots", "ls", "restore"}   # darf die Rolle „Wiederherstellen“
# standen bis 1.1.1 als Beispiel in den Compose-Dateien und sind damit öffentlich bekannt
EXAMPLE_PASSWORDS = ("BitteAendern!2026", "BitteSofortAendern!")
ROLES = {"admin": "Administrator", "restore": "Wiederherstellen", "viewer": "Nur lesen"}


# ---------------------------------------------------------------- Start
@app.on_event("startup")
def startup():
    db.conn()
    if not db.q1("SELECT id FROM users"):
        user = os.environ.get("BBS_ADMIN_USER", "admin")
        env_pw = os.environ.get("BBS_ADMIN_PASSWORD")
        pw = env_pw or security.new_token(9)
        db.x("INSERT INTO users(username,pw_hash,created) VALUES(?,?,?)",
             (user, security.hash_password(pw), db.now()))
        log.warning("=" * 60)
        if env_pw:
            log.warning("Erster Start: Benutzer '%s' mit Passwort aus BBS_ADMIN_PASSWORD angelegt.", user)
        else:
            log.warning("Erster Start: Benutzer '%s' mit Passwort '%s' angelegt.", user, pw)
        log.warning("Bitte nach dem Login unter Einstellungen ändern!")
        log.warning("=" * 60)
    for u in db.q("SELECT username,pw_hash FROM users"):
        if any(security.verify_password(p, u["pw_hash"]) for p in EXAMPLE_PASSWORDS):
            log.warning("SICHERHEIT: Benutzer '%s' verwendet noch das öffentlich bekannte Beispiel-Passwort. "
                        "Bitte unter Einstellungen ändern!", u["username"])
    scheduler.start()


# ---------------------------------------------------------------- Helfer
def j(v, default=None):
    if v is None:
        return default
    try:
        return json.loads(v)
    except Exception:
        return default


def _sess_ver(pw_hash):
    """Kennung der Sitzung, die sich mit jedem neuen Passwort ändert."""
    return security.token_hash("sv:" + (pw_hash or ""))[:16]


def require_user(request: Request):
    uid = request.session.get("uid")
    if not uid:
        raise HTTPException(401, "Nicht angemeldet")
    u = db.q1("SELECT id, username, role, agent_ids, pw_hash FROM users WHERE id=?", (uid,))
    if not u or request.session.get("sv") != _sess_ver(u.pop("pw_hash")):
        # Benutzer gelöscht oder Passwort geändert → alte Sitzungen gelten nicht mehr
        request.session.clear()
        raise HTTPException(401, "Nicht angemeldet")
    u["role"] = u["role"] if u["role"] in ROLES else "viewer"
    ids = j(u.pop("agent_ids"), None)
    # scope: None = alle Agents, sonst Liste der erlaubten Agent-IDs (Admins sehen immer alles)
    u["scope"] = None if u["role"] == "admin" or ids is None else [int(x) for x in ids]
    return u


def require_admin(u=Depends(require_user)):
    if u["role"] != "admin":
        raise HTTPException(403, "Dafür sind Administrator-Rechte nötig.")
    return u


def allowed(u, agent_id):
    return u["scope"] is None or (agent_id is not None and int(agent_id) in u["scope"])


def require_allowed(u, agent_id):
    if not allowed(u, agent_id):
        raise HTTPException(403, "Kein Zugriff auf diesen Rechner.")


def scope_sql(u, col):
    return insights._in(u["scope"], col)


def require_agent(request: Request):
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Token fehlt")
    a = db.q1("SELECT * FROM agents WHERE token_hash=?", (security.token_hash(auth[7:].strip()),))
    if not a:
        raise HTTPException(401, "Unbekannter Agent")
    if not a["enabled"]:
        raise HTTPException(403, "Agent deaktiviert")
    if (a["last_seen"] or 0) < db.now() - ONLINE_SECONDS:
        db.bump()  # Agent kommt (wieder) online
    db.x("UPDATE agents SET last_seen=?, ip=? WHERE id=?",
         (db.now(), request.client.host if request.client else None, a["id"]))
    return a


def public_url(request: Request):
    url = (db.get_setting("public_url") or "").strip().rstrip("/")
    if url:
        return url
    return str(request.base_url).rstrip("/")


def agent_out(a):
    a = dict(a)
    a.pop("token_hash", None)
    a["outdated"] = bool(a.get("version")) and _ver(a.get("version")) < _ver(AGENT_CURRENT)
    a["online"] = (a.get("last_seen") or 0) > db.now() - ONLINE_SECONDS
    return a


def target_out(t, reveal=False):
    cfg = j(t["config"], {})
    out = dict(t)
    for k in SECRET_FIELDS:
        if k in cfg:
            if reveal:
                cfg[k] = security.decrypt(cfg[k])
            else:
                cfg[k + "_set"] = bool(cfg[k])
                cfg[k] = ""
    out["config"] = cfg
    return out


def job_out(jb, u=None):
    jb = dict(jb)
    for k in ("paths", "excludes"):
        jb[k] = j(jb[k], [])
    jb["retention"] = j(jb["retention"], {})
    jb["options"] = j(jb["options"], {})
    if u and u["role"] != "admin":  # Befehle können Passwörter enthalten
        for k in ("pre_cmd", "post_cmd"):
            jb["options"].pop(k, None)
    jb["next_run"] = scheduler.next_run(jb["schedule"], max(db.now(), jb["last_scheduled"] or 0)) \
        if jb["enabled"] and jb["schedule"] else None
    last = db.q1("SELECT id,status,finished,stats FROM runs WHERE job_id=? AND kind='backup' "
                 "AND status NOT IN ('queued','running') ORDER BY id DESC LIMIT 1", (jb["id"],))
    if last:
        last["stats"] = j(last["stats"], {})
    jb["last_run"] = last
    active = db.q1("SELECT id,status FROM runs WHERE job_id=? AND kind='backup' AND status IN ('queued','running') "
                   "ORDER BY id DESC LIMIT 1", (jb["id"],))
    jb["active_run"] = active
    return jb


def run_out(r, with_log=False):
    r = dict(r)
    for k in ("params", "result", "stats"):
        r[k] = j(r.get(k), {} if k != "result" else None)
    if not with_log:
        r.pop("log", None)
    return r


def clean_list(v):
    if isinstance(v, str):
        v = v.splitlines()
    return [s.strip() for s in (v or []) if s and s.strip()]


# ---------------------------------------------------------------- Seiten
@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(os.path.join(BASE, "static", "index.html"))


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": VERSION}


# ---------------------------------------------------------------- Login
_fails = {}
_dummy = []


def _dummy_hash():
    if not _dummy:
        _dummy.append(security.hash_password(security.new_token(12)))
    return _dummy[0]


@app.post("/api/login")
def login(request: Request, body: dict = Body(...)):
    ip = request.client.host if request.client else "?"
    name = str(body.get("username", ""))[:100]
    now = time.time()
    # Sperre pro Adresse (5 Fehlversuche) und zusätzlich pro Benutzername (10 Fehlversuche),
    # damit auch wechselnde oder vorgetäuschte Absender-Adressen nicht weiterraten können.
    keys = [("ip", ip, 5), ("user", name.lower(), 10)]
    for k, v, limit in keys:
        cnt, ts = _fails.get((k, v), (0, 0))
        if cnt >= limit and now - ts < 300:
            raise HTTPException(429, "Zu viele Fehlversuche – bitte 5 Minuten warten.")
    u = db.q1("SELECT * FROM users WHERE username=?", (name,))
    pw = str(body.get("password", ""))
    # Auch bei unbekanntem Benutzer ein Passwort prüfen: gleiche Antwortzeit, verrät keine Benutzernamen
    ok = security.verify_password(pw, u["pw_hash"] if u else _dummy_hash())
    if not u or not ok:
        if len(_fails) > 10000:
            _fails.clear()
        for k, v, _ in keys:
            cnt, ts = _fails.get((k, v), (0, 0))
            _fails[(k, v)] = ((cnt if now - ts < 300 else 0) + 1, now)
        raise HTTPException(401, "Benutzername oder Passwort falsch")
    for k, v, _ in keys:
        _fails.pop((k, v), None)
    request.session.clear()
    request.session["uid"] = u["id"]
    request.session["sv"] = _sess_ver(u["pw_hash"])
    return {"ok": True, "username": u["username"], "role": u["role"]}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
def me(u=Depends(require_user)):
    return {**u, "role_name": ROLES[u["role"]], "version": VERSION, "agent_current": AGENT_CURRENT}


@app.post("/api/me/password")
def change_pw(request: Request, body: dict = Body(...), u=Depends(require_user)):
    full = db.q1("SELECT * FROM users WHERE id=?", (u["id"],))
    if not security.verify_password(body.get("old", ""), full["pw_hash"]):
        raise HTTPException(400, "Altes Passwort falsch")
    new = body.get("new", "")
    if len(new) < 10:
        raise HTTPException(400, "Neues Passwort muss mindestens 10 Zeichen haben")
    h = security.hash_password(new)
    db.x("UPDATE users SET pw_hash=? WHERE id=?", (h, u["id"]))
    request.session["sv"] = _sess_ver(h)  # diese Sitzung bleibt, alle anderen werden abgemeldet
    return {"ok": True}


# ---------------------------------------------------------------- Dashboard
@app.get("/api/dashboard")
def dashboard(u=Depends(require_user)):
    now = db.now()
    sc = u["scope"]
    ac, aa = scope_sql(u, "id")
    rc, ra = scope_sql(u, "agent_id")
    agents = [agent_out(a) for a in db.q(f"SELECT * FROM agents WHERE {ac}", aa)]
    day = now - 86400
    runs24 = db.q(f"SELECT status, COUNT(*) c FROM runs WHERE kind='backup' AND created>? AND {rc} GROUP BY status",
                  [day] + ra)
    added = 0
    for r in db.q(f"SELECT stats FROM runs WHERE kind='backup' AND status IN ('success','warning') AND finished>? "
                  f"AND {rc}", [day] + ra):
        added += (j(r["stats"], {}) or {}).get("data_added", 0) or 0
    jobs = [job_out(x, u) for x in db.q(f"SELECT * FROM jobs WHERE {rc} ORDER BY name", ra)]
    problems = [x for x in jobs if x["last_run"] and x["last_run"]["status"] == "failed"]
    rrc, rra = scope_sql(u, "r.agent_id")
    recent = [run_out(r) for r in db.q(
        "SELECT r.*, j.name job_name, a.name agent_name FROM runs r LEFT JOIN jobs j ON j.id=r.job_id "
        f"LEFT JOIN agents a ON a.id=r.agent_id WHERE r.kind IN ('backup','restore','check') AND {rrc} "
        "ORDER BY r.id DESC LIMIT 12", rra)]
    # Verlauf der letzten 14 Tage
    hist = []
    for d in range(13, -1, -1):
        start = time.mktime(time.localtime(now - d * 86400)[:3] + (0, 0, 0, 0, 0, -1))
        rows = db.q(f"SELECT status, stats FROM runs WHERE kind='backup' AND created>=? AND created<? AND {rc}",
                    [start, start + 86400] + ra)
        hist.append({
            "day": time.strftime("%d.%m.", time.localtime(start)),
            "success": sum(1 for r in rows if r["status"] == "success"),
            "warning": sum(1 for r in rows if r["status"] == "warning"),
            "failed": sum(1 for r in rows if r["status"] == "failed"),
            "added": sum((j(r["stats"], {}) or {}).get("data_added", 0) or 0 for r in rows),
        })
    return {
        "agents_total": len(agents),
        "agents_online": sum(1 for a in agents if a["online"]),
        "jobs_total": len(jobs),
        "jobs_enabled": sum(1 for x in jobs if x["enabled"]),
        "runs24": {r["status"]: r["c"] for r in runs24},
        "added24": added,
        "problems": problems,
        "recent": recent,
        "history": hist,
        "upcoming": sorted([x for x in jobs if x["next_run"]], key=lambda x: x["next_run"])[:6],
        "health": insights.agent_health(sc, now),
        "storage": insights.target_storage(sc, 90, now),
        "dedup": insights.dedup_summary(sc, 30, now),
        "job_stats": insights.job_stats(sc, 30, now),
        "server_backup": _selfbackup_state() if u["role"] == "admin" else None,
        "outdated_agents": sum(1 for a in agents if a["outdated"]),
        "version": VERSION, "agent_current": AGENT_CURRENT,
    }


# ---------------------------------------------------------------- Live-Updates (Server-Sent Events)
@app.get("/api/events")
async def events(request: Request, u=Depends(require_user)):
    """Meldet der WebUI, wenn sich etwas geändert hat – statt alle paar Sekunden alles abzufragen."""
    async def gen():
        yield "retry: 5000\n\n"
        last, sent, until = None, 0.0, time.time() + 600  # nach 10 Min. neu verbinden lassen
        while time.time() < until and not await request.is_disconnected():
            cur = db.revs()
            if cur != last:
                yield f"data: {json.dumps(cur)}\n\n"
                last, sent = cur, time.time()
            elif time.time() - sent > 20:
                yield ": ping\n\n"  # hält Proxy-Verbindungen offen
                sent = time.time()
            await asyncio.sleep(1)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- Agents
@app.get("/api/agents")
def agents_list(u=Depends(require_user)):
    out = []
    ac, aa = scope_sql(u, "id")
    for a in db.q(f"SELECT * FROM agents WHERE {ac} ORDER BY name", aa):
        a = agent_out(a)
        a["jobs"] = db.q1("SELECT COUNT(*) c FROM jobs WHERE agent_id=?", (a["id"],))["c"]
        out.append(a)
    return out


@app.patch("/api/agents/{aid}")
def agents_update(aid: int, body: dict = Body(...), u=Depends(require_admin)):
    if "name" in body and body["name"].strip():
        db.x("UPDATE agents SET name=? WHERE id=?", (body["name"].strip(), aid))
    if "enabled" in body:
        db.x("UPDATE agents SET enabled=? WHERE id=?", (1 if body["enabled"] else 0, aid))
    return agent_out(db.q1("SELECT * FROM agents WHERE id=?", (aid,)))


@app.delete("/api/agents/{aid}")
def agents_delete(aid: int, u=Depends(require_admin)):
    db.x("DELETE FROM agents WHERE id=?", (aid,))
    return {"ok": True}


@app.post("/api/agents/{aid}/browse")
def agents_browse(aid: int, body: dict = Body(default={}), u=Depends(require_admin)):
    """Verzeichnis auf dem Agent auflisten (für die Auswahl der zu sichernden Pfade)."""
    if not db.q1("SELECT id FROM agents WHERE id=?", (aid,)):
        raise HTTPException(404)
    rid = scheduler.enqueue("browse", aid, None, None, {"path": body.get("path", "")})
    return {"run_id": rid}


@app.post("/api/agents/{aid}/docker")
def agents_docker(aid: int, u=Depends(require_admin)):
    """Container und Stacks auf dem Agent auflisten (für die Auswahl im Docker-Job)."""
    if not db.q1("SELECT id FROM agents WHERE id=?", (aid,)):
        raise HTTPException(404)
    check_agent_kind(aid, "docker")
    return {"run_id": scheduler.enqueue("docker_ls", aid, None, None, {})}


@app.get("/api/enroll-tokens")
def tokens_list(request: Request, u=Depends(require_admin)):
    rows = db.q("SELECT * FROM enroll_tokens WHERE used_by IS NULL AND (expires IS NULL OR expires>?) "
                "ORDER BY id DESC", (db.now(),))
    return {"tokens": rows, "server_url": public_url(request)}


@app.post("/api/enroll-tokens")
def tokens_create(body: dict = Body(default={}), u=Depends(require_admin)):
    hours = int(body.get("hours") or 24)
    tok = security.new_token(18)
    db.x("INSERT INTO enroll_tokens(token,note,created,expires) VALUES(?,?,?,?)",
         (tok, body.get("note", ""), db.now(), db.now() + hours * 3600))
    return {"token": tok}


@app.delete("/api/enroll-tokens/{tid}")
def tokens_delete(tid: int, u=Depends(require_admin)):
    db.x("DELETE FROM enroll_tokens WHERE id=?", (tid,))
    return {"ok": True}


# ---------------------------------------------------------------- Ziele
STORAGEBOX_HINT = ("Die Hetzner Storage Box ist weder ein restic REST-Server noch S3 (dort läuft nur WebDAV, daher HTTP 405). "
                   "Bitte Zieltyp „SFTP / SSH“ wählen: Host uXXXXX.your-storagebox.de, Port 23, Benutzer uXXXXX, "
                   "SSH-Schlüssel in der Storage Box hinterlegen – am einfachsten mit dem Assistenten „Hetzner Storage Box“ unter Ziele.")


def _target_cfg(body, existing=None):
    ttype = body.get("type")
    if ttype not in TARGET_TYPES:
        raise HTTPException(400, "Unbekannter Zieltyp")
    old = j(existing["config"], {}) if existing else {}
    cfg_in = body.get("config") or {}
    cfg = {}
    for k, v in cfg_in.items():
        if k.endswith("_set"):
            continue
        if k in SECRET_FIELDS:
            cfg[k] = security.encrypt(v) if v else old.get(k, "")
        else:
            cfg[k] = v.strip() if isinstance(v, str) else v
    if existing and existing["type"] == ttype:
        for k in ("ssh_pubkey", "storagebox"):  # vom Storage-Box-Assistenten, nicht im Formular
            if k in old and k not in cfg:
                cfg[k] = old[k]
    if ttype != "rsync" and not cfg.get("repo_password"):
        raise HTTPException(400, "Ein Repository-Passwort ist Pflicht (verschlüsselt die Backups).")
    if ttype in ("local", "rsync") and not cfg.get("path"):
        raise HTTPException(400, "Pfad fehlt")
    if ttype == "sftp" and not (cfg.get("host") and cfg.get("user") and cfg.get("path")):
        raise HTTPException(400, "Host, Benutzer und Pfad sind Pflicht")
    if ttype == "rest" and not cfg.get("url"):
        raise HTTPException(400, "URL fehlt")
    if ttype in ("rest", "s3") and "your-storagebox.de" in (cfg.get("url") or cfg.get("s3_endpoint") or "").lower():
        raise HTTPException(400, STORAGEBOX_HINT)
    if ttype == "s3":
        cfg["s3_path_style"] = cfg.get("s3_path_style") in (True, "on", "1", "true", 1)
        if not (cfg.get("s3_endpoint") and cfg.get("s3_bucket")):
            raise HTTPException(400, "Endpoint und Bucket sind Pflicht")
        if not re.match(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$", cfg["s3_bucket"]):
            raise HTTPException(400, "Bucket-Name ungültig (3–63 Zeichen, Kleinbuchstaben, Ziffern, Punkt, Bindestrich)")
        if not (cfg.get("s3_access_key") and cfg.get("s3_secret_key")):
            raise HTTPException(400, "Access Key und Secret Key sind Pflicht")
    return cfg


def _ver(v):
    try:
        return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])
    except Exception:
        return ()


def check_agent_kind(agent_id, kind):
    need = MIN_AGENT_KIND.get(kind)
    a = db.q1("SELECT name, version FROM agents WHERE id=?", (agent_id,))
    if need and a and _ver(a["version"]) < _ver(need):
        what = {"verify": "Der Wiederherstellungstest", "selfbackup": "Die Server-Sicherung",
                "docker": "Die Docker-Sicherung",
                "storagebox": "Das automatische Hinterlegen des SSH-Schlüssels"}.get(kind, kind)
        raise HTTPException(400, f"{what} braucht Agent ab Version {need} – „{a['name']}“ hat {a['version'] or 'unbekannt'}. "
                                 "Bitte den Installationsbefehl auf dem Rechner erneut ausführen (Update).")


def check_agent_supports(agent_id, target_id):
    """Klare Meldung statt kryptischem Fehler, wenn ein alter Agent einen neuen Zieltyp bedienen soll."""
    t = db.q1("SELECT type FROM targets WHERE id=?", (target_id,))
    a = db.q1("SELECT name, version FROM agents WHERE id=?", (agent_id,))
    need = MIN_AGENT.get((t or {}).get("type"))
    if need and a and a["version"] and _ver(a["version"]) < _ver(need):
        raise HTTPException(400, f"Agent „{a['name']}“ hat Version {a['version']} – dieses Ziel braucht Agent ab "
                                 f"{need}. Bitte den Installationsbefehl auf dem Rechner erneut ausführen (Update).")


@app.get("/api/targets")
def targets_list(u=Depends(require_admin)):
    out = []
    for t in db.q("SELECT * FROM targets ORDER BY name"):
        t = target_out(t)
        t["jobs"] = db.q1("SELECT COUNT(*) c FROM jobs WHERE target_id=?", (t["id"],))["c"]
        out.append(t)
    return out


@app.post("/api/targets")
def targets_create(body: dict = Body(...), u=Depends(require_admin)):
    if not body.get("name", "").strip():
        raise HTTPException(400, "Name fehlt")
    cfg = _target_cfg(body)
    tid = db.x("INSERT INTO targets(name,type,config,created) VALUES(?,?,?,?)",
               (body["name"].strip(), body["type"], json.dumps(cfg), db.now()))
    return target_out(db.q1("SELECT * FROM targets WHERE id=?", (tid,)))


@app.put("/api/targets/{tid}")
def targets_update(tid: int, body: dict = Body(...), u=Depends(require_admin)):
    t = db.q1("SELECT * FROM targets WHERE id=?", (tid,))
    if not t:
        raise HTTPException(404)
    cfg = _target_cfg(body, t)
    db.x("UPDATE targets SET name=?, type=?, config=? WHERE id=?",
         (body.get("name", t["name"]).strip(), body["type"], json.dumps(cfg), tid))
    return target_out(db.q1("SELECT * FROM targets WHERE id=?", (tid,)))


@app.delete("/api/targets/{tid}")
def targets_delete(tid: int, u=Depends(require_admin)):
    db.x("DELETE FROM targets WHERE id=?", (tid,))
    return {"ok": True}


@app.post("/api/targets/{tid}/test")
def targets_test(tid: int, body: dict = Body(...), u=Depends(require_admin)):
    """Prüft das Ziel über einen Agent (Verbindung + ggf. Repository anlegen)."""
    aid = body.get("agent_id")
    if not db.q1("SELECT id FROM agents WHERE id=?", (aid,)):
        raise HTTPException(400, "Agent wählen")
    check_agent_supports(aid, tid)
    rid = scheduler.enqueue("check", aid, None, tid, {"quick": True})
    return {"run_id": rid}


# ---------------------------------------------------------------- Jobs
def _job_values(body):
    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(400, "Name fehlt")
    if not db.q1("SELECT id FROM agents WHERE id=?", (body.get("agent_id"),)):
        raise HTTPException(400, "Agent wählen")
    if not db.q1("SELECT id FROM targets WHERE id=?", (body.get("target_id"),)):
        raise HTTPException(400, "Ziel wählen")
    paths = clean_list(body.get("paths"))
    opts = body.get("options") or {}
    dk = opts.get("docker")
    if dk is not None:
        groups = [g for g in (dk.get("groups") or []) if isinstance(g, dict) and g.get("name")]
        if not groups:
            raise HTTPException(400, "Mindestens einen Stack oder Container auswählen")
        for g in groups:
            if g.get("mode") not in ("running", "stop", "dump"):
                raise HTTPException(400, f"Unbekannte Sicherungsart für {g.get('name')}")
        t = db.q1("SELECT type FROM targets WHERE id=?", (body.get("target_id"),))
        if t and t["type"] == "rsync":
            raise HTTPException(400, "Docker-Backups brauchen ein restic-Ziel (NAS, SFTP, REST oder S3) – nicht rsync.")
        check_agent_kind(body.get("agent_id"), "docker")
        opts["docker"] = {"groups": [{"name": str(g["name"]), "mode": g["mode"]} for g in groups],
                          "skip_readonly": bool(dk.get("skip_readonly", True)),
                          "include_db_files": bool(dk.get("include_db_files", False)),
                          "max_stop_min": max(5, min(int(dk.get("max_stop_min") or 60), 24 * 60))}
        paths = []
    elif not paths:
        raise HTTPException(400, "Mindestens ein Pfad")
    sched = (body.get("schedule") or "").strip()
    if sched and not croniter_valid(sched):
        raise HTTPException(400, "Zeitplan ist kein gültiger Cron-Ausdruck")
    ret = body.get("retention") or {}
    ret = {k: int(ret.get(k) or 0) for k in ("last", "hourly", "daily", "weekly", "monthly", "yearly")}
    for k in ("bw_start", "bw_end"):
        v = (opts.get(k) or "").strip()
        if v and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
            raise HTTPException(400, "Zeitfenster bitte als HH:MM angeben, z. B. 07:00")
        opts[k] = v
    if opts.get("verify", "monthly") not in scheduler.VERIFY_INTERVALS:
        raise HTTPException(400, "Unbekanntes Intervall für den Wiederherstellungstest")
    if bool(opts.get("bw_start")) != bool(opts.get("bw_end")):
        raise HTTPException(400, "Für das Zeitfenster Beginn und Ende angeben (oder beides leer lassen)")
    check_agent_supports(body.get("agent_id"), body.get("target_id"))
    return (name, int(body["agent_id"]), int(body["target_id"]), json.dumps(paths),
            json.dumps(clean_list(body.get("excludes"))), sched or None, json.dumps(ret), json.dumps(opts),
            1 if body.get("enabled", True) else 0)


def croniter_valid(expr):
    from croniter import croniter
    return croniter.is_valid(expr)


@app.get("/api/jobs")
def jobs_list(u=Depends(require_user)):
    jc, ja = scope_sql(u, "j.agent_id")
    return [job_out(x, u) for x in db.q(
        "SELECT j.*, a.name agent_name, a.os agent_os, t.name target_name, t.type target_type FROM jobs j "
        f"LEFT JOIN agents a ON a.id=j.agent_id LEFT JOIN targets t ON t.id=j.target_id WHERE {jc} ORDER BY j.name",
        ja)]


@app.post("/api/jobs")
def jobs_create(body: dict = Body(...), u=Depends(require_admin)):
    v = _job_values(body)
    jid = db.x("INSERT INTO jobs(name,agent_id,target_id,paths,excludes,schedule,retention,options,enabled,"
               "last_scheduled,created,repo_name,repo_host) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,"
               "(SELECT name FROM agents WHERE id=?))", v + (db.now(), db.now(), v[0], v[1]))
    return job_out(db.q1("SELECT * FROM jobs WHERE id=?", (jid,)))


@app.put("/api/jobs/{jid}")
def jobs_update(jid: int, body: dict = Body(...), u=Depends(require_admin)):
    old = db.q1("SELECT agent_id FROM jobs WHERE id=?", (jid,))
    if not old:
        raise HTTPException(404)
    v = _job_values(body)
    db.x("UPDATE jobs SET name=?,agent_id=?,target_id=?,paths=?,excludes=?,schedule=?,retention=?,options=?,"
         "enabled=?, last_scheduled=? WHERE id=?", v + (db.now(), jid))
    if old["agent_id"] != v[1]:  # anderer Rechner = neue Versionsreihe
        db.x("UPDATE jobs SET repo_host=(SELECT name FROM agents WHERE id=?) WHERE id=?", (v[1], jid))
    return job_out(db.q1("SELECT * FROM jobs WHERE id=?", (jid,)))


@app.delete("/api/jobs/{jid}")
def jobs_delete(jid: int, u=Depends(require_admin)):
    db.x("DELETE FROM jobs WHERE id=?", (jid,))
    return {"ok": True}


@app.post("/api/jobs/{jid}/run")
def jobs_run(jid: int, u=Depends(require_admin)):
    jb = db.q1("SELECT * FROM jobs WHERE id=?", (jid,))
    if not jb:
        raise HTTPException(404)
    if db.q1("SELECT id FROM runs WHERE job_id=? AND kind='backup' AND status IN ('queued','running')", (jid,)):
        raise HTTPException(409, "Dieser Job läuft bereits oder wartet.")
    check_agent_supports(jb["agent_id"], jb["target_id"])
    rid = scheduler.enqueue("backup", jb["agent_id"], jid, jb["target_id"], trigger="manual")
    return {"run_id": rid}


# ---------------------------------------------------------------- Läufe / Aufgaben
@app.get("/api/runs")
def runs_list(job_id: int | None = None, agent_id: int | None = None, kind: str | None = None,
              status: str | None = None, limit: int = 100, u=Depends(require_user)):
    sql = ("SELECT r.*, j.name job_name, a.name agent_name, t.name target_name FROM runs r "
           "LEFT JOIN jobs j ON j.id=r.job_id LEFT JOIN agents a ON a.id=r.agent_id "
           "LEFT JOIN targets t ON t.id=r.target_id WHERE 1=1")
    args = []
    if u["scope"] is not None:
        c1, a1 = scope_sql(u, "r.agent_id")
        c2, a2 = scope_sql(u, "j.agent_id")
        sql += f" AND ({c1} OR {c2})"; args += a1 + a2
    if job_id:
        sql += " AND r.job_id=?"; args.append(job_id)
    if agent_id:
        sql += " AND r.agent_id=?"; args.append(agent_id)
    if kind:
        sql += " AND r.kind=?"; args.append(kind)
    else:
        sql += " AND r.kind NOT IN ('snapshots','ls','browse','docker_ls')"
    if status:
        sql += " AND r.status=?"; args.append(status)
    sql += " ORDER BY r.id DESC LIMIT ?"
    args.append(min(limit, 500))
    return [run_out(r) for r in db.q(sql, args)]


@app.get("/api/runs/{rid}")
def runs_get(rid: int, u=Depends(require_user)):
    r = db.q1("SELECT r.*, j.name job_name, a.name agent_name, t.name target_name FROM runs r "
              "LEFT JOIN jobs j ON j.id=r.job_id LEFT JOIN agents a ON a.id=r.agent_id "
              "LEFT JOIN targets t ON t.id=r.target_id WHERE r.id=?", (rid,))
    if not r:
        raise HTTPException(404)
    jb = db.q1("SELECT agent_id FROM jobs WHERE id=?", (r["job_id"],)) if r["job_id"] else None
    if not (allowed(u, r["agent_id"]) or (jb and allowed(u, jb["agent_id"]))):
        raise HTTPException(404)
    return run_out(r, with_log=True)


@app.post("/api/runs/{rid}/cancel")
def runs_cancel(rid: int, u=Depends(require_user)):
    r = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404)
    if u["role"] != "admin" and not (u["role"] == "restore" and r["kind"] == "restore" and allowed(u, r["agent_id"])):
        raise HTTPException(403, "Dafür fehlen die Rechte.")
    if r["status"] == "queued":
        db.x("UPDATE runs SET status='cancelled', finished=? WHERE id=?", (db.now(), rid))
    elif r["status"] == "running":
        db.x("UPDATE runs SET params=json_set(COALESCE(params,'{}'),'$.cancel',1) WHERE id=?", (rid,))
    db.bump()
    return {"ok": True}


SNAP_RE = {"rsync": re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}$")}
SNAP_RE_RESTIC = re.compile(r"^[0-9a-f]{8,64}$")
ABS_PATH_RE = re.compile(r"^(/|[A-Za-z]:[\\/]|\\\\)")


def _check_snapshot(u, jb, params):
    """Nur echte Versions-IDs an restic/rsync weitergeben. Im Repository liegen oft mehrere Rechner – wer nur
    bestimmte Rechner sehen darf, bekommt nur Versionen, die für diesen Job aufgelistet wurden."""
    snap = params.get("snapshot")
    if not snap:
        raise HTTPException(400, "Snapshot fehlt")
    t = db.q1("SELECT type FROM targets WHERE id=?", (jb["target_id"],))
    rx = SNAP_RE.get((t or {}).get("type"), SNAP_RE_RESTIC)
    if not isinstance(snap, str) or not rx.fullmatch(snap):
        raise HTTPException(400, "Ungültige Versions-ID")
    if u["scope"] is None or rx is not SNAP_RE_RESTIC:
        return
    for r in db.q("SELECT result FROM runs WHERE job_id=? AND kind='snapshots' AND status='success' ORDER BY id DESC LIMIT 20",
                  (jb["id"],)):
        if any(s.get("id") == snap for s in j(r["result"], []) or []):
            return
    raise HTTPException(403, "Diese Version gehört nicht zu diesem Job – bitte die Versionsliste neu laden.")


@app.post("/api/tasks")
def tasks_create(body: dict = Body(...), u=Depends(require_user)):
    """Hilfsaufgaben: snapshots, ls, restore, check, unlock – immer bezogen auf einen Job."""
    kind = body.get("kind")
    if kind not in KINDS_TASK:
        raise HTTPException(400, "Unbekannte Aufgabe")
    if u["role"] == "viewer" or (u["role"] == "restore" and kind not in KINDS_RESTORE_ROLE):
        raise HTTPException(403, "Dafür fehlen die Rechte.")
    jb = db.q1("SELECT * FROM jobs WHERE id=?", (body.get("job_id"),))
    if not jb:
        raise HTTPException(400, "Job wählen")
    agent_id = int(body.get("agent_id") or jb["agent_id"])
    require_allowed(u, jb["agent_id"])
    require_allowed(u, agent_id)
    if not db.q1("SELECT id FROM agents WHERE id=?", (agent_id,)):
        raise HTTPException(400, "Agent unbekannt")
    params = body.get("params") or {}
    check_agent_kind(agent_id, kind)
    if kind == "verify":
        t = db.q1("SELECT type FROM targets WHERE id=?", (jb["target_id"],))
        if t and t["type"] == "rsync":
            raise HTTPException(400, "Der Wiederherstellungstest gibt es nur für restic-Ziele – rsync-Kopien sind direkt lesbar.")
        params = scheduler.verify_params(jb)
    if kind in ("ls", "restore"):
        _check_snapshot(u, jb, params)
    if kind == "ls" and not str(params.get("path") or "/").startswith("/"):
        raise HTTPException(400, "Ungültiger Pfad")
    if kind == "restore" and not params.get("in_place"):
        if not params.get("target_dir"):
            raise HTTPException(400, "Zielordner fehlt")
        if not ABS_PATH_RE.match(str(params["target_dir"])):
            raise HTTPException(400, "Zielordner bitte als vollständigen Pfad angeben, z. B. /tmp/restore oder C:\\Restore")
    rid = scheduler.enqueue(kind, agent_id, jb["id"], jb["target_id"], params, trigger="manual")
    return {"run_id": rid}


# ---------------------------------------------------------------- Server-Sicherung, Notfall-Kit, Version
def _selfbackup_state():
    sb = db.get_setting("selfbackup", {}) or {}
    last = db.q1("SELECT id, status, finished, stats FROM runs WHERE kind='selfbackup' AND status NOT IN ('queued','running') "
                 "ORDER BY id DESC LIMIT 1")
    ok = db.q1("SELECT finished FROM runs WHERE kind='selfbackup' AND status IN ('success','warning') ORDER BY id DESC LIMIT 1")
    active = db.q1("SELECT id FROM runs WHERE kind='selfbackup' AND status IN ('queued','running') ORDER BY id DESC LIMIT 1")
    nxt = scheduler.next_run(sb["schedule"], sb.get("last_scheduled") or db.now()) if sb.get("enabled") and sb.get("schedule") else None
    lim = insights.stale_after(sb.get("schedule")) if sb.get("enabled") else None
    last_ok = ok["finished"] if ok else None
    if not sb.get("enabled"):
        state = "off"
    elif last and last["status"] == "failed":
        state = "failed"
    elif lim and db.now() - (last_ok or sb.get("saved") or 0) > lim:
        state = "stale"
    else:
        state = "ok" if last_ok else "pending"
    return {"enabled": bool(sb.get("enabled")), "agent_id": sb.get("agent_id"), "target_id": sb.get("target_id"),
            "schedule": sb.get("schedule", "30 3 * * *"), "keep": sb.get("keep", 30),
            "last_run_id": last["id"] if last else None, "last_status": last["status"] if last else None,
            "last_finished": last["finished"] if last else None, "last_success": last_ok,
            "active_run_id": active["id"] if active else None, "next_run": nxt, "state": state}


@app.get("/api/selfbackup")
def selfbackup_get(u=Depends(require_admin)):
    return _selfbackup_state()


@app.put("/api/selfbackup")
def selfbackup_put(body: dict = Body(...), u=Depends(require_admin)):
    old = db.get_setting("selfbackup", {}) or {}
    enabled = bool(body.get("enabled"))
    cfg = {"enabled": enabled, "agent_id": body.get("agent_id") and int(body["agent_id"]),
           "target_id": body.get("target_id") and int(body["target_id"]),
           "schedule": (body.get("schedule") or "30 3 * * *").strip(), "keep": int(body.get("keep") or 30)}
    if not 1 <= cfg["keep"] <= 365:
        raise HTTPException(400, "Anzahl aufzubewahrender Sicherungen: 1–365")
    if enabled:
        if not croniter.is_valid(cfg["schedule"]):
            raise HTTPException(400, "Zeitplan ungültig (Cron-Format, z. B. 30 3 * * *)")
        a = db.q1("SELECT id FROM agents WHERE id=?", (cfg["agent_id"],))
        t = db.q1("SELECT type FROM targets WHERE id=?", (cfg["target_id"],))
        if not a or not t:
            raise HTTPException(400, "Agent und Ziel wählen")
        if t["type"] == "rsync":
            raise HTTPException(400, "Die Server-Sicherung braucht ein restic-Ziel (NAS, SFTP, REST oder S3) – nicht rsync.")
        check_agent_kind(cfg["agent_id"], "selfbackup")
        check_agent_supports(cfg["agent_id"], cfg["target_id"])
    cfg["last_scheduled"] = old.get("last_scheduled") if old.get("schedule") == cfg["schedule"] and old.get("enabled") else db.now()
    cfg["saved"] = old.get("saved") if old.get("enabled") and enabled else db.now()
    db.set_setting("selfbackup", cfg)
    return _selfbackup_state()


@app.post("/api/selfbackup/run")
def selfbackup_run(u=Depends(require_admin)):
    sb = db.get_setting("selfbackup", {}) or {}
    if not (sb.get("agent_id") and sb.get("target_id")):
        raise HTTPException(400, "Erst Agent und Ziel für die Server-Sicherung speichern")
    check_agent_kind(sb["agent_id"], "selfbackup")
    rid = scheduler.enqueue("selfbackup", sb["agent_id"], None, sb["target_id"], {"keep": sb.get("keep", 30)}, trigger="manual")
    return {"run_id": rid}


@app.get("/api/selfbackup/download")
def selfbackup_download(u=Depends(require_admin)):
    log.warning("Server-Sicherung von %s heruntergeladen", u["username"])
    data = selfbackup.build_archive(VERSION)
    name = time.strftime("backupbutsmart-server-%Y-%m-%d_%H%M.tar.gz")
    return Response(data, media_type="application/gzip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@app.get("/api/agent/selfbackup/{rid}")
def agent_selfbackup(rid: int, agent=Depends(require_agent)):
    r = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
    if not r or r["kind"] != "selfbackup" or r["agent_id"] != agent["id"] or r["status"] != "running":
        raise HTTPException(403, "Kein laufender Auftrag für die Server-Sicherung")
    return Response(selfbackup.build_archive(VERSION), media_type="application/gzip", headers={"Cache-Control": "no-store"})


@app.post("/api/emergency-kit")
def emergency_kit(request: Request, body: dict = Body(...), u=Depends(require_admin)):
    row = db.q1("SELECT pw_hash FROM users WHERE id=?", (u["id"],))
    if not security.verify_password(body.get("password") or "", row["pw_hash"]):
        time.sleep(1)
        raise HTTPException(403, "Passwort falsch")
    log.warning("Notfall-Kit von %s erstellt", u["username"])
    url = (db.get_setting("public_url", "") or "").strip() or str(request.base_url).rstrip("/")
    return HTMLResponse(selfbackup.emergency_kit(url, VERSION, u["username"]), headers={"Cache-Control": "no-store"})


@app.get("/api/changelog")
def changelog(u=Depends(require_user)):
    return PlainTextResponse(_read_file("CHANGELOG.md", ""))


# ---------------------------------------------------------------- Benutzer & Rollen
USER_RE = re.compile(r"^[A-Za-z0-9._@-]{2,64}$")


def user_out(x):
    return {"id": x["id"], "username": x["username"], "role": x["role"] if x["role"] in ROLES else "viewer",
            "agent_ids": j(x.get("agent_ids"), None), "created": x["created"]}


def _agent_ids(v):
    if v is None or v == "all":
        return None
    ids = sorted({int(i) for i in v})
    known = {a["id"] for a in db.q("SELECT id FROM agents")}
    return [i for i in ids if i in known]


def _admins_left(except_id):
    return db.q1("SELECT COUNT(*) c FROM users WHERE role='admin' AND id!=?", (except_id,))["c"]


@app.get("/api/users")
def users_list(u=Depends(require_admin)):
    return {"users": [user_out(x) for x in db.q("SELECT * FROM users ORDER BY username")], "roles": ROLES}


@app.post("/api/users")
def users_create(body: dict = Body(...), u=Depends(require_admin)):
    name = (body.get("username") or "").strip()
    if not USER_RE.match(name):
        raise HTTPException(400, "Benutzername: 2–64 Zeichen, Buchstaben, Ziffern, . _ @ -")
    if db.q1("SELECT id FROM users WHERE username=?", (name,)):
        raise HTTPException(400, "Benutzername ist schon vergeben")
    role = body.get("role", "viewer")
    if role not in ROLES:
        raise HTTPException(400, "Unbekannte Rolle")
    pw = body.get("password") or ""
    if len(pw) < 10:
        raise HTTPException(400, "Passwort muss mindestens 10 Zeichen haben")
    ids = None if role == "admin" else _agent_ids(body.get("agent_ids"))
    uid = db.x("INSERT INTO users(username,pw_hash,created,role,agent_ids) VALUES(?,?,?,?,?)",
               (name, security.hash_password(pw), db.now(), role, None if ids is None else json.dumps(ids)))
    log.info("Benutzer %s (%s) von %s angelegt", name, role, u["username"])
    return user_out(db.q1("SELECT * FROM users WHERE id=?", (uid,)))


@app.put("/api/users/{uid}")
def users_update(uid: int, body: dict = Body(...), u=Depends(require_admin)):
    x = db.q1("SELECT * FROM users WHERE id=?", (uid,))
    if not x:
        raise HTTPException(404)
    role = body.get("role", x["role"])
    if role not in ROLES:
        raise HTTPException(400, "Unbekannte Rolle")
    if x["role"] == "admin" and role != "admin" and not _admins_left(uid):
        raise HTTPException(400, "Es muss mindestens ein Administrator übrig bleiben.")
    ids = None if role == "admin" else _agent_ids(body.get("agent_ids", j(x["agent_ids"], None)))
    db.x("UPDATE users SET role=?, agent_ids=? WHERE id=?",
         (role, None if ids is None else json.dumps(ids), uid))
    pw = body.get("password") or ""
    if pw:
        if len(pw) < 10:
            raise HTTPException(400, "Passwort muss mindestens 10 Zeichen haben")
        db.x("UPDATE users SET pw_hash=? WHERE id=?", (security.hash_password(pw), uid))
    return user_out(db.q1("SELECT * FROM users WHERE id=?", (uid,)))


@app.delete("/api/users/{uid}")
def users_delete(uid: int, u=Depends(require_admin)):
    x = db.q1("SELECT * FROM users WHERE id=?", (uid,))
    if not x:
        raise HTTPException(404)
    if uid == u["id"]:
        raise HTTPException(400, "Du kannst dich nicht selbst löschen.")
    if x["role"] == "admin" and not _admins_left(uid):
        raise HTTPException(400, "Es muss mindestens ein Administrator übrig bleiben.")
    db.x("DELETE FROM users WHERE id=?", (uid,))
    return {"ok": True}


# ---------------------------------------------------------------- API-Tokens & Home Assistant
def require_api_token(request: Request):
    auth = request.headers.get("Authorization", "")
    tok = auth[7:].strip() if auth.startswith("Bearer ") else ""
    if not tok:
        raise HTTPException(401, "API-Token fehlt (Header: Authorization: Bearer …)")
    t = db.q1("SELECT * FROM api_tokens WHERE token_hash=?", (security.token_hash(tok),))
    if not t:
        raise HTTPException(401, "API-Token ungültig")
    db.x("UPDATE api_tokens SET last_used=? WHERE id=?", (db.now(), t["id"]))
    return t


@app.get("/api/api-tokens")
def api_tokens_list(u=Depends(require_admin)):
    return db.q("SELECT id, name, created, last_used FROM api_tokens ORDER BY id")


@app.post("/api/api-tokens")
def api_tokens_create(body: dict = Body(default={}), u=Depends(require_admin)):
    name = (body.get("name") or "Home Assistant").strip()[:60]
    tok = "bbs_" + security.new_token(30)
    tid = db.x("INSERT INTO api_tokens(name, token_hash, created) VALUES(?,?,?)",
               (name, security.token_hash(tok), db.now()))
    return {"id": tid, "name": name, "token": tok}


@app.delete("/api/api-tokens/{tid}")
def api_tokens_delete(tid: int, u=Depends(require_admin)):
    db.x("DELETE FROM api_tokens WHERE id=?", (tid,))
    return {"ok": True}


LIGHT_STATE = {"green": "ok", "yellow": "warnung", "red": "fehler", "grey": "inaktiv"}


def _iso(ts):
    if not ts:
        return None
    from datetime import datetime
    return datetime.fromtimestamp(ts, scheduler.TZ).isoformat(timespec="seconds")


def _slug(name, used):
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower().replace("ä", "ae").replace("ö", "oe")
               .replace("ü", "ue").replace("ß", "ss")).strip("_") or "x"
    base, n = s, 2
    while s in used:
        s = f"{base}_{n}"; n += 1
    used.add(s)
    return s


def ha_status():
    now = db.now()
    health = insights.agent_health(None, now)
    agents, jobs, ua, uj = {}, {}, set(), set()
    for a in health:
        agents[_slug(a["name"], ua)] = {
            "id": a["id"], "name": a["name"], "state": LIGHT_STATE[a["light"]], "light": a["light"],
            "reason": a["reason"], "online": a["online"], "last_success": _iso(a["last_success"])}
        for jb in a["jobs"]:
            jobs[_slug(jb["name"], uj)] = {
                "id": jb["id"], "name": jb["name"], "agent": a["name"], "state": LIGHT_STATE[jb["light"]],
                "light": jb["light"], "reason": jb["reason"], "last_status": jb["last_status"],
                "running": jb["running"], "last_success": _iso(jb["last_success"]),
                "last_run": _iso(jb["last_finished"])}
    active = [x for x in agents.values() if x["light"] != "grey"]
    reds = [x for x in agents.values() if x["light"] == "red"]
    yellows = [x for x in agents.values() if x["light"] == "yellow"]
    day = now - 86400
    failed24 = db.q1("SELECT COUNT(*) c FROM runs WHERE kind='backup' AND status='failed' AND finished>?", (day,))["c"]
    ok24 = db.q1("SELECT COUNT(*) c FROM runs WHERE kind='backup' AND status IN ('success','warning') AND finished>?",
                 (day,))["c"]
    last = db.q1("SELECT MAX(finished) m FROM runs WHERE kind='backup' AND status IN ('success','warning')")["m"]
    return {
        "version": VERSION, "updated": _iso(now),
        "summary": {
            "state": "fehler" if reds else "warnung" if yellows else "ok" if active else "inaktiv",
            "problem": bool(reds),
            "problems": [f"{x['name']}: {x['reason']}" for x in reds + yellows],
            "agents_total": len(agents), "agents_online": sum(1 for x in agents.values() if x["online"]),
            "running": sum(1 for x in jobs.values() if x["running"]),
            "ok_24h": ok24, "failed_24h": failed24, "last_backup": _iso(last),
        },
        "agents": agents, "jobs": jobs,
    }


@app.get("/api/ha/status")
def ha_status_api(t=Depends(require_api_token)):
    """Status für Home Assistant (REST-Sensor) – Zugriff mit API-Token."""
    return ha_status()


@app.get("/api/ha/preview")
def ha_status_preview(u=Depends(require_admin)):
    """Gleiche Daten für die Vorschau in der WebUI (YAML-Generator)."""
    return ha_status()


# ---------------------------------------------------------------- Einstellungen
@app.get("/api/settings")
def settings_get(request: Request, u=Depends(require_admin)):
    return {
        "public_url": db.get_setting("public_url", ""),
        "detected_url": str(request.base_url).rstrip("/"),
        "notify": db.get_setting("notify", {"url": "", "on": "failed", "agent_offline": True}),
        "history_days": db.get_setting("history_days", 90),
        "poll_interval": db.get_setting("poll_interval", 20),
    }


@app.put("/api/settings")
def settings_put(body: dict = Body(...), u=Depends(require_admin)):
    for k, lo, hi, what in (("history_days", 7, 3650, "Verlauf aufbewahren"), ("poll_interval", 3, 300, "Abfrageintervall")):
        if k in body:
            try:
                body[k] = int(body[k])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{what}: bitte eine Zahl angeben")
            if not lo <= body[k] <= hi:
                raise HTTPException(400, f"{what}: erlaubt sind {lo}–{hi}")
    for k in ("public_url", "notify", "history_days", "poll_interval"):
        if k in body:
            db.set_setting(k, body[k])
    return {"ok": True}


@app.post("/api/settings/test-notify")
def settings_test(u=Depends(require_admin)):
    ok = notify.send("BACKUPbutSMART", "🔔 Testnachricht – Benachrichtigungen funktionieren.")
    if not ok:
        raise HTTPException(400, "Senden fehlgeschlagen – URL prüfen")
    return {"ok": True}


@app.get("/api/export")
def export_cfg(u=Depends(require_admin)):
    """Export der Konfiguration (ohne Geheimnisse) – zur Doku."""
    return JSONResponse({
        "agents": [agent_out(a) for a in db.q("SELECT * FROM agents")],
        "targets": [target_out(t) for t in db.q("SELECT * FROM targets")],
        "jobs": [job_out(x) for x in db.q("SELECT * FROM jobs")],
    }, headers={"Content-Disposition": "attachment; filename=backupbutsmart-config.json"})


# ---------------------------------------------------------------- Agent-API
@app.post("/api/agent/enroll")
def agent_enroll(request: Request, body: dict = Body(...)):
    tok = db.q1("SELECT * FROM enroll_tokens WHERE token=? AND used_by IS NULL AND (expires IS NULL OR expires>?)",
                (body.get("token", ""), db.now()))
    if not tok:
        raise HTTPException(403, "Registrierungs-Token ungültig oder abgelaufen")
    agent_token = security.new_token(32)
    hostname = (body.get("hostname") or "unbekannt")[:100]
    name = hostname
    n = 2
    while db.q1("SELECT id FROM agents WHERE name=?", (name,)):
        name = f"{hostname}-{n}"
        n += 1
    aid = db.x("INSERT INTO agents(name,hostname,os,arch,version,token_hash,ip,created,last_seen) "
               "VALUES(?,?,?,?,?,?,?,?,?)",
               (name, hostname, body.get("os"), body.get("arch"), body.get("version"),
                security.token_hash(agent_token), request.client.host if request.client else None,
                db.now(), db.now()))
    db.x("UPDATE enroll_tokens SET used_by=? WHERE id=?", (aid, tok["id"]))
    log.info("Agent %s registriert", name)
    return {"agent_id": aid, "agent_token": agent_token, "name": name}


def in_window(start, end, now=None):
    """True, wenn die aktuelle Uhrzeit im Fenster liegt (auch über Mitternacht, z. B. 22:00–06:00)."""
    from datetime import datetime
    t = (now or datetime.now(scheduler.TZ)).strftime("%H:%M")
    return start <= t < end if start <= end else (t >= start or t < end)


def effective_options(opts):
    """Bandbreitenbegrenzung nur im Zeitfenster anwenden. Liefert (Optionen, Hinweis fürs Log)."""
    opts = dict(opts or {})
    bw, s, e = int(opts.get("bwlimit_kb") or 0), opts.get("bw_start"), opts.get("bw_end")
    if not bw:
        return opts, None
    if s and e:
        if in_window(s, e):
            return opts, f"Bandbreite auf {bw} KB/s begrenzt (Zeitfenster {s}–{e} Uhr)."
        opts["bwlimit_kb"] = 0
        return opts, f"Außerhalb des Zeitfensters {s}–{e} Uhr – volle Bandbreite."
    return opts, f"Bandbreite auf {bw} KB/s begrenzt."


def _payload(r, agent):
    out = {"id": r["id"], "kind": r["kind"], "params": j(r["params"], {}), "agent_name": agent["name"]}
    if "password_enc" in out["params"]:
        out["params"]["password"] = security.decrypt(out["params"].pop("password_enc"))
        db.x("UPDATE runs SET params=json_remove(params,'$.password_enc') WHERE id=?", (r["id"],))
    if r["job_id"]:
        jb = db.q1("SELECT * FROM jobs WHERE id=?", (r["job_id"],))
        if jb:
            opts, note = effective_options(j(jb["options"], {}))
            if note and r["kind"] == "backup":
                db.x("UPDATE runs SET log=COALESCE(log,'') || ? WHERE id=?", (f"[server] {note}\n", r["id"]))
            out["job"] = {"id": jb["id"], "name": jb["repo_name"] or jb["name"], "paths": j(jb["paths"], []),
                          "excludes": j(jb["excludes"], []), "retention": j(jb["retention"], {}),
                          "options": opts,
                          "agent_name": jb["repo_host"] or agent["name"]}
    if r["target_id"]:
        t = db.q1("SELECT * FROM targets WHERE id=?", (r["target_id"],))
        if t:
            tt = target_out(t, reveal=True)
            out["target"] = {"id": t["id"], "name": t["name"], "type": t["type"], **tt["config"]}
    return out


LIGHT_KINDS = ("snapshots", "ls", "browse", "docker_ls")
ORPHAN_GRACE = 60


def _sync_running(agent, busy):
    """Gleicht die laufenden Aufträge mit dem ab, was der Agent wirklich ausführt (`busy`)."""
    for r in db.q("SELECT id, job_id, kind, started FROM runs WHERE agent_id=? AND status='running'", (agent["id"],)):
        if r["id"] in busy or (r["started"] or 0) > db.now() - ORPHAN_GRACE:
            continue
        # z. B. Agent aktualisiert oder Rechner neu gestartet – sonst bliebe der Job für immer „läuft“
        db.x("UPDATE runs SET status='failed', finished=?, log=COALESCE(log,'') || ? WHERE id=?",
             (db.now(), "\n[server] Der Agent führt diesen Auftrag nicht mehr aus (Agent oder Rechner neu gestartet?).\n", r["id"]))
        db.bump()
        notify.run_finished(db.q1("SELECT * FROM runs WHERE id=?", (r["id"],)))
    for rid in busy:
        # Agent war länger weg (Ruhezustand, Netzausfall), arbeitet aber noch daran
        if db.q1("SELECT id FROM runs WHERE id=? AND agent_id=? AND status='failed' AND json_extract(params,'$.lost')=1",
                 (rid, agent["id"])):
            db.x("UPDATE runs SET status='running', finished=NULL, params=json_remove(params,'$.lost'), "
                 "log=COALESCE(log,'') || ? WHERE id=?", ("\n[server] Agent ist wieder da – der Auftrag läuft weiter.\n", rid))
            db.bump()


def _claim(agent, kinds_sql, limit):
    out = []
    if limit <= 0:
        return out
    rows = db.q(f"SELECT * FROM runs WHERE agent_id=? AND status='queued' AND {kinds_sql} ORDER BY id LIMIT ?",
                (agent["id"], limit))
    for r in rows:
        db.x("UPDATE runs SET status='running', started=? WHERE id=? AND status='queued'", (db.now(), r["id"]))
        if r["kind"] not in LIGHT_KINDS:
            db.bump()
        out.append(_payload(r, agent))
    return out


@app.post("/api/agent/poll")
async def agent_poll(request: Request, body: dict = Body(default={}), agent=Depends(require_agent)):
    """Long-Polling: wartet bis zu `wait` Sekunden, bis ein Auftrag oder Abbruch vorliegt."""
    db.x("UPDATE agents SET version=?, restic_version=?, rsync_available=?, docker=?, os=COALESCE(?,os), "
         "arch=COALESCE(?,arch), hostname=COALESCE(?,hostname) WHERE id=?",
         (body.get("version"), body.get("restic_version"), 1 if body.get("rsync") else 0, 1 if body.get("docker") else 0,
          body.get("os"), body.get("arch"), body.get("hostname"), agent["id"]))
    busy = [int(x) for x in body.get("busy", []) if str(x).isdigit()]
    heavy_slots = int(body.get("free_slots", 1))
    light_slots = int(body.get("light_slots", 0))
    legacy = "light_slots" not in body  # alte Agents: ein gemeinsamer Platz
    wait = max(0, min(int(body.get("wait", 0) or 0), 30))
    deadline = time.time() + wait
    light_sql = f"kind IN {LIGHT_KINDS}"
    if body.get("wait") == 0:  # „bbs-agent status“ prüft nur die Verbindung und führt nichts aus
        heavy_slots = light_slots = 0
    elif "busy" in body:
        await asyncio.to_thread(_sync_running, agent, busy)
    while True:
        if wait and await request.is_disconnected():
            return {"runs": [], "cancel": []}  # Agent ist weg – nichts vergeben
        cancel = []
        for rid in busy:
            r = db.q1("SELECT params, status FROM runs WHERE id=?", (rid,))
            if not r or r["status"] != "running" or j(r["params"], {}).get("cancel"):
                cancel.append(rid)
        if legacy:
            runs = _claim(agent, light_sql, heavy_slots)
            runs += _claim(agent, "NOT " + light_sql, heavy_slots - len(runs))
        else:
            runs = _claim(agent, light_sql, light_slots) + _claim(agent, "NOT " + light_sql, heavy_slots)
        if runs or cancel or time.time() >= deadline:
            break
        db.x("UPDATE agents SET last_seen=? WHERE id=?", (db.now(), agent["id"]))
        await asyncio.sleep(0.4)
    return {"runs": runs, "cancel": cancel, "poll_interval": int(db.get_setting("poll_interval", 20) or 20),
            "server_version": VERSION}


@app.post("/api/agent/runs/{rid}")
def agent_run_update(rid: int, body: dict = Body(...), agent=Depends(require_agent)):
    r = db.q1("SELECT * FROM runs WHERE id=? AND agent_id=?", (rid, agent["id"]))
    if not r:
        raise HTTPException(404)
    if body.get("log"):
        txt = str(body["log"])
        cur = r["log"] or ""
        if len(cur) > 2_000_000:  # Log begrenzen
            cur = cur[-1_000_000:]
        db.x("UPDATE runs SET log=? WHERE id=?", (cur + txt, rid))
    if "stats" in body:
        db.x("UPDATE runs SET stats=? WHERE id=?", (json.dumps(body["stats"]), rid))
        if r["kind"] not in LIGHT_KINDS:
            db.bump("live")
    if "result" in body:
        db.x("UPDATE runs SET result=? WHERE id=?", (json.dumps(body["result"]), rid))
    status = body.get("status")
    if status in ("success", "warning", "failed", "cancelled"):
        db.x("UPDATE runs SET status=?, finished=? WHERE id=?", (status, db.now(), rid))
        if r["kind"] not in LIGHT_KINDS:
            db.bump()
        done = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
        notify.run_finished(done)
        scheduler.maybe_schedule_verify(done)
    return {"ok": True}


# ---------------------------------------------------------------- Downloads & Installer
SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


@app.get("/downloads/{name}")
def downloads(name: str):
    if not SAFE.match(name):
        raise HTTPException(404)
    p = os.path.join(DOWNLOADS, name)
    if not os.path.isfile(p):
        raise HTTPException(404, "Datei nicht vorhanden")
    return FileResponse(p, filename=name)


def _installer(name, request, token):
    with open(os.path.join(BASE, "installers", name), encoding="utf-8") as f:
        s = f.read()
    tok = token if (token and SAFE.match(token)) else ""
    return s.replace("__SERVER_URL__", public_url(request)).replace("__ENROLL_TOKEN__", tok)


# ---------------------------------------------------------------- restic REST-Server einrichten
RS_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
RS_USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


@app.post("/api/restserver-setups")
def restserver_setup(request: Request, body: dict = Body(...), u=Depends(require_admin)):
    """Erzeugt Zugangsdaten, legt das passende Ziel an und liefert Installationsbefehle."""
    import bcrypt
    name = (body.get("name") or "").strip()
    host = (body.get("host") or "").strip()
    user = (body.get("user") or "backup").strip()
    path = (body.get("path") or "/srv/restic").strip().rstrip("/") or "/srv/restic"
    try:
        port = int(body.get("port") or 8000)
    except ValueError:
        raise HTTPException(400, "Port ungültig")
    if not name or not host:
        raise HTTPException(400, "Name und Host sind Pflicht")
    if not re.match(r"^[A-Za-z0-9.\-:\[\]]+$", host):
        raise HTTPException(400, "Host ungültig")
    if not RS_USER_RE.match(user):
        raise HTTPException(400, "Benutzername: nur Buchstaben, Ziffern, . _ -")
    if not RS_PATH_RE.match(path) or ".." in path:
        raise HTTPException(400, "Pfad ungültig (absoluter Linux-Pfad ohne Leerzeichen)")
    if not 1 <= port <= 65535:
        raise HTTPException(400, "Port ungültig")
    rest_pw = security.new_token(18)
    repo_pw = security.new_token(24)
    htline = user + ":" + bcrypt.hashpw(rest_pw.encode(), bcrypt.gensalt(10)).decode()
    cfg = {"url": f"http://{host}:{port}/", "rest_user": user, "rest_password": security.encrypt(rest_pw),
           "repo_password": security.encrypt(repo_pw)}
    tid = db.x("INSERT INTO targets(name,type,config,created) VALUES(?,?,?,?)",
               (name, "rest", json.dumps(cfg), db.now()))
    token = security.new_token(18)
    setups = {k: v for k, v in (db.get_setting("rs_setups", {}) or {}).items() if v.get("expires", 0) > db.now()}
    setups[token] = {"htline": htline, "port": port, "path": path, "append": 1 if body.get("append_only") else 0,
                     "target_id": tid, "expires": db.now() + 7 * 86400}
    db.set_setting("rs_setups", setups)
    base = public_url(request)
    script = f'curl -fsSL "{base}/install-restserver.sh?token={token}" | sudo bash'
    opts = "--append-only" if body.get("append_only") else ""
    docker = (f"mkdir -p {path} && echo '{htline}' > {path}/.htpasswd\n"
              f"docker run -d --name restic-rest-server --restart unless-stopped -p {port}:8000 \\\n"
              f"  -v {path}:/data -e OPTIONS=\"{opts}\" restic/rest-server:latest")
    ht_compose = htline.replace("$", "$$")
    compose = ("services:\n"
               "  restic-rest-server:\n"
               "    image: restic/rest-server:latest\n"
               "    container_name: restic-rest-server\n"
               "    restart: unless-stopped\n"
               f"    ports:\n      - \"{port}:8000\"\n"
               f"    volumes:\n      - {path}:/data\n"
               "    environment:\n"
               f"      OPTIONS: \"{opts}\"\n"
               f"      BBS_HTLINE: '{ht_compose}'\n"
               "    entrypoint: [\"/bin/sh\", \"-c\", \"echo \\\"$$BBS_HTLINE\\\" > /data/.htpasswd && exec /entrypoint.sh\"]\n")
    return {"token": token, "target_id": tid, "script": script, "docker": docker, "compose": compose,
            "repo_password": repo_pw, "rest_password": rest_pw, "user": user, "url": cfg["url"]}


def _rs_setup(token):
    setups = db.get_setting("rs_setups", {}) or {}
    st = setups.get(token or "")
    if not st or st.get("expires", 0) < db.now():
        return None
    return st


@app.get("/install-restserver.sh", response_class=PlainTextResponse)
def install_restserver(token: str = ""):
    st = _rs_setup(token)
    if not st:
        raise HTTPException(404, "Einrichtungslink ungültig oder abgelaufen (7 Tage)")
    with open(os.path.join(BASE, "installers", "install-restserver.sh"), encoding="utf-8") as f:
        s = f.read()
    s = (s.replace("__RS_PORT__", str(st["port"])).replace("__RS_PATH__", st["path"])
         .replace("__RS_HTLINE__", st["htline"]).replace("__RS_APPEND__", str(st["append"])))
    return PlainTextResponse(s, media_type="text/x-shellscript")


@app.post("/api/restserver-setups/{token}/agent-install")
def restserver_agent_install(token: str, body: dict = Body(...), u=Depends(require_admin)):
    if not _rs_setup(token):
        raise HTTPException(404, "Einrichtungslink abgelaufen – bitte neu erzeugen")
    a = db.q1("SELECT * FROM agents WHERE id=?", (body.get("agent_id"),))
    if not a:
        raise HTTPException(400, "Agent wählen")
    if a["os"] != "linux":
        raise HTTPException(400, "Die automatische Installation geht nur auf Linux-Agents")
    rid = scheduler.enqueue("install_restserver", a["id"], None, None, {"token": token})
    return {"run_id": rid}


# ---------------------------------------------------------------- Hetzner Storage Box einrichten
SB_USER_RE = re.compile(r"^u\d{3,}(-sub\d+)?$")
SB_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")


def _ssh_keypair(comment):
    """Neues ed25519-Schlüsselpaar im OpenSSH-Format (privat ohne Passphrase, öffentlich als authorized_keys-Zeile)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                           serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
    return priv, f"{pub} {comment}"


@app.post("/api/storagebox-setups")
def storagebox_setup(body: dict = Body(...), u=Depends(require_admin)):
    """Legt ein SFTP-Ziel für eine Hetzner Storage Box an: SSH-Schlüssel und Repository-Passwort werden erzeugt."""
    name = (body.get("name") or "").strip()
    user = (body.get("user") or "").strip().lower()
    path = "/" + (body.get("path") or "/home/backupbutsmart").strip().strip("/")
    if not name:
        raise HTTPException(400, "Name ist Pflicht")
    if not SB_USER_RE.match(user):
        raise HTTPException(400, "Benutzer ungültig – Format uXXXXX oder für Unterkonten uXXXXX-subN (steht in der Hetzner Console bei der Storage Box)")
    if not SB_PATH_RE.match(path) or ".." in path:
        raise HTTPException(400, "Pfad ungültig (z. B. /home/backupbutsmart, ohne Leerzeichen)")
    host = f"{user}.your-storagebox.de"
    priv, pub = _ssh_keypair(f"backupbutsmart-{re.sub(r'[^A-Za-z0-9._-]', '-', name)[:40]}")
    repo_pw = security.new_token(24)
    cfg = {"host": host, "port": "23", "user": user, "path": path, "ssh_key": security.encrypt(priv),
           "ssh_pubkey": pub, "storagebox": True, "repo_password": security.encrypt(repo_pw)}
    tid = db.x("INSERT INTO targets(name,type,config,created) VALUES(?,?,?,?)",
               (name, "sftp", json.dumps(cfg), db.now()))
    cmd = f"echo '{pub}' | ssh -p 23 {user}@{host} install-ssh-key"
    return {"target_id": tid, "host": host, "user": user, "path": path, "pubkey": pub, "command": cmd,
            "repo_password": repo_pw}


@app.post("/api/storagebox-setups/{tid}/agent-install")
def storagebox_agent_install(tid: int, body: dict = Body(...), u=Depends(require_admin)):
    """Hinterlegt den öffentlichen Schlüssel über einen Agent (einmalig mit dem Storage-Box-Passwort) und legt das Repository an."""
    t = db.q1("SELECT * FROM targets WHERE id=? AND type='sftp'", (tid,))
    cfg = j(t["config"], {}) if t else {}
    if not cfg.get("storagebox") or not cfg.get("ssh_pubkey"):
        raise HTTPException(404, "Kein mit dem Assistenten angelegtes Storage-Box-Ziel")
    a = db.q1("SELECT * FROM agents WHERE id=?", (body.get("agent_id"),))
    if not a:
        raise HTTPException(400, "Agent wählen")
    check_agent_kind(a["id"], "storagebox")
    pw = body.get("password") or ""
    if not pw:
        raise HTTPException(400, "Passwort der Storage Box fehlt")
    # Das Passwort liegt nur verschlüsselt im Auftrag und wird bei der Übergabe an den Agent entfernt.
    rid = scheduler.enqueue("storagebox_key", a["id"], None, tid,
                            {"pubkey": cfg["ssh_pubkey"], "password_enc": security.encrypt(pw)})
    return {"run_id": rid}


@app.get("/install.sh", response_class=PlainTextResponse)
def install_sh(request: Request, token: str = ""):
    return PlainTextResponse(_installer("install.sh", request, token), media_type="text/x-shellscript")


@app.get("/install-macos.sh", response_class=PlainTextResponse)
def install_macos(request: Request, token: str = ""):
    return PlainTextResponse(_installer("install-macos.sh", request, token), media_type="text/x-shellscript")


@app.get("/install.ps1", response_class=PlainTextResponse)
def install_ps1(request: Request, token: str = ""):
    return PlainTextResponse(_installer("install.ps1", request, token), media_type="text/plain")
