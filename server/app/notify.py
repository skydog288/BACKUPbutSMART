"""Benachrichtigungen per Webhook (Webex, ntfy, Gotify oder beliebiger JSON-Webhook)."""
import json
import logging
import urllib.request

from . import db

log = logging.getLogger("bbs.notify")


def _post(url, payload, headers=None):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status


def send(title: str, markdown: str, extra: dict | None = None):
    cfg = db.get_setting("notify", {}) or {}
    url = (cfg.get("url") or "").strip()
    if not url:
        return False
    try:
        if "webexapis.com" in url:
            _post(url, {"markdown": f"**{title}**\n\n{markdown}"})
        elif "ntfy" in url and not url.endswith("/json"):
            req = urllib.request.Request(url, data=markdown.encode(), method="POST",
                                         headers={"Title": title.encode("ascii", "ignore").decode(),
                                                  "Markdown": "yes"})
            urllib.request.urlopen(req, timeout=10)
        elif "/message" in url:  # Gotify
            _post(url, {"title": title, "message": markdown,
                        "extras": {"client::display": {"contentType": "text/markdown"}}})
        else:
            _post(url, {"title": title, "text": markdown, "markdown": markdown, **(extra or {})})
        return True
    except Exception as e:  # noqa
        log.warning("Benachrichtigung fehlgeschlagen: %s", e)
        return False


def human_bytes(n):
    try:
        n = float(n)
    except Exception:
        return "-"
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(n) < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def run_finished(run: dict):
    cfg = db.get_setting("notify", {}) or {}
    mode = cfg.get("on", "failed")  # failed | warning | all | off
    status = run.get("status")
    if mode == "off" or run.get("kind") not in ("backup", "restore", "check", "verify", "selfbackup"):
        return
    if mode == "failed" and status != "failed":
        return
    if mode == "warning" and status not in ("failed", "warning"):
        return
    job = db.q1("SELECT name FROM jobs WHERE id=?", (run.get("job_id"),)) or {}
    agent = db.q1("SELECT name FROM agents WHERE id=?", (run.get("agent_id"),)) or {}
    icon = {"success": "✅", "warning": "⚠️", "failed": "❌"}.get(status, "ℹ️")
    stats = {}
    try:
        stats = json.loads(run.get("stats") or "{}")
    except Exception:
        pass
    label = {"backup": "Backup", "restore": "Wiederherstellung", "check": "Prüfung",
             "verify": "Wiederherstellungstest", "selfbackup": "Server-Sicherung"}.get(run["kind"], run["kind"])
    what = f" `{job['name']}`" if job.get("name") else ""
    lines = [f"{icon} **{label}**{what} auf **{agent.get('name', '-')}**: {status}"]
    if run["kind"] == "verify" and status == "failed":
        lines.append("⚠️ Die Testwiederherstellung hat nicht geklappt – die Backups dieses Jobs sind möglicherweise nicht lesbar. Bitte Log prüfen.")
    if stats.get("data_added") is not None:
        lines.append(f"Neu hinzugefügt: {human_bytes(stats.get('data_added'))}, "
                     f"verarbeitet: {human_bytes(stats.get('total_bytes_processed'))}")
    if status == "failed":
        tail = (run.get("log") or "").strip().splitlines()[-5:]
        if tail:
            lines.append("```\n" + "\n".join(tail) + "\n```")
    send("BACKUPbutSMART", "\n".join(lines), {"run_id": run.get("id"), "status": status})
