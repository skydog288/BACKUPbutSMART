"""SQLite-Datenbank für BACKUPbutSMART."""
import json
import os
import sqlite3
import threading
import time

DATA_DIR = os.environ.get("BBS_DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "backupbutsmart.db")

_lock = threading.RLock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    pw_hash TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS enroll_tokens (
    id INTEGER PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    note TEXT,
    created REAL NOT NULL,
    expires REAL,
    used_by INTEGER
);
CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    hostname TEXT,
    os TEXT,
    arch TEXT,
    version TEXT,
    restic_version TEXT,
    rsync_available INTEGER DEFAULT 0,
    token_hash TEXT UNIQUE NOT NULL,
    ip TEXT,
    created REAL NOT NULL,
    last_seen REAL,
    enabled INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS targets (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,          -- local | sftp | rest | rsync
    config TEXT NOT NULL,        -- JSON (verschlüsselte Geheimnisse)
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    target_id INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    paths TEXT NOT NULL,         -- JSON Liste
    excludes TEXT NOT NULL,      -- JSON Liste
    schedule TEXT,               -- Cron-Ausdruck oder leer = nur manuell
    retention TEXT NOT NULL,     -- JSON {last, daily, weekly, monthly, yearly}
    options TEXT NOT NULL,       -- JSON {vss, bwlimit_kb, compression, pre_cmd, post_cmd}
    enabled INTEGER DEFAULT 1,
    last_scheduled REAL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
    agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    target_id INTEGER REFERENCES targets(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,          -- backup | snapshots | ls | restore | check | unlock
    trigger TEXT,                -- schedule | manual
    status TEXT NOT NULL,        -- queued | running | success | warning | failed | cancelled
    params TEXT,                 -- JSON
    result TEXT,                 -- JSON
    stats TEXT,                  -- JSON
    log TEXT DEFAULT '',
    created REAL NOT NULL,
    started REAL,
    finished REAL
);
CREATE INDEX IF NOT EXISTS idx_runs_agent_status ON runs(agent_id, status);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id, created);
CREATE INDEX IF NOT EXISTS idx_runs_target ON runs(target_id, kind, finished);
CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    created REAL NOT NULL,
    last_used REAL
);
"""

# Spalten, die in späteren Versionen dazugekommen sind: (Tabelle, Spalte, Definition)
MIGRATIONS = [
    ("users", "role", "TEXT NOT NULL DEFAULT 'admin'"),     # admin | restore | viewer
    ("users", "agent_ids", "TEXT"),                         # JSON-Liste erlaubter Agents, NULL = alle
    ("agents", "docker", "INTEGER DEFAULT 0"),              # Docker auf dem Rechner erreichbar
    # Unter diesen Namen liegen die Versionen auf dem Ziel (restic-Host bzw. rsync-Ordner). Sie bleiben beim
    # Umbenennen von Agent oder Job gleich, sonst wären die bisherigen Versionen nicht mehr auffindbar.
    ("jobs", "repo_host", "TEXT"),
    ("jobs", "repo_name", "TEXT"),
]


def _migrate(c):
    for table, col, ddl in MIGRATIONS:
        cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    c.execute("UPDATE jobs SET repo_host=(SELECT name FROM agents WHERE id=jobs.agent_id) WHERE repo_host IS NULL")
    c.execute("UPDATE jobs SET repo_name=name WHERE repo_name IS NULL")


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _conn.executescript(SCHEMA)
        _migrate(_conn)
    return _conn


def q(sql, args=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql, args=()):
    with _lock:
        cur = conn().execute(sql, args)
        return cur.lastrowid


def get_setting(key, default=None):
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except Exception:
        return r["value"]


def set_setting(key, value):
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, json.dumps(value)))


def now():
    return time.time()


# ---------------------------------------------------------------- Änderungszähler (für Live-Updates der WebUI)
# rev  = etwas Sichtbares hat sich geändert (Status, Jobs, Agents …) → Seite neu laden
# live = nur Fortschritt eines laufenden Auftrags → Seiten mit Fortschrittsbalken gedrosselt aktualisieren
_revs = {"boot": os.urandom(4).hex(), "rev": 0, "live": 0}


def bump(kind="rev"):
    with _lock:
        _revs[kind] += 1


def revs():
    return dict(_revs)
