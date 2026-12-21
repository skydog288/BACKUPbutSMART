"""Nachbau der Docker Engine API (Unix-Socket) für Tests ohne echtes Docker.
Bildet die Teile nach, die der Agent nutzt: _ping, containers/json, inspect, stop, start,
exec (inkl. Upgrade/Hijack mit Docker-Stream-Format und stdin) und exec-inspect.
Zusätzlich GET /_events (Protokoll aller Start/Stop/Exec-Aktionen) und POST /_reset."""
import json
import os
import socketserver
import struct
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler

ROOT = "/tmp/dk"
SOCK = os.path.join(ROOT, "docker.sock")
EVENTS = []
EXECS = {}
LOCK = threading.Lock()


def c(cid, name, image, project, service, mounts, env=None, depends="", workdir=None, state="running"):
    labels = {}
    if project:
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": service,
                  "com.docker.compose.depends_on": depends}
        if workdir:
            labels["com.docker.compose.project.working_dir"] = workdir
    return {"Id": cid.ljust(64, "0"), "Names": ["/" + name], "Image": image, "State": state, "Labels": labels,
            "Mounts": [{"Type": t, "Name": "", "Source": s, "Destination": d, "RW": rw} for t, s, d, rw in mounts],
            "_env": env or []}


def initial():
    return [
        c("a1", "paperless-webserver-1", "ghcr.io/paperless-ngx/paperless-ngx:latest", "paperless", "webserver",
          [("bind", f"{ROOT}/paperless/data", "/usr/src/paperless/data", True),
           ("bind", f"{ROOT}/paperless/media", "/usr/src/paperless/media", True)],
          depends="db:service_started:false,broker:service_started:false", workdir="/app/data/stacks/paperless"),
        c("a2", "paperless-db-1", "docker.io/library/postgres:16", "paperless", "db",
          [("bind", f"{ROOT}/paperless/pgdata", "/var/lib/postgresql/data", True)],
          env=["POSTGRES_USER=paperless"], workdir="/app/data/stacks/paperless"),
        c("a3", "paperless-broker-1", "docker.io/library/redis:7", "paperless", "broker",
          [("volume", f"{ROOT}/volumes/redis/_data", "/data", True)], workdir="/app/data/stacks/paperless"),
        c("b1", "heimdall", "lscr.io/linuxserver/heimdall:latest", "heimdall", "heimdall",
          [("bind", f"{ROOT}/heimdall/config", "/config", True), ("bind", "/etc/localtime", "/etc/localtime", False)],
          workdir=f"{ROOT}/heimdall"),
        c("c1", "jellyfin", "jellyfin/jellyfin:latest", "", "",
          [("bind", f"{ROOT}/jellyfin/config", "/config", True), ("bind", f"{ROOT}/movies", "/media", False)]),
        c("d1", "dockhand", "fnsys/dockhand:latest", "dockhand", "dockhand",
          [("bind", f"{ROOT}/dockhand/data", "/app/data", True), ("bind", SOCK, "/var/run/docker.sock", True)]),
        c("e1", "backupbutsmart", "ghcr.io/skydog288/backupbutsmart:latest", "backupbutsmart", "backupbutsmart",
          [("volume", f"{ROOT}/volumes/bbs/_data", "/data", True)], workdir="/app/data/stacks/backupbutsmart"),
        c("f1", "bitwarden-db-1", "mariadb:10", "bitwarden", "db",
          [("bind", f"{ROOT}/bitwarden/mysql", "/var/lib/mysql", True)], env=["MARIADB_ROOT_PASSWORD=x"]),
        c("f2", "bitwarden-bitwarden-1", "ghcr.io/bitwarden/lite", "bitwarden", "bitwarden",
          [("bind", f"{ROOT}/bitwarden/data", "/etc/bitwarden", True)], depends="db:service_started:false"),
    ]


CONTAINERS = initial()


def find(cid):
    for x in CONTAINERS:
        if x["Id"] == cid or x["Id"].startswith(cid) or x["Names"][0][1:] == cid:
            return x
    return None


def ev(action, name, extra=""):
    with LOCK:
        EVENTS.append({"t": time.time(), "action": action, "name": name, "extra": extra})


def frame(stream, data):
    return struct.pack(">BxxxI", stream, len(data)) + data


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def address_string(self):
        return "unix"

    def send_json(self, code, obj=None, raw=None):
        body = raw if raw is not None else (json.dumps(obj).encode() if obj is not None else b"")
        self.send_response(code)
        if body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/_ping":
            return self.send_json(200, raw=b"OK")
        if p == "/_events":
            return self.send_json(200, EVENTS)
        if p == "/containers/json":
            return self.send_json(200, [{k: v for k, v in x.items() if not k.startswith("_")} for x in CONTAINERS])
        if p.startswith("/containers/") and p.endswith("/json"):
            x = find(p.split("/")[2])
            if not x:
                return self.send_json(404, {"message": "No such container"})
            return self.send_json(200, {"Id": x["Id"], "Name": x["Names"][0], "Config": {"Image": x["Image"], "Env": x["_env"],
                                        "Labels": x["Labels"]}, "State": {"Status": x["State"], "Running": x["State"] == "running"},
                                        "Mounts": x["Mounts"]})
        if p.startswith("/exec/") and p.endswith("/json"):
            e = EXECS.get(p.split("/")[2])
            return self.send_json(200, {"Running": e.get("running", False), "ExitCode": e.get("code", 0)})
        self.send_json(404, {"message": "not found " + p})

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/_reset":
            global CONTAINERS
            CONTAINERS = initial(); EVENTS.clear()
            return self.send_json(200, {})
        parts = p.split("/")
        if p.startswith("/containers/") and parts[-1] in ("stop", "start"):
            x = find(parts[2])
            if not x:
                return self.send_json(404, {"message": "No such container"})
            want = "running" if parts[-1] == "start" else "exited"
            if x["State"] == want:
                return self.send_json(304)
            if parts[-1] == "stop":
                time.sleep(0.2)
            x["State"] = want
            ev(parts[-1], x["Names"][0][1:])
            return self.send_json(204)
        if p.startswith("/containers/") and parts[-1] == "exec":
            x = find(parts[2])
            b = self.body()
            if not x:
                return self.send_json(404, {"message": "No such container"})
            if x["State"] != "running":
                return self.send_json(409, {"message": f"container {x['Id']} is not running"})
            eid = uuid.uuid4().hex
            EXECS[eid] = {"c": x, "cmd": b.get("Cmd"), "stdin": b.get("AttachStdin"), "running": False}
            return self.send_json(201, {"Id": eid})
        if p.startswith("/exec/") and parts[-1] == "start":
            e = EXECS[parts[2]]
            self.body()
            upgrade = self.headers.get("Upgrade", "").lower() == "tcp"
            if upgrade:
                self.wfile.write(b"HTTP/1.1 101 UPGRADED\r\nContent-Type: application/vnd.docker.raw-stream\r\n"
                                 b"Connection: Upgrade\r\nUpgrade: tcp\r\n\r\n")
            else:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/vnd.docker.raw-stream\r\n\r\n")
            self.wfile.flush()
            e["running"] = True
            cmd = " ".join(e["cmd"] or [])
            name = e["c"]["Names"][0][1:]
            out, err, code = b"", b"", 0
            if e["stdin"]:
                data = self.rfile.read()  # bis der Client die Schreibseite schließt
                with open(f"{ROOT}/imported-{name}.sql", "wb") as f:
                    f.write(data)
                ev("import", name, str(len(data)))
            elif "pg_dumpall" in cmd:
                out = (f"-- PostgreSQL database cluster dump von {name}\nCREATE DATABASE paperless;\n"
                       + "INSERT INTO documents VALUES (1, 'Rechnung');\n" * 2000).encode()
                ev("dump", name)
            elif "mariadb-dump" in cmd:
                if name.startswith("bitwarden"):
                    err, code = b"mariadb-dump: Got error: 1045: Access denied for user 'root'@'localhost'\n", 2
                else:
                    out = b"-- MariaDB dump\nCREATE DATABASE x;\n"
                ev("dump", name, f"code={code}")
            elif "SELECT 1" in cmd:
                out, code = b"1\n", 0
            # Ausgabe in kleinen Stücken (wie Docker) im Multiplex-Format
            for i in range(0, len(out), 3000):
                self.wfile.write(frame(1, out[i:i + 3000]))
            if err:
                self.wfile.write(frame(2, err))
            self.wfile.flush()
            e["running"], e["code"] = False, code
            self.close_connection = True
            return
        self.send_json(404, {"message": "not found " + p})


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def prepare_dirs():
    for d in ["paperless/data", "paperless/media", "paperless/pgdata", "volumes/redis/_data", "heimdall/config",
              "jellyfin/config", "movies", "dockhand/data/stacks/paperless", "dockhand/data/stacks/backupbutsmart",
              "volumes/bbs/_data", "bitwarden/mysql", "bitwarden/data"]:
        os.makedirs(f"{ROOT}/{d}", exist_ok=True)
    w = lambda p, t: open(f"{ROOT}/{p}", "w").write(t)  # noqa: E731
    w("paperless/data/index.txt", "Paperless-Index\n")
    w("paperless/media/rechnung-2026.pdf", "PDF " * 500)
    w("paperless/pgdata/PG_VERSION", "16\n")
    w("volumes/redis/_data/dump.rdb", "REDIS\n")
    w("heimdall/config/app.sqlite", "heimdall\n")
    w("heimdall/compose.yaml", "services:\n  heimdall:\n    image: heimdall\n")
    w("jellyfin/config/system.xml", "<jellyfin/>\n")
    w("movies/film.mkv", "FILM " * 1000)
    w("dockhand/data/stacks/paperless/compose.yaml", "services:\n  webserver: {}\n  db: {}\n")
    w("dockhand/data/stacks/paperless/.env", "PAPERLESS_SECRET=geheim\n")
    w("bitwarden/mysql/ibdata1", "MYSQL\n")
    w("bitwarden/data/config.json", "{}\n")


if __name__ == "__main__":
    os.makedirs(ROOT, exist_ok=True)
    prepare_dirs()
    if os.path.exists(SOCK):
        os.remove(SOCK)
    srv = Server(SOCK, H)
    print("fake docker on", SOCK, flush=True)
    srv.serve_forever()
