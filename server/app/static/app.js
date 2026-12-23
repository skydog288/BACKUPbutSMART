/* BACKUPbutSMART WebUI */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const state = { refresh: null, me: null };

async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(opts.body); }
  const r = await fetch(path, o);
  if (r.status === 401 && !path.startsWith("/api/login")) { showLogin(); throw new Error("Nicht angemeldet"); }
  let data = null;
  try { data = await r.json(); } catch { /* leer */ }
  if (!r.ok) throw new Error((data && (data.detail || data.message)) || `Fehler ${r.status}`);
  return data;
}

function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast show" + (bad ? " bad" : "");
  clearTimeout(t._h); t._h = setTimeout(() => (t.className = "toast"), 3500);
}

const fmtBytes = (n) => {
  if (n === null || n === undefined || isNaN(n)) return "–";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; n = Number(n);
  while (Math.abs(n) >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
};
const fmtTime = (ts) => ts ? new Date(typeof ts === "number" ? ts * 1000 : ts).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : "–";
const fmtDur = (a, b) => {
  if (!a) return "–"; const s = Math.max(0, Math.round((b || Date.now() / 1000) - a));
  if (s < 60) return `${s}s`; if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
};
const ago = (ts) => {
  if (!ts) return "nie"; const s = Date.now() / 1000 - ts;
  if (s < 60) return "gerade eben"; if (s < 3600) return `vor ${Math.floor(s / 60)} Min.`;
  if (s < 86400) return `vor ${Math.floor(s / 3600)} Std.`; return `vor ${Math.floor(s / 86400)} Tagen`;
};
const STATUS = { success: "Erfolgreich", warning: "Warnung", failed: "Fehlgeschlagen", running: "Läuft", queued: "Wartet", cancelled: "Abgebrochen" };
const KIND = { backup: "Backup", restore: "Wiederherstellung", check: "Prüfung", snapshots: "Snapshots", ls: "Durchsuchen", unlock: "Entsperren", storagebox_key: "Storage-Box-Einrichtung", install_restserver: "REST-Server-Installation", verify: "Wiederherstellungstest", selfbackup: "Server-Sicherung" };
const TTYPE = { local: "NAS / Ordner", sftp: "SFTP / SSH", rest: "REST-Server", s3: "S3 / Cloud", rsync: "rsync" };
const badge = (s) => `<span class="badge ${esc(s)}">${esc(STATUS[s] || s)}</span>`;
const osName = (o) => ({ windows: "Windows", linux: "Linux", darwin: "macOS" }[o] || o || "–");

/* ------------------------------------------------------------ Modal */
function modal(title, html, wide = false) {
  $("#modalTitle").textContent = title;
  $("#modalBody").innerHTML = html;
  $(".modal-box").classList.toggle("wide", wide);
  $("#modal").classList.remove("hidden");
  return $("#modalBody");
}
function closeModal() { $("#modal").classList.add("hidden"); $("#modalBody").innerHTML = ""; clearInterval(state.modalTimer); }
$("#modalClose").onclick = closeModal;
$("#modal").addEventListener("mousedown", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

function copyBtn(text) {
  return `<div class="copy"><pre>${esc(text)}</pre><button class="btn sm" data-copy="${esc(text)}">Kopieren</button></div>`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-copy]");
  if (!b) return;
  const txt = b.dataset.copy;
  (navigator.clipboard ? navigator.clipboard.writeText(txt) : Promise.reject()).then(
    () => toast("In die Zwischenablage kopiert"),
    () => { const ta = document.createElement("textarea"); ta.value = txt; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove(); toast("Kopiert"); });
});

/* ------------------------------------------------------------ Login */
function showLogin() { $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); clearInterval(state.refresh); state.page = null; disconnectLive(); }
$("#loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    await api("/api/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } });
    $("#loginErr").textContent = ""; start();
  } catch (err) { $("#loginErr").textContent = err.message; }
};
$("#logout").onclick = async (e) => { e.preventDefault(); await api("/api/logout", { method: "POST" }); showLogin(); };

async function start() {
  try { state.me = await api("/api/me"); } catch { showLogin(); return; }
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  $("#who").textContent = state.me.username; $("#ver").textContent = "Version " + state.me.version;
  $("#role").textContent = state.me.role_name;
  $$("#nav a[data-roles]").forEach((a) => a.classList.toggle("hidden", !a.dataset.roles.split(" ").includes(state.me.role)));
  connectLive();
  route();
}

/* ------------------------------------------------------------ Router */
const pages = {};
const isDockerJob = (j) => !!(j && j.options && j.options.docker);
const stackOf = (snap) => ((snap && snap.tags) || []).filter((t) => t.startsWith("stack-")).map((t) => t.slice(6))[0] || "";
const MODE = { running: "laufen lassen", stop: "anhalten", dump: "Datenbank-Dump" };
const isAdmin = () => state.me && state.me.role === "admin";
function route() {
  clearInterval(state.refresh); state.page = null;
  const [p, arg] = (location.hash.replace(/^#\//, "") || "dashboard").split("/");
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.p === p));
  const link = $(`#nav a[data-p="${p}"]`);
  (pages[p] && !(link && link.classList.contains("hidden")) ? pages[p] : pages.dashboard)(arg);
}
window.addEventListener("hashchange", route);
/* Aktualisierung: Der Server meldet Änderungen per Server-Sent Events (/api/events).
   Die Seite lädt nur neu, wenn sich etwas geändert hat; Fortschritt laufender Backups höchstens alle 5 s.
   Klappt die Live-Verbindung nicht (z. B. Proxy puffert), wird wie früher im Intervall `ms` abgefragt. */
const live = { es: null, ok: false, prev: null, pending: null };
function connectLive() {
  if (live.es || !window.EventSource) return;
  const es = new EventSource("/api/events"); live.es = es;
  es.onopen = () => { live.ok = true; };
  es.onerror = () => { live.ok = false; };
  es.onmessage = (e) => {
    let d; try { d = JSON.parse(e.data); } catch { return; }
    const p = live.prev; live.prev = d; live.ok = true;
    if (!p) return;
    if (d.boot !== p.boot || d.rev !== p.rev) live.pending = "rev";
    else if (d.live !== p.live && live.pending !== "rev") live.pending = "live";
  };
}
function disconnectLive() { if (live.es) live.es.close(); live.es = null; live.ok = false; live.prev = null; live.pending = null; }
function every(fn, ms = 5000, opts = {}) { state.page = { fn, ms, live: !!opts.live, last: Date.now(), busy: false }; }
setInterval(async () => {
  const ind = $("#liveInd");
  if (ind) { ind.className = live.ok ? "live-on" : "live-off"; ind.textContent = live.ok ? "● Live" : "○ Abfrage"; ind.title = live.ok ? "Änderungen werden sofort angezeigt" : "Live-Verbindung nicht verfügbar – Seite wird regelmäßig neu abgefragt"; }
  const pg = state.page;
  if (!pg || pg.busy || document.hidden || !$("#modal").classList.contains("hidden")) return;
  const since = Date.now() - pg.last;
  let go = false;
  if (live.pending === "rev" && since > 800) go = true;
  else if (live.pending === "live" && pg.live && since > 5000) go = true;
  else if (!live.ok && since > pg.ms) go = true;
  else if (live.ok && since > 60000) go = true;   // Sicherheitsnetz, hält auch „vor x Min.“ aktuell
  if (live.pending === "live" && !pg.live) live.pending = null;
  if (!go) return;
  live.pending = null; pg.busy = true; pg.last = Date.now();
  try { await pg.fn(); } catch { /* nächster Versuch beim nächsten Tick */ } finally { pg.busy = false; }
}, 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && state.page) state.page.last = 0; });

/* ------------------------------------------------------------ Dashboard */
const SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#9887ef"]; // validiert für die dunkle Oberfläche
const LIGHT = { green: ["ok", "OK"], yellow: ["warn", "Achtung"], red: ["bad", "Problem"], grey: ["off", "inaktiv"] };
const LIGHT_ICON = { green: "✓", yellow: "!", red: "✕", grey: "–" };
const fmtSecs = (s) => {
  if (s === null || s === undefined || isNaN(s)) return "–"; s = Math.round(s);
  if (s < 60) return `${s} s`; if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
  return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;
};
const pct = (v) => (v === null || v === undefined ? "–" : `${Math.round(v * 100)} %`);
const lamp = (l, label = true) => `<span class="lamp ${LIGHT[l][0]}" title="${LIGHT[l][1]}"><i>${LIGHT_ICON[l]}</i>${label ? LIGHT[l][1] : ""}</span>`;

function healthCard(health) {
  if (!health.length) return `<div class="empty">Noch kein Agent registriert.</div>`;
  const order = { red: 0, yellow: 1, green: 2, grey: 3 };
  return `<div class="health">${[...health].sort((a, b) => order[a.light] - order[b.light] || a.name.localeCompare(b.name)).map((a) => `
    <div class="hcard ${LIGHT[a.light][0]}">
      <div class="hhead">${lamp(a.light)}<b>${esc(a.name)}</b><span class="muted">${osName(a.os)}${a.online ? "" : " · offline"}</span></div>
      <div class="hreason">${esc(a.reason)}</div>
      <div class="muted hlast">Letzte erfolgreiche Sicherung: <b>${a.last_success ? ago(a.last_success) : "keine"}</b></div>
      ${a.jobs.length ? `<ul class="hjobs">${a.jobs.map((jb) => `<li class="${jb.last_run_id || jb.active_run_id ? "click" : ""}" ${jb.active_run_id || jb.last_run_id ? `onclick="showRun(${jb.active_run_id || jb.last_run_id})"` : ""}>
        ${lamp(jb.light, false)}<span>${esc(jb.name)}</span>${jb.running ? ' <span class="badge running">läuft</span>' : ""}<span class="muted">${jb.light === "green" ? (jb.last_success ? ago(jb.last_success) : "") : esc(jb.reason)}</span></li>`).join("")}</ul>` : ""}
    </div>`).join("")}</div>`;
}

function storageChart(storage) {
  const ser = storage.map((t, i) => ({ ...t, color: SERIES[i % SERIES.length] })).filter((t) => t.series.length);
  if (!ser.length) return `<div class="empty">Der Verlauf erscheint nach den nächsten Backups auf restic-Zielen.</div>`;
  const W = 640, H = 230, L = 62, R = ser.length <= 4 ? 118 : 14, T = 12, B = 26;
  const ts = ser.flatMap((s) => s.series.map((p) => p.t));
  let x0 = Math.min(...ts), x1 = Math.max(...ts);
  if (x1 - x0 < 86400) { x0 -= 43200; x1 += 43200; }
  const ymaxRaw = Math.max(...ser.flatMap((s) => s.series.map((p) => p.size)), 1);
  const step = (() => { const r = ymaxRaw / 4; const m = Math.pow(1024, Math.floor(Math.log(r) / Math.log(1024))); const n = r / m; return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : n <= 10 ? 10 : n <= 20 ? 20 : n <= 50 ? 50 : n <= 100 ? 100 : n <= 200 ? 200 : 500) * m; })();
  const ymax = Math.ceil(ymaxRaw / step) * step;
  const X = (t) => L + ((t - x0) / (x1 - x0)) * (W - L - R), Y = (v) => T + (1 - v / ymax) * (H - T - B);
  const yt = []; for (let v = 0; v <= ymax + 1; v += step) yt.push(v);
  const xt = []; const days = (x1 - x0) / 86400; const every = days > 60 ? 14 : days > 20 ? 7 : days > 6 ? 2 : 1;
  for (let t = Math.ceil(x0 / 86400) * 86400; t <= x1; t += every * 86400) xt.push(t);
  const labels = ser.map((s) => ({ s, y: Y(s.series[s.series.length - 1].size) })).sort((a, b) => a.y - b.y);
  for (let i = 1; i < labels.length; i++) if (labels[i].y - labels[i - 1].y < 14) labels[i].y = labels[i - 1].y + 14;
  const svg = `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img" aria-label="Belegter Speicher pro Ziel">
    ${yt.map((v) => `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" class="grid"/><text x="${L - 8}" y="${Y(v) + 4}" class="ax" text-anchor="end">${fmtBytes(v)}</text>`).join("")}
    ${xt.map((t) => `<text x="${X(t)}" y="${H - 6}" class="ax" text-anchor="middle">${new Date(t * 1000).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" })}</text>`).join("")}
    ${ser.map((s) => `<polyline fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="${s.series.map((p) => `${X(p.t).toFixed(1)},${Y(p.size).toFixed(1)}`).join(" ")}"/>
      ${(s.series.length <= 12 ? s.series : s.series.slice(-1)).map((p) => `<circle cx="${X(p.t).toFixed(1)}" cy="${Y(p.size).toFixed(1)}" r="4" fill="${s.color}" stroke="var(--panel)" stroke-width="2"/>`).join("")}`).join("")}
    ${ser.length <= 4 ? labels.map((l) => `<text x="${W - R + 8}" y="${l.y + 4}" class="dl">${esc(l.s.name.length > 15 ? l.s.name.slice(0, 14) + "…" : l.s.name)}</text>`).join("") : ""}
    <line class="xh hidden" y1="${T}" y2="${H - B}"/>
    <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
  </svg>`;
  state.chart = { ser, X, x0, x1, L, R, W };
  return `<div class="chartwrap">${ser.length >= 2 ? `<div class="legend">${ser.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("")}</div>` : ""}${svg}<div class="tip hidden"></div></div>`;
}

function bindChart(root) {
  const wrap = $(".chartwrap", root); if (!wrap || !state.chart) return;
  const svg = $("svg", wrap), tip = $(".tip", wrap), xh = $(".xh", svg), c = state.chart;
  const hit = $(".hit", svg);
  const allT = [...new Set(c.ser.flatMap((s) => s.series.map((p) => p.t)))].sort((a, b) => a - b);
  hit.addEventListener("mousemove", (e) => {
    const r = svg.getBoundingClientRect(); const sx = ((e.clientX - r.left) / r.width) * c.W;
    const t = c.x0 + ((sx - c.L) / (c.W - c.L - c.R)) * (c.x1 - c.x0);
    const near = allT.reduce((a, b) => (Math.abs(b - t) < Math.abs(a - t) ? b : a));
    const x = c.X(near); xh.setAttribute("x1", x); xh.setAttribute("x2", x); xh.classList.remove("hidden");
    const rows = c.ser.map((s) => { const p = [...s.series].reverse().find((q) => q.t <= near + 43200); return p ? `<div><i style="background:${s.color}"></i>${esc(s.name)} <b>${fmtBytes(p.size)}</b></div>` : ""; }).join("");
    tip.innerHTML = `<div class="muted">${new Date(near * 1000).toLocaleDateString("de-DE")}</div>${rows}`;
    tip.classList.remove("hidden");
    const px = (x / c.W) * r.width; tip.style.left = Math.min(px + 12, r.width - tip.offsetWidth - 4) + "px"; tip.style.top = "28px";
  });
  hit.addEventListener("mouseleave", () => { tip.classList.add("hidden"); xh.classList.add("hidden"); });
  wrap.addEventListener("mouseenter", () => (state.hover = true)); wrap.addEventListener("mouseleave", () => (state.hover = false));
}

function rateBar(js) {
  if (!js.runs) return `<span class="muted">keine Läufe</span>`;
  const seg = [["success", "var(--ok)"], ["warning", "var(--warn)"], ["failed", "var(--bad)"]].filter(([k]) => js[k]);
  return `<div class="rate" title="${js.success} erfolgreich, ${js.warning} mit Warnung, ${js.failed} fehlgeschlagen">${seg.map(([k, c]) => `<span style="flex:${js[k]};background:${c}"></span>`).join("")}</div>
    <span class="rtxt">${pct(js.rate)} <span class="muted">(${js.success + js.warning}/${js.runs})</span></span>`;
}

function spark(durs) {
  if (!durs.length) return "";
  const W = 110, H = 24, mx = Math.max(...durs.map((d) => d.d), 1), bw = W / Math.max(durs.length, 8);
  return `<svg viewBox="0 0 ${W} ${H}" class="spark">${durs.map((d, i) => { const h = Math.max(2, (d.d / mx) * (H - 2));
    return `<rect x="${(i * bw + 1).toFixed(1)}" y="${(H - h).toFixed(1)}" width="${Math.max(1, bw - 2).toFixed(1)}" height="${h.toFixed(1)}" rx="1.5" fill="${SERIES[0]}" onclick="showRun(${d.id})"><title>${fmtTime(d.t)}: ${fmtSecs(d.d)}${d.added != null ? ", " + fmtBytes(d.added) + " neu" : ""}</title></rect>`; }).join("")}</svg>`;
}

function verifyCell(v) {
  if (!v) return '<span class="muted">noch nie</span>';
  const ok = v.status !== "failed";
  return `<span class="click" onclick="showRun(${v.id})">${lamp(ok ? "green" : "red", false)} ${ok ? `${v.files ?? 0} Dateien ok` : "fehlgeschlagen"} <span class="muted">${ago(v.finished)}</span></span>`;
}

function serverBackupNote(sb) {
  if (!sb) return "";
  const m = {
    off: ["yellow", "Server-Sicherung ist nicht eingerichtet – bei einem Ausfall müssten Agents, Ziele und Jobs neu angelegt werden.", "Einrichten"],
    failed: ["red", "Letzte Server-Sicherung fehlgeschlagen.", "Ansehen"],
    stale: ["yellow", `Server-Sicherung überfällig – letzte erfolgreiche ${sb.last_success ? ago(sb.last_success) : "nie"}.`, "Ansehen"],
    pending: ["grey", "Server-Sicherung eingerichtet – erster Lauf steht noch aus.", "Ansehen"],
    ok: ["green", `Server-Sicherung ok – zuletzt ${ago(sb.last_success)}.`, ""],
  }[sb.state];
  return `<div class="note ${LIGHT[m[0]][0]}">${lamp(m[0], false)} <span>${m[1]}</span>${m[2] ? ` <a href="#/settings" onclick="setTimeout(()=>document.getElementById('sbCard')?.scrollIntoView(),400)">${m[2]} →</a>` : ""}</div>`;
}

pages.dashboard = async () => {
  const main = $("#main");
  const load = async () => {
    if (state.hover) return; // nicht neu zeichnen, während der Tooltip offen ist
    const d = await api("/api/dashboard");
    const max = Math.max(1, ...d.history.map((h) => h.success + h.warning + h.failed));
    const ok = d.runs24.success || 0, warn = d.runs24.warning || 0, fail = d.runs24.failed || 0;
    const reds = d.health.filter((a) => a.light === "red").length, yel = d.health.filter((a) => a.light === "yellow").length;
    const dd = d.dedup;
    const admin = state.me.role === "admin";
    main.innerHTML = `
      <div class="head"><div><h1>Übersicht</h1><div class="sub">Stand ${new Date().toLocaleTimeString("de-DE")}</div></div>
        ${admin ? `<div class="actions"><a class="btn" href="#/agents">+ Agent</a><a class="btn primary" href="#/jobs">+ Backup-Job</a></div>` : ""}</div>
      <div class="grid g4">
        <div class="card kpi"><div class="v">${reds ? lamp("red", false) : yel ? lamp("yellow", false) : lamp("green", false)} ${reds ? reds + " Problem" + (reds > 1 ? "e" : "") : yel ? yel + "× Achtung" : "Alles ok"}</div><div class="l">${d.agents_online} / ${d.agents_total} Agents online</div></div>
        <div class="card kpi"><div class="v" style="color:${fail ? "var(--bad)" : "var(--ok)"}">${ok + warn}<small> ok · ${fail} Fehler</small></div><div class="l">Backups letzte 24 Std.</div></div>
        <div class="card kpi"><div class="v">${fmtBytes(d.added24)}</div><div class="l">neue Daten (nach Deduplizierung) 24 Std.</div></div>
        <div class="card kpi"><div class="v">${dd.saved_pct !== null ? pct(dd.saved_pct) : "–"}</div><div class="l">gespart durch Dedup &amp; „nur Änderungen“ (30 Tage)</div></div>
      </div>
      ${d.outdated_agents && admin ? `<div class="note warn" style="margin-top:14px">${lamp("yellow", false)} <span>${d.outdated_agents} Agent${d.outdated_agents > 1 ? "s haben" : " hat"} eine veraltete Version (aktuell: ${esc(d.agent_current || d.version)}). Update: Installationsbefehl auf dem Rechner erneut ausführen.</span> <a href="#/agents">Agents →</a></div>` : ""}
      <div class="card" style="margin-top:14px"><h3>Rechner – Ampel</h3>${healthCard(d.health)}
        <div class="legend"><span>${lamp("green", false)} letzte Sicherung ok</span><span>${lamp("yellow", false)} Warnung oder Sicherung zu alt</span><span>${lamp("red", false)} Fehler oder Agent offline</span><span>${lamp("grey", false)} inaktiv</span></div>${serverBackupNote(d.server_backup)}</div>
      <div class="grid g2" style="margin-top:14px">
        <div class="card"><h3>Belegter Speicher pro Ziel (90 Tage)</h3>${storageChart(d.storage)}
          ${d.storage.length ? `<table class="compact" style="margin-top:10px"><thead><tr><th>Ziel</th><th>Belegt</th><th>Veränderung</th><th>Gesicherte Daten (letzte Versionen)</th></tr></thead><tbody>
          ${d.storage.map((t) => `<tr><td>${esc(t.name)} <span class="tag">${TTYPE[t.type] || t.type}</span></td><td><b>${t.size != null ? fmtBytes(t.size) : "–"}</b></td>
            <td>${t.growth != null ? (t.growth >= 0 ? "+" : "−") + fmtBytes(Math.abs(t.growth)) : "–"}</td><td>${t.logical ? fmtBytes(t.logical) + ` <span class="muted">(${t.jobs} Job${t.jobs === 1 ? "" : "s"})</span>` : "–"}</td></tr>`).join("")}</tbody></table>` : ""}
        </div>
        <div class="card"><h3>Deduplizierung (30 Tage)</h3>
          ${dd.runs ? `<div class="dedup">
            <div><div class="muted">Bei jedem Lauf geprüft</div><div class="big">${fmtBytes(dd.processed)}</div></div>
            <div><div class="muted">Tatsächlich neu gespeichert</div><div class="big">${fmtBytes(dd.added)}</div></div></div>
            <div class="meter"><span style="width:${Math.max(0.5, (1 - (dd.saved_pct || 0)) * 100).toFixed(2)}%"></span></div>
            <p class="muted" style="margin:8px 0 0">Ohne „nur Änderungen“ und Deduplizierung wären in ${dd.runs} Läufen <b>${fmtBytes(dd.processed)}</b> angefallen – gespeichert wurden nur <b>${fmtBytes(dd.added)}</b>. Ersparnis: <b>${fmtBytes(dd.saved)}</b> (${pct(dd.saved_pct)}).</p>`
            : `<div class="empty">Noch keine Backups in den letzten 30 Tagen.</div>`}
          <h3 style="margin-top:18px">Nächste geplante Backups</h3>
          ${d.upcoming.length ? `<table class="compact">${d.upcoming.map((j) => `<tr><td>${esc(j.name)}</td><td class="muted" style="text-align:right">${fmtTime(j.next_run)}</td></tr>`).join("")}</table>` : `<div class="empty">Keine Zeitpläne</div>`}
        </div>
      </div>
      <div class="card" style="margin-top:14px"><h3>Erfolgsquote und Laufzeiten pro Job (30 Tage)</h3>
        ${d.job_stats.length ? `<div class="tbl-x"><table><thead><tr><th>Job</th><th>Agent</th><th style="min-width:200px">Erfolgsquote</th><th>Ø Dauer</th><th>Letzte</th><th>Längste</th><th>Dauer der letzten Läufe</th><th>Wiederherstellungstest</th></tr></thead><tbody>
        ${d.job_stats.map((js) => `<tr><td><b>${esc(js.name)}</b>${js.enabled ? "" : ' <span class="tag">pausiert</span>'}</td><td>${esc(js.agent_name || "–")}</td>
          <td><div class="ratecell">${rateBar(js)}</div></td><td>${fmtSecs(js.avg_duration)}</td><td>${fmtSecs(js.last_duration)}</td><td>${fmtSecs(js.max_duration)}</td><td>${spark(js.durations)}</td><td>${verifyCell(js.verify)}</td></tr>`).join("")}
        </tbody></table></div>` : `<div class="empty">Noch keine Jobs</div>`}</div>
      <div class="grid g2" style="margin-top:14px">
        <div class="card"><h3>Backups der letzten 14 Tage</h3>
          <div class="bars">${d.history.map((h) => {
            const tot = h.success + h.warning + h.failed; const hp = (tot / max) * 100;
            return `<div class="b" title="${h.day}: ${h.success} ok, ${h.warning} Warnung, ${h.failed} Fehler, ${fmtBytes(h.added)} neu">
              <div class="stack" style="height:${Math.max(hp, 2)}%">
                <span style="flex:${h.success};background:var(--ok)"></span><span style="flex:${h.warning};background:var(--warn)"></span><span style="flex:${h.failed};background:var(--bad)"></span>
              </div><div class="d">${h.day.slice(0, 2)}</div></div>`;
          }).join("")}</div>
          <div class="legend"><span><i style="background:var(--ok)"></i>erfolgreich</span><span><i style="background:var(--warn)"></i>Warnung</span><span><i style="background:var(--bad)"></i>Fehler</span></div>
        </div>
        <div class="card"><h3>Letzte Aktivitäten</h3>${runsTable(d.recent.slice(0, 8), true, true)}</div>
      </div>`;
    bindChart(main);
  };
  state.hover = false;
  await load(); every(load, 10000, { live: true });
};

function runsTable(runs, compact = false, mini = false) {
  if (!runs.length) return `<div class="empty">Noch keine Läufe</div>`;
  return `<table${mini ? ' class="compact"' : ""}><thead><tr><th>Status</th>${mini ? "" : "<th>Art</th>"}<th>Job</th>${mini ? "" : "<th>Agent</th>"}${compact ? "" : "<th>Ziel</th>"}<th>Start</th><th>Dauer</th>${mini ? "" : "<th>Neu / Gesamt</th>"}</tr></thead><tbody>
    ${runs.map((r) => {
      const s = r.stats || {};
      const prog = r.status === "running" && s.percent ? `<div class="progress"><span style="width:${(s.percent * 100).toFixed(1)}%"></span></div><div class="muted" style="font-size:11px">${(s.percent * 100).toFixed(0)} %${s.seconds_remaining ? " · noch " + fmtSecs(s.seconds_remaining) : ""}</div>` : "";
      return `<tr class="click" onclick="showRun(${r.id})"><td>${badge(r.status)}${prog}</td>${mini ? "" : `<td>${KIND[r.kind] || r.kind}${r.trigger === "schedule" ? ' <span class="tag">geplant</span>' : ""}</td>`}
      <td>${esc(r.job_name || "–")}${mini && r.kind !== "backup" ? ` <span class="tag">${KIND[r.kind] || r.kind}</span>` : ""}</td>${mini ? "" : `<td>${esc(r.agent_name || "–")}</td>`}${compact ? "" : `<td>${esc(r.target_name || "–")}</td>`}
      <td>${fmtTime(r.started || r.created)}</td><td>${r.started ? fmtDur(r.started, r.finished) : "–"}</td>
      ${mini ? "" : `<td>${s.data_added !== undefined ? `${fmtBytes(s.data_added)} / ${fmtBytes(s.total_bytes_processed)}` : "–"}</td>`}</tr>`;
    }).join("")}</tbody></table>`;
}

/* ------------------------------------------------------------ Lauf-Details */
window.showRun = async (id) => {
  const body = modal("Lauf #" + id, `<div class="spinner"></div>`, true);
  let autoscroll = true;
  const samples = []; // [Zeit, bytes_done] für die aktuelle Geschwindigkeit
  const load = async () => {
    const r = await api("/api/runs/" + id);
    const s = r.stats || {};
    let live = "";
    if (r.status === "running" && s.percent !== undefined) {
      const now = Date.now() / 1000;
      if (s.bytes_done !== undefined && (!samples.length || samples[samples.length - 1][1] !== s.bytes_done)) samples.push([now, s.bytes_done]);
      while (samples.length > 2 && now - samples[0][0] > 30) samples.shift();
      const elapsed = s.seconds_elapsed || (r.started ? now - r.started : 0);
      const avg = elapsed > 0 && s.bytes_done ? s.bytes_done / elapsed : null;
      const cur = samples.length >= 2 ? (samples[samples.length - 1][1] - samples[0][1]) / Math.max(1, samples[samples.length - 1][0] - samples[0][0]) : null;
      const rest = s.seconds_remaining ?? (avg && s.total_bytes ? (s.total_bytes - s.bytes_done) / avg : null);
      const p = (s.percent * 100).toFixed(1);
      live = `<div class="live">
        <div class="progress big"><span style="width:${p}%"></span></div>
        <div class="livegrid">
          <div><div class="muted">Fortschritt</div><b>${p} %</b></div>
          <div><div class="muted">Daten</div><b>${fmtBytes(s.bytes_done)}</b> <span class="muted">von ${fmtBytes(s.total_bytes)}</span></div>
          <div><div class="muted">Dateien</div><b>${(s.files_done ?? 0).toLocaleString("de-DE")}</b> <span class="muted">von ${s.total_files != null ? s.total_files.toLocaleString("de-DE") : "–"}</span></div>
          <div><div class="muted">Geschwindigkeit</div><b>${cur != null ? fmtBytes(cur) + "/s" : avg != null ? fmtBytes(avg) + "/s" : "–"}</b>${avg != null && cur != null ? ` <span class="muted">Ø ${fmtBytes(avg)}/s</span>` : ""}</div>
          <div><div class="muted">Restzeit</div><b>${rest != null && s.percent < 1 ? "ca. " + fmtSecs(rest) : "–"}</b>${rest != null && s.percent < 1 ? ` <span class="muted">fertig ~${new Date((now + rest) * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })}</span>` : ""}</div>
        </div>
        ${s.current_file ? `<div class="curfile" title="${esc(s.current_file)}"><span class="muted">Aktuelle Datei:</span> <span class="mono">${esc(s.current_file)}</span></div>` : ""}
      </div>`;
    }
    const logEl = $(".log", body);
    if (logEl) autoscroll = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 20;
    const statRows = r.status === "running" ? [] : [
      ["Snapshot", s.snapshot_id ? `<code>${esc(String(s.snapshot_id).slice(0, 12))}</code>` : null],
      ["Neue Dateien", s.files_new], ["Geänderte Dateien", s.files_changed], ["Unverändert", s.files_unmodified],
      ["Dateien gesamt", s.total_files], ["Neu im Repository", s.data_added !== undefined ? fmtBytes(s.data_added) : null],
      ["Verarbeitet", s.total_bytes_processed !== undefined ? fmtBytes(s.total_bytes_processed) : null],
      ["Warnungen", s.errors],
      ["Repository belegt", s.repo_size !== undefined ? fmtBytes(s.repo_size) : null], ["Versionen im Repository", s.snapshots],
    ].filter((x) => x[1] !== null && x[1] !== undefined);
    body.innerHTML = `
      <div class="grid g4" style="margin-bottom:14px">
        <div><div class="muted">Status</div>${badge(r.status)}</div>
        <div><div class="muted">Art</div>${KIND[r.kind] || r.kind}</div>
        <div><div class="muted">Job / Agent</div>${esc(r.job_name || "–")} · ${esc(r.agent_name || "–")}</div>
        <div><div class="muted">Dauer</div>${fmtDur(r.started, r.finished)}</div>
      </div>
      ${live}
      ${statRows.length ? `<table style="margin-bottom:14px"><tr>${statRows.map((x) => `<td><div class="muted" style="font-size:12px">${x[0]}</div><b>${x[1]}</b></td>`).join("")}</tr></table>` : ""}
      <div class="log">${esc(r.log || "Noch keine Ausgabe …")}</div>
      <div class="foot">${state.me.role === "admin" && r.status === "failed" && r.job_id && /lock/i.test(r.log || "") ? `<button class="btn" id="unlockRun">Repository entsperren</button>` : ""}${["queued", "running"].includes(r.status) && (state.me.role === "admin" || (state.me.role === "restore" && r.kind === "restore")) ? `<button class="btn danger" id="cancelRun">Abbrechen</button>` : ""}<button class="btn" onclick="closeModal()">Schließen</button></div>`;
    const l = $(".log", body); if (autoscroll) l.scrollTop = l.scrollHeight;
    const c = $("#cancelRun"); if (c) c.onclick = async () => { await api(`/api/runs/${id}/cancel`, { method: "POST" }); toast("Abbruch angefordert"); };
    const u = $("#unlockRun"); if (u) u.onclick = async () => { const t = await api("/api/tasks", { method: "POST", body: { kind: "unlock", job_id: r.job_id } }); showRun(t.run_id); };
    if (!["queued", "running"].includes(r.status)) clearInterval(state.modalTimer);
  };
  await load();
  clearInterval(state.modalTimer); state.modalTimer = setInterval(() => { if (!document.hidden) load(); }, 2500);
};
window.closeModal = closeModal;

/* ------------------------------------------------------------ Agents */
pages.agents = async () => {
  const main = $("#main");
  const load = async () => {
    const list = await api("/api/agents");
    main.innerHTML = `<div class="head"><div><h1>Agents</h1><div class="sub">Rechner, die gesichert werden (Linux, Windows &amp; macOS)</div></div>
      <div class="actions"><button class="btn primary" id="addAgent">+ Agent hinzufügen</button></div></div>
      <div class="tbl-wrap">${list.length ? `<table><thead><tr><th>Status</th><th>Name</th><th>System</th><th>Agent / restic</th><th>IP</th><th>Zuletzt gesehen</th><th>Jobs</th><th></th></tr></thead><tbody>
      ${list.map((a) => `<tr><td>${a.enabled ? `<span class="badge ${a.online ? "online" : "offline"}">${a.online ? "online" : "offline"}</span>` : `<span class="badge disabled">deaktiviert</span>`}</td>
        <td><b>${esc(a.name)}</b>${a.hostname !== a.name ? `<div class="muted">${esc(a.hostname)}</div>` : ""}</td>
        <td>${osName(a.os)} <span class="muted">${esc(a.arch || "")}</span></td>
        <td>${esc(a.version || "–")}${a.outdated ? ` <span class="tag warn" title="Aktuelle Agent-Version: ${esc(state.me.agent_current || state.me.version)}. Update: Installationsbefehl auf dem Rechner erneut ausführen.">Update verfügbar</span>` : ""} / ${a.restic_version ? esc(a.restic_version) : '<span style="color:var(--bad)">fehlt</span>'}${a.rsync_available ? ' <span class="tag">rsync</span>' : ""}</td>
        <td class="mono">${esc(a.ip || "–")}</td><td>${ago(a.last_seen)}</td><td>${a.jobs}</td>
        <td class="actions"><button class="btn sm" data-ren="${a.id}" data-name="${esc(a.name)}">Umbenennen</button>
        <button class="btn sm" data-tog="${a.id}" data-en="${a.enabled}">${a.enabled ? "Deaktivieren" : "Aktivieren"}</button>
        <button class="btn sm danger" data-del="${a.id}" data-name="${esc(a.name)}">Entfernen</button></td></tr>`).join("")}
      </tbody></table>` : `<div class="empty">Noch kein Agent registriert. Klicke auf „Agent hinzufügen“.</div>`}</div>`;
    $("#addAgent").onclick = addAgent;
    $$("[data-ren]").forEach((b) => b.onclick = async () => {
      const n = prompt("Neuer Name (nur Anzeige – bestehende Jobs und ihre Versionen bleiben erhalten):", b.dataset.name);
      if (n) { await api("/api/agents/" + b.dataset.ren, { method: "PATCH", body: { name: n } }); load(); }
    });
    $$("[data-tog]").forEach((b) => b.onclick = async () => { await api("/api/agents/" + b.dataset.tog, { method: "PATCH", body: { enabled: b.dataset.en !== "1" } }); load(); });
    $$("[data-del]").forEach((b) => b.onclick = async () => {
      if (!confirm(`Agent „${b.dataset.name}“ entfernen?\n\nSeine Jobs und der Verlauf werden gelöscht. Die Backups auf den Zielen bleiben erhalten, sind dann aber nicht mehr über die WebUI erreichbar.\n\nBei Geräteverlust stattdessen nur DEAKTIVIEREN – dann kannst du die Daten unter „Wiederherstellen“ über einen anderen Agent exportieren.`)) return;
      await api("/api/agents/" + b.dataset.del, { method: "DELETE" }); toast("Agent entfernt"); load();
    });
  };
  await load(); every(load, 10000);
};

async function addAgent() {
  const t = await api("/api/enroll-tokens", { method: "POST", body: { hours: 24 } });
  const info = await api("/api/enroll-tokens");
  const url = info.server_url;
  const lin = `curl -fsSL "${url}/install.sh?token=${t.token}" | sudo bash`;
  const win = `iwr -useb "${url}/install.ps1?token=${t.token}" | iex`;
  const mac = `curl -fsSL "${url}/install-macos.sh?token=${t.token}" | sudo bash`;
  const https = url.startsWith("https");
  const dockerYaml = `# BACKUPbutSMART Agent für Docker-Hosts (z. B. Ugreen-NAS) – als Stack anlegen
services:
  bbs-agent:
    image: ghcr.io/skydog288/backupbutsmart-agent:latest
    container_name: bbs-agent
    hostname: docker-host          # unter diesem Namen erscheint der Agent – anpassen, z. B. ugreen-nas
    restart: unless-stopped
    environment:
      BBS_SERVER: "${url}"
      BBS_TOKEN: "${t.token}"   # nur für den ersten Start (24 Std. gültig)
      TZ: Europe/Berlin
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock   # Container erkennen, anhalten, Datenbank-Dumps
      - /volume1:/volume1                           # NAS-Daten und Docker-Volumes unter gleichem Pfad
      - bbs-agent-data:/data
    # Anderer Linux-Host: statt /volume1 die Ordner der Container und
    #   /var/lib/docker/volumes:/var/lib/docker/volumes einbinden
    #   oder alles:  - /:/host   plus  BBS_HOST_ROOT: /host
    # Läuft der BACKUPbutSMART-Server in einem macvlan-Netz, den Agent ins selbe Netz hängen:
    # networks: [lan]
volumes:
  bbs-agent-data:
# networks:
#   lan:
#     external: true`;
  modal("Agent hinzufügen", `
    <p>Führe einen der Befehle auf dem Rechner aus, der gesichert werden soll. Der Agent installiert sich selbst (inkl. restic), registriert sich und erscheint danach hier als <span class="badge online">online</span>.</p>
    <p class="muted">Der Token ist <b>24 Stunden</b> gültig und kann <b>einmal</b> verwendet werden. Server-Adresse: <code>${esc(url)}</code> – falls die Agents eine andere Adresse brauchen (z. B. über einen Reverse Proxy), unter Einstellungen „Öffentliche URL“ setzen.</p>
    <h4>🐧 Linux (Debian, Ubuntu, RHEL, …) – als root</h4>${copyBtn(lin)}
    <h4>🪟 Windows (Server 2016–2025, Win 10/11) – PowerShell als Administrator</h4>${copyBtn(win)}
    <h4>🍎 macOS (12 Monterey oder neuer, Intel &amp; Apple Silicon) – im Terminal</h4>${copyBtn(mac)}
    <p class="hint" style="margin-top:0">Danach unter <i>Systemeinstellungen → Datenschutz &amp; Sicherheit → Festplattenvollzugriff</i> <code>/usr/local/bin/bbs-agent</code> und <code>/usr/local/bin/restic</code> hinzufügen, sonst fehlen geschützte Ordner (Dokumente, Schreibtisch, Mail …) im Backup.</p>
    <h4>🐳 Docker (NAS, Docker-Host) – als Stack, z. B. in Dockhand</h4>
    <p class="hint" style="margin-top:0">Ideal, um Container zu sichern: der Agent sieht alle Stacks, kann sie vor dem Backup anhalten oder Datenbanken per Dump sichern. Er übersteht auch NAS-Updates.</p>${copyBtn(dockerYaml)}
    ${https ? `<p class="hint">Bei selbstsigniertem Zertifikat: Linux/macOS <code>… | sudo bash -s -- --insecure</code> (und curl mit <code>-k</code>), Windows vorher <code>$env:BBS_INSECURE=1</code>.</p>` : ""}
    <details style="margin-top:12px"><summary class="muted">Manuelle Installation</summary>
      <p class="hint">Agent herunterladen: <a href="/downloads/bbs-agent-linux-amd64">Linux x64</a> · <a href="/downloads/bbs-agent-linux-arm64">Linux ARM64</a> · <a href="/downloads/bbs-agent-windows-amd64.exe">Windows x64</a> · <a href="/downloads/bbs-agent-darwin-arm64">macOS Apple Silicon</a> · <a href="/downloads/bbs-agent-darwin-amd64">macOS Intel</a>, restic daneben legen, dann:</p>
      ${copyBtn(`bbs-agent enroll -server ${url} -token ${t.token}\nbbs-agent run`)}
    </details>
    <div class="foot"><button class="btn primary" onclick="closeModal();location.hash='#/agents'">Fertig</button></div>`);
}

/* ------------------------------------------------------------ Ziele */
const TARGET_FIELDS = {
  local: [
    ["path", "Pfad zum Repository", "z. B. /mnt/nas/backup  oder  \\\\ugreen\\backup\\restic", true],
    ["smb_user", "SMB-Benutzer (nur Windows + UNC-Pfad)", "optional, z. B. NAS\\backup"],
    ["smb_password", "SMB-Passwort", "", false, "password"],
  ],
  sftp: [
    ["host", "Host", "z. B. 192.168.1.10 oder offsite.example.com", true], ["port", "Port", "22"],
    ["user", "Benutzer", "backup", true], ["path", "Pfad auf dem Ziel", "/srv/backup/restic", true],
    ["ssh_key", "Privater SSH-Schlüssel", "-----BEGIN OPENSSH PRIVATE KEY-----", false, "textarea"],
  ],
  rest: [
    ["url", "URL des restic REST-Servers", "http://192.168.1.10:8000/", true],
    ["rest_user", "Benutzer (optional)", ""], ["rest_password", "Passwort (optional)", "", false, "password"],
  ],
  s3: [
    ["s3_endpoint", "Endpoint", "z. B. fsn1.your-objectstorage.com", true], ["s3_region", "Region (optional)", "z. B. fsn1 oder eu-central-1"],
    ["s3_bucket", "Bucket", "z. B. backupbutsmart", true], ["s3_prefix", "Ordner im Bucket (optional)", "z. B. fileserver"],
    ["s3_access_key", "Access Key", "", true], ["s3_secret_key", "Secret Key", "", false, "password"],
    ["s3_path_style", "Path-Style-Adressierung (für MinIO, Garage und eigene S3-Server)", "", false, "checkbox"],
  ],
  rsync: [
    ["host", "Host (leer = lokaler Pfad/NAS-Mount)", "z. B. 192.168.1.10"], ["port", "Port", "22"],
    ["user", "Benutzer", "backup"], ["path", "Basis-Pfad auf dem Ziel", "/srv/backup/rsync", true],
    ["ssh_key", "Privater SSH-Schlüssel", "-----BEGIN OPENSSH PRIVATE KEY-----", false, "textarea"],
  ],
};
const S3_PRESETS = [
  ["Hetzner Object Storage – Falkenstein", "fsn1.your-objectstorage.com", "fsn1"],
  ["Hetzner Object Storage – Nürnberg", "nbg1.your-objectstorage.com", "nbg1"],
  ["Hetzner Object Storage – Helsinki", "hel1.your-objectstorage.com", "hel1"],
  ["Backblaze B2 – EU Central (Amsterdam)", "s3.eu-central-003.backblazeb2.com", "eu-central-003"],
  ["AWS S3 – Frankfurt", "s3.eu-central-1.amazonaws.com", "eu-central-1"],
  ["MinIO / eigener S3-Server", "http://192.168.1.10:9000", "us-east-1", true],
];
const TYPE_SHORT = { s3: "Hetzner Object Storage, Backblaze B2, AWS, MinIO – restic", local: "SMB/NFS-Freigabe oder lokaler Pfad – restic", sftp: "SSH/SCP auf Server, NAS, Offsite, Storage Box – restic", rest: "restic REST-Server (z. B. Docker auf NAS)", rsync: "Versionierte Kopie per rsync/SSH – Linux und macOS" };
const TYPE_INFO = {
  local: "Repository auf NAS-Freigabe (SMB/NFS) oder lokalem Pfad. Dedupliziert + verschlüsselt (restic).",
  sftp: "Repository per SSH/SFTP (SCP-Weg) auf Linux-Server, NAS oder Offsite-Rechner. Dedupliziert + verschlüsselt. Hetzner Storage Box: am einfachsten über den Assistenten „📦 Hetzner Storage Box“ (erzeugt und hinterlegt den SSH-Schlüssel).",
  s3: "Repository in einem S3-kompatiblen Bucket in der Cloud – ideal als dritte Kopie außer Haus (3-2-1-Regel). Dedupliziert + verschlüsselt: der Anbieter sieht nur verschlüsselte Blöcke. Der Bucket wird beim ersten Test angelegt, falls der Schlüssel das darf – sonst vorher beim Anbieter anlegen.",
  rest: "restic REST-Server (z. B. als Docker auf der NAS). Schnellste Variante. Dedupliziert + verschlüsselt. Nicht für die Hetzner Storage Box – dort „SFTP / SSH“ wählen.",
  rsync: "Versionierte Spiegelung per rsync über SSH. Nur Änderungen belegen Platz (Hardlinks). Lesbar ohne Tools, nicht verschlüsselt. Nur Linux- und macOS-Agents.",
};

pages.targets = async () => {
  const main = $("#main");
  const [list, agents] = await Promise.all([api("/api/targets"), api("/api/agents")]);
  main.innerHTML = `<div class="head"><div><h1>Ziele</h1><div class="sub">Wohin gesichert wird: NAS, SFTP/SSH, REST-Server oder rsync</div></div>
    <div class="actions"><button class="btn" id="addSB">📦 Hetzner Storage Box</button><button class="btn" id="addRS">⚡ REST-Server einrichten</button><button class="btn primary" id="addT">+ Ziel anlegen</button></div></div>
    <div class="tbl-wrap">${list.length ? `<table><thead><tr><th>Name</th><th>Typ</th><th>Adresse</th><th>Verschlüsselt</th><th>Jobs</th><th></th></tr></thead><tbody>
    ${list.map((t) => {
      const c = t.config; const addr = t.type === "rest" ? c.url : t.type === "local" ? c.path : t.type === "s3" ? `${c.s3_endpoint}/${c.s3_bucket}${c.s3_prefix ? "/" + c.s3_prefix : ""}` : `${c.user ? c.user + "@" : ""}${c.host || "lokal"}:${c.path}`;
      return `<tr><td><b>${esc(t.name)}</b></td><td><span class="tag">${TTYPE[t.type]}</span></td><td class="mono">${esc(addr)}</td>
      <td>${t.type === "rsync" ? '<span class="muted">nein</span>' : "AES-256 ✓"}</td><td>${t.jobs}</td>
      <td class="actions"><button class="btn sm" data-test="${t.id}">Testen</button><button class="btn sm" data-edit="${t.id}">Bearbeiten</button><button class="btn sm danger" data-del="${t.id}">Löschen</button></td></tr>`;
    }).join("")}</tbody></table>` : `<div class="empty">Noch kein Ziel. Lege zuerst ein Ziel an (z. B. deine NAS).</div>`}</div>`;
  $("#addT").onclick = () => editTarget(null);
  $("#addRS").onclick = () => restServerWizard(agents);
  $("#addSB").onclick = () => storageBoxWizard(agents);
  $$("[data-edit]").forEach((b) => b.onclick = () => editTarget(list.find((t) => t.id == b.dataset.edit)));
  $$("[data-del]").forEach((b) => b.onclick = async () => {
    const t = list.find((x) => x.id == b.dataset.del);
    if (!confirm(`Ziel „${t.name}“ löschen? Alle Jobs mit diesem Ziel werden ebenfalls gelöscht. Die Daten auf dem Ziel bleiben erhalten.`)) return;
    await api("/api/targets/" + t.id, { method: "DELETE" }); pages.targets();
  });
  $$("[data-test]").forEach((b) => b.onclick = () => {
    const online = agents.filter((a) => a.online);
    if (!online.length) return toast("Kein Agent online, über den getestet werden kann", true);
    const body = modal("Ziel testen", `<div class="form"><label>Über welchen Agent testen?<select id="ta">${online.map((a) => `<option value="${a.id}">${esc(a.name)} (${osName(a.os)})</option>`).join("")}</select></label>
      <p class="hint">Der Agent verbindet sich mit dem Ziel. Bei restic-Zielen wird das Repository angelegt, falls es noch nicht existiert.</p>
      <div class="foot"><button class="btn primary" id="go">Test starten</button></div></div>`);
    $("#go", body).onclick = async () => { const r = await api(`/api/targets/${b.dataset.test}/test`, { method: "POST", body: { agent_id: +$("#ta").value } }); showRun(r.run_id); };
  });
};

function storageBoxWizard(agents) {
  const body = modal("Hetzner Storage Box als Ziel einrichten", `<form class="form" id="sbf">
    <p class="muted" style="margin:0">Legt ein verschlüsseltes restic-Ziel auf deiner Storage Box an (SFTP über Port 23). Ein eigener SSH-Schlüssel und das Repository-Passwort werden automatisch erzeugt.</p>
    <fieldset><legend>Vorher in der Hetzner Console (Storage Box → Einstellungen)</legend>
      <ul style="margin:0;padding-left:18px"><li><b>SSH-Support</b> aktivieren</li><li><b>Externe Erreichbarkeit</b> aktivieren (sonst nur aus dem Hetzner-Netz erreichbar)</li>
      <li>Unterkonto: dort ebenfalls SSH-Support und externe Erreichbarkeit einschalten</li></ul></fieldset>
    <div class="row"><label>Name des Ziels<input name="name" required placeholder="z. B. Storage Box Offsite"></label>
      <label>Benutzer der Storage Box<input name="user" required placeholder="u123456 oder u123456-sub1" pattern="[uU][0-9]{3,}(-sub[0-9]+)?" autocomplete="off" data-lpignore="true" data-1p-ignore data-bwignore></label></div>
    <label>Ordner auf der Storage Box<input name="path" value="/home/backupbutsmart"></label>
    <span class="hint">Host wird automatisch <code>&lt;benutzer&gt;.your-storagebox.de</code>. Der Ordner wird beim ersten Lauf angelegt. Für mehrere Rechner reicht ein Ziel – restic trennt die Sicherungen nach Rechnername.</span>
    <div class="err" id="sberr"></div>
    <div class="foot"><button type="button" class="btn" onclick="closeModal()">Abbrechen</button><button class="btn primary">Schlüssel erzeugen &amp; Ziel anlegen</button></div></form>`, true);
  $("#sbf", body).onsubmit = async (e) => {
    e.preventDefault(); const f = e.target;
    let r;
    try { r = await api("/api/storagebox-setups", { method: "POST", body: { name: f.name.value, user: f.user.value, path: f.path.value } }); }
    catch (err) { $("#sberr", body).textContent = err.message; return; }
    const online = agents.filter((a) => a.online);
    const b2 = modal("SSH-Schlüssel in der Storage Box hinterlegen", `
      <p>✅ Ziel <b>${esc(f.name.value)}</b> wurde angelegt (<code>${esc(r.user)}@${esc(r.host)}:${esc(r.path)}</code>, Port 23). Jetzt den öffentlichen Schlüssel in der Storage Box hinterlegen – eine der drei Varianten:</p>
      <fieldset class="form" style="margin-bottom:12px"><legend>A · Automatisch über einen Agent (empfohlen)</legend>
        ${online.length ? `<div class="row"><label>Agent<select id="sbAgent">${online.map((a) => `<option value="${a.id}">${esc(a.name)} (${osName(a.os)})</option>`).join("")}</select></label>
          <label>Passwort der Storage Box<input id="sbPw" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore data-bwignore></label></div>
          <span class="hint">Der Agent meldet sich einmalig mit dem Passwort an, hinterlegt den Schlüssel und legt das Repository an. Das Passwort wird nicht gespeichert. Vergessen? In der Hetzner Console unter „Passwort zurücksetzen“.</span>
          <button type="button" class="btn primary" id="sbGo" style="justify-self:start">Schlüssel hinterlegen &amp; Repository anlegen</button>`
          : `<span class="muted">Kein Agent online – Variante B oder C nutzen.</span>`}
      </fieldset>
      <fieldset style="margin-bottom:12px"><legend>B · Befehl auf einem beliebigen Rechner ausführen (Linux, macOS, Windows-PowerShell)</legend>${copyBtn(r.command)}
        <span class="hint">Fragt einmal nach dem Passwort der Storage Box. Danach das Ziel unter „Ziele“ mit <b>Testen</b> prüfen – dabei wird das Repository angelegt.</span></fieldset>
      <fieldset style="margin-bottom:12px"><legend>C · Öffentlichen Schlüssel von Hand eintragen</legend>${copyBtn(r.pubkey)}
        <span class="hint">z. B. beim Anlegen einer neuen Storage Box in der Hetzner Console als SSH-Key angeben, oder per SFTP an <code>.ssh/authorized_keys</code> der Storage Box anhängen.</span></fieldset>
      <fieldset><legend>Repository-Passwort – bitte in Bitwarden speichern</legend>
        <table><tr><td class="muted"><b>Repository-Passwort</b></td><td class="mono">${esc(r.repo_password)} <button class="btn sm" data-copy="${esc(r.repo_password)}">Kopieren</button></td></tr></table>
        <span class="hint">⚠️ Ohne das Repository-Passwort sind die Backups nicht wiederherstellbar. Es wird nur jetzt angezeigt (und steht im Notfall-Kit) – vor Variante A kopieren.</span></fieldset>
      <div class="foot"><button class="btn" onclick="closeModal();pages.targets()">Fertig</button></div>`, true);
    const go = $("#sbGo", b2);
    if (go) go.onclick = async () => {
      const pw = $("#sbPw", b2).value;
      if (!pw) return toast("Bitte das Passwort der Storage Box eingeben", true);
      try { const t = await api(`/api/storagebox-setups/${r.target_id}/agent-install`, { method: "POST", body: { agent_id: +$("#sbAgent", b2).value, password: pw } }); $("#sbPw", b2).value = ""; showRun(t.run_id); }
      catch (err) { toast(err.message, true); }
    };
  };
}

function restServerWizard(agents) {
  const body = modal("restic REST-Server einrichten", `<form class="form" id="rsf">
    <p class="muted" style="margin:0">Installiert einen restic REST-Server auf einem Linux-Rechner (z. B. einen Offsite-Server oder eine VM) und legt das passende Ziel hier gleich an. Zugangsdaten und Repository-Passwort werden automatisch erzeugt.</p>
    <div class="row"><label>Name des Ziels<input name="name" required placeholder="z. B. Offsite REST"></label>
      <label>Host / IP, unter der die Agents den Server erreichen<input name="host" required placeholder="z. B. 10.0.0.2"></label></div>
    <div class="row3"><label>Port<input name="port" type="number" value="8000" min="1" max="65535"></label>
      <label>Datenverzeichnis<input name="path" value="/srv/restic"></label>
      <label>Benutzer<input name="user" value="backup"></label></div>
    <label class="inline"><input type="checkbox" name="append_only"> Nur anhängen (Schutz gegen Löschen, z. B. durch Ransomware)</label>
    <span class="hint">Bei „Nur anhängen“ können die Agents keine alten Versionen löschen – die Aufbewahrung greift dann nicht und die Backups enden mit einer Warnung. Aufräumen muss dann direkt auf dem Server erfolgen.</span>
    <div class="err" id="rserr"></div>
    <div class="foot"><button type="button" class="btn" onclick="closeModal()">Abbrechen</button><button class="btn primary">Zugangsdaten erzeugen &amp; Ziel anlegen</button></div></form>`, true);
  $("#rsf", body).onsubmit = async (e) => {
    e.preventDefault(); const f = e.target;
    let r;
    try { r = await api("/api/restserver-setups", { method: "POST", body: { name: f.name.value, host: f.host.value, port: +f.port.value, path: f.path.value, user: f.user.value, append_only: f.append_only.checked } }); }
    catch (err) { $("#rserr", body).textContent = err.message; return; }
    const linux = agents.filter((a) => a.os === "linux");
    const b2 = modal("REST-Server installieren", `
      <p>✅ Ziel <b>${esc(f.name.value)}</b> wurde angelegt (<code>${esc(r.url)}</code>). Jetzt den Server auf <b>${esc(f.host.value)}</b> installieren – eine der drei Varianten:</p>
      <fieldset class="form" style="margin-bottom:12px"><legend>A · Automatisch über einen Agent auf diesem Rechner</legend>
        ${linux.length ? `<div class="row"><label>Agent auf ${esc(f.host.value)}<select id="rsAgent">${linux.map((a) => `<option value="${a.id}" ${a.ip === f.host.value.trim() || a.hostname === f.host.value.trim() ? "selected" : ""}>${esc(a.name)} – ${esc(a.ip || "")}${a.online ? "" : " (offline)"}</option>`).join("")}</select></label>
          <button type="button" class="btn primary" id="rsGo" style="align-self:end">Jetzt installieren</button></div>`
          : `<span class="muted">Kein Linux-Agent vorhanden. Wenn du auf dem Rechner auch sichern willst, erst einen Agent installieren – sonst Variante B nutzen.</span>`}
      </fieldset>
      <fieldset style="margin-bottom:12px"><legend>B · Befehl auf dem Rechner ausführen (Linux mit systemd, als root)</legend>${copyBtn(r.script)}<span class="hint">Link 7 Tage gültig. Erneut ausführen = Update. Entfernen: <code>… | sudo bash -s -- --uninstall</code></span></fieldset>
      <fieldset style="margin-bottom:12px"><legend>C · Als Docker-Container (z. B. auf der NAS)</legend>${copyBtn(r.docker)}
        <span class="hint">Oder als Stack (Dockhand/Portainer/Compose). Die <code>.htpasswd</code> wird vom Container beim Start geschrieben – im Compose-File ist jedes <code>$</code> bereits als <code>$$</code> geschrieben, bitte genau so übernehmen:</span>${copyBtn(r.compose)}</fieldset>
      <fieldset><legend>Zugangsdaten – bitte in Bitwarden speichern</legend>
        <table><tr><td class="muted">REST-Benutzer</td><td class="mono">${esc(r.user)}</td></tr>
        <tr><td class="muted">REST-Passwort</td><td class="mono">${esc(r.rest_password)} <button class="btn sm" data-copy="${esc(r.rest_password)}">Kopieren</button></td></tr>
        <tr><td class="muted"><b>Repository-Passwort</b></td><td class="mono">${esc(r.repo_password)} <button class="btn sm" data-copy="${esc(r.repo_password)}">Kopieren</button></td></tr></table>
        <span class="hint">⚠️ Ohne das Repository-Passwort sind die Backups nicht wiederherstellbar. Es wird nur jetzt angezeigt.</span>
        <span class="hint">ℹ️ Jeder Durchlauf dieses Assistenten erzeugt <b>neue</b> Zugangsdaten und ein neues Ziel. Auf dem REST-Server gilt danach nur noch das zuletzt erzeugte Passwort – ältere Ziele für denselben Server bitte löschen, sonst meldet restic <code>401 Unauthorized</code>.</span></fieldset>
      <div class="foot"><button class="btn" onclick="closeModal();pages.targets()">Fertig</button></div>`, true);
    const go = $("#rsGo", b2);
    if (go) go.onclick = async () => {
      try { const t = await api(`/api/restserver-setups/${r.token}/agent-install`, { method: "POST", body: { agent_id: +$("#rsAgent").value } }); showRun(t.run_id); }
      catch (err) { toast(err.message, true); }
    };
  };
}

function editTarget(t) {
  let type = t ? t.type : "local";
  const body = modal(t ? "Ziel bearbeiten" : "Neues Ziel", `<form class="form" id="tf">
    <label>Name<input name="name" value="${esc(t?.name || "")}" placeholder="z. B. Ugreen NAS" required></label>
    <div class="types">${Object.keys(TTYPE).map((k) => `<div class="t ${k === type ? "on" : ""}" data-type="${k}"><b>${TTYPE[k]}</b><span>${TYPE_SHORT[k]}</span></div>`).join("")}</div>
    <p class="hint" id="tinfo"></p>
    <div id="tfields" class="form"></div>
    <div class="err" id="terr"></div>
    <div class="foot"><button type="button" class="btn" onclick="closeModal()">Abbrechen</button><button class="btn primary">Speichern</button></div></form>`, true);
  const renderFields = () => {
    $$(".types .t", body).forEach((x) => x.classList.toggle("on", x.dataset.type === type));
    $("#tinfo", body).textContent = TYPE_INFO[type];
    const c = (t && t.type === type) ? t.config : {};
    let html = TARGET_FIELDS[type].map(([k, label, ph, req, kind]) => {
      const secret = ["repo_password", "ssh_key", "smb_password", "rest_password", "s3_secret_key"].includes(k);
      if (kind === "checkbox") return `<label class="inline"><input type="checkbox" name="${k}" ${c[k] ? "checked" : ""}> ${label}</label>`;
      const set = c[k + "_set"];
      const phx = secret && set ? "•••••• (gespeichert – leer lassen zum Beibehalten)" : ph;
      if (kind === "textarea") return `<label>${label}<textarea name="${k}" placeholder="${esc(phx)}" rows="5"></textarea><span class="hint">Schlüssel ohne Passphrase. Öffentlichen Schlüssel beim Ziel in <code>~/.ssh/authorized_keys</code> eintragen. Leer = Standard-Schlüssel des Agent-Benutzers.</span></label>`;
      const ac = secret ? 'autocomplete="new-password" data-lpignore="true" data-1p-ignore data-bwignore' : (["user", "rest_user", "smb_user", "s3_access_key"].includes(k) ? 'autocomplete="off" data-lpignore="true" data-1p-ignore data-bwignore' : "");
      return `<label>${label}<input name="${k}" type="${kind || "text"}" placeholder="${esc(phx)}" value="${secret ? "" : esc(c[k] || "")}" ${ac} ${req ? "required" : ""}></label>`;
    }).join("");
    if (type === "s3") html = `<label>Anbieter-Vorlage<select id="s3preset"><option value="">– auswählen, um Endpoint und Region einzutragen –</option>${S3_PRESETS.map((p, i) => `<option value="${i}">${esc(p[0])}</option>`).join("")}</select></label>` + html;
    if (type !== "rsync") {
      const set = c.repo_password_set;
      html += `<fieldset><legend>Verschlüsselung</legend><label>Repository-Passwort<input name="repo_password" type="password" ${set ? 'placeholder="•••••• (gespeichert – leer lassen zum Beibehalten)"' : "required"} autocomplete="new-password"></label>
        <span class="hint">⚠️ Ohne dieses Passwort sind die Backups <b>nicht wiederherstellbar</b>. Unbedingt zusätzlich in Bitwarden ablegen!</span>
        ${set ? "" : `<button type="button" class="btn sm" id="genpw" style="justify-self:start;align-self:flex-start">Sicheres Passwort erzeugen</button>`}</fieldset>`;
    }
    $("#tfields", body).innerHTML = html;
    const pre = $("#s3preset", body);
    if (pre) pre.onchange = () => { const p = S3_PRESETS[pre.value]; if (!p) return; body.querySelector("[name=s3_endpoint]").value = p[1]; body.querySelector("[name=s3_region]").value = p[2]; body.querySelector("[name=s3_path_style]").checked = !!p[3]; };
    const g = $("#genpw", body);
    if (g) g.onclick = () => {
      const a = new Uint8Array(24); crypto.getRandomValues(a);
      const pw = btoa(String.fromCharCode(...a)).replace(/[+/=]/g, "").slice(0, 32);
      const inp = $("[name=repo_password]", body); inp.value = pw; inp.type = "text";
    };
  };
  $$(".types .t", body).forEach((x) => x.onclick = () => { type = x.dataset.type; renderFields(); });
  renderFields();
  $("#tf", body).onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target); const config = {};
    for (const [k, v] of fd.entries()) if (k !== "name") config[k] = v;
    try {
      await api(t ? "/api/targets/" + t.id : "/api/targets", { method: t ? "PUT" : "POST", body: { name: fd.get("name"), type, config } });
      closeModal(); toast("Ziel gespeichert"); pages.targets();
    } catch (err) { $("#terr", body).textContent = err.message; }
  };
}

/* ------------------------------------------------------------ Jobs */
const PRESETS = [
  ["", "Nur manuell"], ["0 * * * *", "Stündlich"], ["0 */4 * * *", "Alle 4 Stunden"], ["30 12 * * *", "Täglich 12:30"],
  ["0 22 * * *", "Täglich 22:00"], ["0 2 * * *", "Täglich 02:00"], ["0 22 * * 1-5", "Werktags 22:00"], ["0 3 * * 0", "Sonntags 03:00"],
];
const DEFAULT_EXCL = {
  windows: ["*.tmp", "Thumbs.db", "$RECYCLE.BIN", "System Volume Information", "pagefile.sys", "hiberfil.sys", "C:\\Windows\\Temp"],
  linux: ["*.tmp", "/proc", "/sys", "/dev", "/run", "/tmp", "/var/tmp", "/var/cache/apt", "lost+found"],
  darwin: ["*.tmp", ".DS_Store", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd", "/Users/*/Library/Caches", "/Library/Caches", "/private/var/vm", "/private/tmp", "/System", "/Volumes"],
};
const DEFAULT_PATHS = { windows: ["C:\\Users", "D:\\Daten"], linux: ["/etc", "/home", "/root", "/opt"], darwin: ["/Users", "/private/etc", "/usr/local/etc"] };
const describeCron = (c) => {
  c = (c || "").trim();
  const pre = PRESETS.find((p) => p[0] === c);
  if (pre) return pre[1];
  if (!c) return "Nur manuell";
  const m = c.split(/\s+/);
  if (m.length === 5 && /^\d+$/.test(m[0])) {
    const DAYS = ["So", "Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
    const t = /^\d+$/.test(m[1]) ? `${m[1].padStart(2, "0")}:${m[0].padStart(2, "0")} Uhr` : null;
    const dow = (d) => d.split(",").map((x) => x.includes("-") ? x.split("-").map((y) => DAYS[+y]).join("–") : DAYS[+x]).join(", ");
    if (t && m[2] === "*" && m[3] === "*" && m[4] === "*") return `Täglich ${t}`;
    if (t && m[2] === "*" && m[3] === "*" && /^[0-7,\-]+$/.test(m[4])) return `${dow(m[4])} ${t}`;
    if (t && /^\d+$/.test(m[2]) && m[3] === "*" && m[4] === "*") return `Monatlich am ${m[2]}. um ${t}`;
    if (m[1] === "*" && m[2] === "*" && m[3] === "*" && m[4] === "*") return `Stündlich (Minute ${m[0]})`;
    if (/^\*\/\d+$/.test(m[1]) && m[2] === "*" && m[3] === "*" && m[4] === "*") return `Alle ${m[1].slice(2)} Stunden (Minute ${m[0]})`;
  }
  return `Cron: ${c}`;
};

pages.jobs = async () => {
  const main = $("#main");
  const load = async () => {
    const list = await api("/api/jobs");
    main.innerHTML = `<div class="head"><div><h1>Backup-Jobs</h1><div class="sub">Was, wann und wohin gesichert wird</div></div>
      <div class="actions">${isAdmin() ? `<button class="btn primary" id="addJ">+ Job anlegen</button>` : ""}</div></div>
      <div class="tbl-wrap">${list.length ? `<table><thead><tr><th>Letzter Lauf</th><th>Name</th><th>Agent → Ziel</th><th>Zeitplan</th><th>Nächster Lauf</th><th>Aufbewahrung</th><th></th></tr></thead><tbody>
      ${list.map((j) => {
        const vt = j.target_type !== "rsync" && isAdmin() ? `<button class="btn sm" data-verify="${j.id}" title="Zufällige Dateien testweise wiederherstellen und Repository prüfen">Wiederherstellung testen</button>` : "";
        const r = j.retention || {}; const ret = [["last", "letzte"], ["daily", "tägl."], ["weekly", "wöch."], ["monthly", "monatl."], ["yearly", "jährl."]].filter(([k]) => r[k]).map(([k, l]) => `${r[k]} ${l}`).join(", ") || "alle";
        const st = j.active_run ? badge(j.active_run.status) : j.last_run ? badge(j.last_run.status) : `<span class="badge">noch nie</span>`;
        return `<tr><td>${st}<div class="muted" style="font-size:12px">${j.last_run ? ago(j.last_run.finished) : ""}</div></td>
        <td><b>${esc(j.name)}</b>${j.enabled ? "" : ' <span class="tag">pausiert</span>'}<div class="muted mono" style="font-size:11.5px">${isDockerJob(j) ? `🐳 ${j.options.docker.groups.map((g) => `${esc(g.name)} <span class="muted">(${MODE[g.mode]})</span>`).join(", ")}` : esc(j.paths.join(", ")).slice(0, 90)}</div></td>
        <td>${esc(j.agent_name)} → ${esc(j.target_name)} <span class="tag">${TTYPE[j.target_type] || ""}</span></td>
        <td>${esc(describeCron(j.schedule || ""))}</td><td>${j.next_run ? fmtTime(j.next_run) : "–"}</td><td class="muted">${ret}</td>
        <td><div class="actions">${j.active_run ? `<button class="btn sm" onclick="showRun(${j.active_run.id})">Live</button>` : isAdmin() ? `<button class="btn sm primary" data-run="${j.id}">▶ Jetzt sichern</button>` : ""}
        ${isAdmin() ? `<button class="btn sm" data-edit="${j.id}">Bearbeiten</button><button class="btn sm" data-check="${j.id}">Prüfen</button>${vt}<button class="btn sm danger" data-del="${j.id}">Löschen</button>` : ""}</div></td></tr>`;
      }).join("")}</tbody></table>` : `<div class="empty">Noch kein Job. Voraussetzung: mindestens ein Agent und ein Ziel.</div>`}</div>`;
    if ($("#addJ")) $("#addJ").onclick = () => editJob(null);
    $$("[data-edit]").forEach((b) => b.onclick = () => editJob(list.find((j) => j.id == b.dataset.edit)));
    $$("[data-run]").forEach((b) => b.onclick = async () => {
      try { const r = await api(`/api/jobs/${b.dataset.run}/run`, { method: "POST" }); toast("Backup gestartet"); showRun(r.run_id); load(); } catch (e) { toast(e.message, true); }
    });
    $$("[data-check]").forEach((b) => b.onclick = async () => {
      if (!confirm("Integrität des Repositorys prüfen (restic check)? Das kann je nach Größe einige Minuten dauern.")) return;
      const r = await api("/api/tasks", { method: "POST", body: { kind: "check", job_id: +b.dataset.check, params: {} } }); showRun(r.run_id);
    });
    $$("[data-verify]").forEach((b) => b.onclick = async () => {
      if (!confirm("Wiederherstellungstest starten? restic liest 2 % der gespeicherten Daten und stellt 10 zufällige Dateien in einen Testordner auf dem Agent wieder her (danach gelöscht).")) return;
      try { const r = await api("/api/tasks", { method: "POST", body: { kind: "verify", job_id: +b.dataset.verify } }); showRun(r.run_id); } catch (e) { toast(e.message, true); }
    });
    $$("[data-del]").forEach((b) => b.onclick = async () => {
      const j = list.find((x) => x.id == b.dataset.del);
      if (!confirm(`Job „${j.name}“ löschen? Bereits gesicherte Daten bleiben auf dem Ziel erhalten.`)) return;
      await api("/api/jobs/" + j.id, { method: "DELETE" }); load();
    });
  };
  await load(); every(load, 6000);
};

function setupPicker(body, f) {
  const cache = new Map(); const pending = new Map();
  let cur = null, sep = "/", ent = null;
  const agentId = () => +f.agent_id.value;
  const key = (p) => agentId() + "|" + p;
  const paths = () => f.paths.value.split("\n").map((x) => x.trim()).filter(Boolean);
  async function fetchDir(p) {
    const k = key(p);
    if (pending.has(k)) return pending.get(k);
    const pr = (async () => {
      const t = await api(`/api/agents/${agentId()}/browse`, { method: "POST", body: { path: p } });
      const r = await waitRun(t.run_id);
      if (r.status !== "success") throw new Error((r.log || "").trim().split("\n").slice(-1)[0] || "Fehler");
      sep = r.result.sep || "/";
      cache.set(k, { entries: r.result.entries || [], parent: r.result.parent ?? null, full: true });
      for (const [cp, ents] of Object.entries(r.result.children || {})) if (!cache.has(key(cp))) cache.set(key(cp), { entries: ents, full: false });
      return cache.get(k);
    })();
    pending.set(k, pr);
    try { return await pr; } finally { pending.delete(k); }
  }
  function crumbs(p) {
    const el = $("#pkCrumbs", body);
    if (!p) { el.innerHTML = `<a data-p="">🖥 Laufwerke / Wurzel</a>`; }
    else if (sep === "\\") {
      const parts = p.split("\\").filter(Boolean); let acc = "";
      el.innerHTML = `<a data-p="">🖥</a>` + parts.map((x, i) => { acc = i === 0 ? x + "\\" : acc + (acc.endsWith("\\") ? "" : "\\") + x; return ` <span class="muted">›</span> <a data-p="${esc(acc)}">${esc(x)}</a>`; }).join("");
    } else {
      const parts = p.split("/").filter(Boolean);
      el.innerHTML = `<a data-p="/">⛁ Wurzel</a>` + parts.map((x, i) => ` <span class="muted">/</span> <a data-p="/${esc(parts.slice(0, i + 1).join("/"))}">${esc(x)}</a>`).join("");
    }
    $$("a", el).forEach((a) => a.onclick = () => open(a.dataset.p));
  }
  function draw() {
    if (!ent) return;
    const flt = $("#pkFilter", body).value.trim().toLowerCase();
    const have = new Set(paths());
    const list = flt ? ent.filter((e) => e.name.toLowerCase().includes(flt)) : ent;
    $("#pkList", body).innerHTML = list.length ? `<table><tbody>${list.map((e, i) => `<tr class="${e.type === "dir" ? "click" : ""}" data-i="${i}">
      <td>${e.type === "dir" ? "📁" : "📄"} ${esc(e.name)}</td><td class="muted">${e.type === "file" && e.size ? fmtBytes(e.size) : ""}</td>
      <td class="actions">${have.has(e.path) ? `<span class="tag">✓ ausgewählt</span>` : `<button type="button" class="btn sm" data-add="${i}">+ Hinzufügen</button>`}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${flt ? "Keine Treffer" : "Leer"}</div>`;
    $$("[data-i]", body).forEach((tr) => tr.onclick = (ev) => { if (ev.target.closest("button")) return; const e = list[tr.dataset.i]; if (e.type === "dir") open(e.path); });
    $$("[data-add]", body).forEach((b) => b.onclick = () => { const e = list[b.dataset.add]; f.paths.value = [...paths(), e.path].join("\n"); draw(); });
  }
  async function open(p) {
    cur = p; $("#pkFilter", body).value = "";
    const c = cache.get(key(p));
    if (c) {
      ent = c.entries; crumbs(p); draw();
      if (!c.full || ent.some((e) => e.type === "dir" && !cache.has(key(e.path)))) fetchDir(p).then((x) => { if (cur === p) { ent = x.entries; draw(); } }).catch(() => {});
      return;
    }
    ent = null; crumbs(p);
    $("#pkList", body).innerHTML = `<span class="spinner"></span> Frage Agent …`;
    try { const x = await fetchDir(p); if (cur === p) { ent = x.entries; crumbs(p); draw(); } }
    catch (e) { if (cur === p) $("#pkList", body).innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  }
  $("#pkFilter", body).oninput = draw;
  $("#pkClose", body).onclick = () => $("#picker", body).classList.add("hidden");
  f.agent_id.addEventListener("change", () => { if (!$("#picker", body).classList.contains("hidden")) open(""); });
  f.paths.addEventListener("input", () => draw());
  $("#pickBtn", body).onclick = () => { $("#picker", body).classList.remove("hidden"); open(cur ?? ""); $("#picker", body).scrollIntoView({ behavior: "smooth", block: "nearest" }); };
}

async function editJob(j) {
  const [agents, targets] = await Promise.all([api("/api/agents"), api("/api/targets")]);
  if (!agents.length) return toast("Zuerst einen Agent hinzufügen", true);
  if (!targets.length) return toast("Zuerst ein Ziel anlegen", true);
  const o = j?.options || {}; const r = j?.retention || { last: 7, daily: 14, weekly: 8, monthly: 12, yearly: 2 };
  const dk = o.docker || null;
  const sched = j ? j.schedule || "" : "0 22 * * *";
  const isPreset = PRESETS.some((p) => p[0] === sched);
  const body = modal(j ? "Job bearbeiten" : "Neuer Backup-Job", `<form class="form" id="jf">
    <div class="row"><label>Name<input name="name" value="${esc(j?.name || "")}" placeholder="z. B. Fileserver Daten" required></label>
      <label class="inline" style="align-self:end"><input type="checkbox" name="enabled" ${!j || j.enabled ? "checked" : ""}> Job aktiv</label></div>
    <div class="row"><label>Was sichern?<select name="src"><option value="files">📁 Dateien und Ordner</option><option value="docker" ${dk ? "selected" : ""}>🐳 Docker-Container und Stacks</option></select></label><div></div></div>
    <div class="row"><label>Agent (Quelle)<select name="agent_id">${agents.map((a) => `<option value="${a.id}" data-os="${a.os}" ${j?.agent_id === a.id ? "selected" : ""}>${esc(a.name)} – ${osName(a.os)}${a.docker ? " · Docker" : ""}${a.online ? "" : " (offline)"}</option>`).join("")}</select></label>
      <label>Ziel<select name="target_id">${targets.map((t) => `<option value="${t.id}" data-type="${t.type}" ${j?.target_id === t.id ? "selected" : ""}>${esc(t.name)} – ${TTYPE[t.type]}</option>`).join("")}</select></label></div>
    <div class="row"><label id="pathsL">Zu sichernde Pfade (einer pro Zeile)<textarea name="paths" rows="5">${esc((j?.paths || []).join("\n"))}</textarea>
      <button type="button" class="btn sm" id="pickBtn" style="align-self:flex-start">📁 Ordner auf dem Agent durchsuchen …</button></label>
      <label>Ausschlüsse (einer pro Zeile, Muster erlaubt)<textarea name="excludes" rows="5">${esc((j?.excludes || []).join("\n"))}</textarea>
      <button type="button" class="btn sm" id="defEx" style="align-self:flex-start">Standard-Ausschlüsse einfügen</button></label></div>
    <fieldset id="picker" class="hidden"><legend>Ordner auswählen</legend>
      <div class="head" style="margin:0"><div class="crumbs" id="pkCrumbs" style="margin:0"></div>
        <div class="actions"><input id="pkFilter" placeholder="Filtern …" style="width:180px"><button type="button" class="btn sm" id="pkClose">Schließen</button></div></div>
      <div id="pkList" style="max-height:340px;overflow-y:auto"></div>
      <span class="hint">Klick auf einen Ordner öffnet ihn, <b>+ Hinzufügen</b> übernimmt den Pfad in die Liste oben. Der Agent muss online sein.</span>
    </fieldset>
    <fieldset id="dockerBox" class="hidden"><legend>Container und Stacks</legend>
      <div id="dkList"></div>
      <div class="row3" style="margin-top:10px"><label class="inline"><input type="checkbox" name="dk_ro" ${dk && dk.skip_readonly === false ? "" : "checked"}> Schreibgeschützt eingebundene Ordner auslassen (z. B. Filmarchiv)</label>
        <label class="inline"><input type="checkbox" name="dk_dbfiles" ${dk?.include_db_files ? "checked" : ""}> Bei Dump zusätzlich die Datenbank-Dateien sichern</label>
        <label>Höchstens angehalten (Minuten)<input type="number" name="dk_max" min="5" max="1440" value="${dk?.max_stop_min || 60}"></label></div>
      <span class="hint"><b>Laufen lassen</b>: Dateien werden im laufenden Betrieb gesichert – gut für Konfiguration, Fotos, Dokumente. <b>Anhalten</b>: der Stack wird nur für die Dauer seiner eigenen Sicherung gestoppt und danach garantiert wieder gestartet (auch bei Fehler oder Abbruch). <b>Datenbank-Dump</b>: PostgreSQL und MariaDB/MySQL werden per Dump im laufenden Betrieb sauber gesichert – kein Ausfall; klappt der Dump nicht, wird der Stack stattdessen kurz angehalten. Jeder Stack bekommt eine eigene Version, inkl. compose.yaml und Container-Konfiguration.</span>
    </fieldset>
    <fieldset><legend>Zeitplan</legend>
      <div class="row"><label>Wann<select id="preset">${PRESETS.map((p) => `<option value="${p[0]}" ${p[0] === sched ? "selected" : ""}>${p[1]}</option>`).join("")}<option value="custom" ${isPreset ? "" : "selected"}>Eigener Cron-Ausdruck …</option></select></label>
      <label>Cron-Ausdruck<input name="schedule" value="${esc(sched)}" placeholder="Min Std Tag Monat Wochentag"><span class="hint">z. B. <code>15 21 * * 1-5</code> = werktags 21:15 (Zeitzone des Servers)</span></label></div>
    </fieldset>
    <fieldset><legend>Aufbewahrung (Versionen)</legend>
      <div class="row6">${[["last", "Letzte"], ["hourly", "Stündlich"], ["daily", "Täglich"], ["weekly", "Wöchentlich"], ["monthly", "Monatlich"], ["yearly", "Jährlich"]].map(([k, l]) => `<label>${l}<input type="number" min="0" name="ret_${k}" value="${r[k] || 0}"></label>`).join("")}</div>
      <span class="hint">Beispiel 7/0/14/8/12/2: die letzten 7, je einen pro Tag für 14 Tage, pro Woche für 8 Wochen, pro Monat für 1 Jahr, pro Jahr für 2 Jahre. Alles 0 = nichts löschen. Dank Deduplizierung kosten viele Versionen kaum Platz.</span>
    </fieldset>
    <fieldset><legend>Optionen</legend>
      <div class="row3">
        <label class="inline"><input type="checkbox" name="vss" ${o.vss !== false ? "checked" : ""}> VSS-Schattenkopie (Windows, geöffnete Dateien)</label>
        <label class="inline"><input type="checkbox" name="exclude_caches" ${o.exclude_caches !== false ? "checked" : ""}> Cache-Ordner auslassen</label>
        <label class="inline"><input type="checkbox" name="one_file_system" ${o.one_file_system ? "checked" : ""}> Nur ein Dateisystem (Linux, macOS)</label>
      </div>
      <div class="row3"><label>Bandbreite begrenzen (KB/s, 0 = unbegrenzt)<input type="number" min="0" name="bwlimit_kb" value="${o.bwlimit_kb || 0}"></label>
        <label>Begrenzung gilt von<input type="time" name="bw_start" value="${esc(o.bw_start || "")}"></label>
        <label>bis<input type="time" name="bw_end" value="${esc(o.bw_end || "")}"></label></div>
      <span class="hint" id="bwHint"></span>
      <div class="row"><label>Kompression (restic)<select name="compression">${["auto", "max", "off"].map((c) => `<option ${o.compression === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
        <label>Automatischer Wiederherstellungstest<select name="verify">${[["monthly", "Monatlich (empfohlen)"], ["weekly", "Wöchentlich"], ["off", "Aus"]].map(([k, l]) => `<option value="${k}" ${(o.verify || "monthly") === k ? "selected" : ""}>${l}</option>`).join("")}</select>
        <span class="hint">Läuft direkt nach einem geplanten Backup, wenn fällig. Nur restic-Ziele.</span></label></div>
      <div class="row"><label>Befehl vorher (z. B. DB-Dump)<input name="pre_cmd" value="${esc(o.pre_cmd || "")}" placeholder="mysqldump --all-databases > /var/backups/db.sql"></label>
        <label>Befehl nachher<input name="post_cmd" value="${esc(o.post_cmd || "")}"></label></div>
    </fieldset>
    <div class="err" id="jerr"></div>
    <div class="foot"><button type="button" class="btn" onclick="closeModal()">Abbrechen</button><button class="btn primary">Speichern</button></div></form>`, true);
  const f = $("#jf", body);
  const curOs = () => { const o = f.agent_id.selectedOptions[0]?.dataset.os; return o === "windows" || o === "darwin" ? o : "linux"; };
  if (!j) f.paths.value = DEFAULT_PATHS[curOs()].join("\n");
  f.agent_id.onchange = () => { if (!j) f.paths.value = DEFAULT_PATHS[curOs()].join("\n"); };
  $("#defEx", body).onclick = () => {
    const cur = f.excludes.value.split("\n").map((x) => x.trim()).filter(Boolean);
    f.excludes.value = [...new Set([...cur, ...DEFAULT_EXCL[curOs()]])].join("\n");
  };
  setupPicker(body, f);
  // ---- Docker-Auswahl
  const dkSel = new Map((dk?.groups || []).map((g) => [g.name, g.mode]));
  let dkGroups = null;
  const drawDocker = () => {
    const box = $("#dkList", body);
    const groups = [...(dkGroups || [])];
    for (const name of dkSel.keys()) if (!groups.some((g) => g.name === name)) groups.push({ name, kind: "?", containers: [], missing: true });
    if (!groups.length) { box.innerHTML = `<div class="empty">Keine Container gefunden.</div>`; return; }
    box.innerHTML = `<table class="compact dk"><thead><tr><th style="width:28px"></th><th>Stack / Container</th><th>Container</th><th>Daten</th><th style="width:190px">Sicherung</th></tr></thead><tbody>
      ${groups.map((g, i) => {
        const dbs = g.containers.filter((c) => c.db && c.db !== "cache");
        const locked = g.containers.some((c) => c.server || c.self);
        const ms = g.containers.flatMap((c) => c.mounts.filter((m) => !m.skip).map((m) => ({ ...m, c: c.name })));
        const bad = ms.filter((m) => !m.reachable);
        const def = dbs.length ? "dump" : "running";
        if (locked && dkSel.has(g.name)) dkSel.set(g.name, "running");
        const mode = locked ? "running" : dkSel.get(g.name) || def;
        return `<tr><td><input type="checkbox" data-g="${i}" ${dkSel.has(g.name) ? "checked" : ""}></td>
          <td><b>${esc(g.name)}</b> ${g.missing ? '<span class="tag warn">nicht mehr vorhanden</span>' : `<span class="tag">${g.kind === "compose" ? "Stack" : "Container"}</span>`}
            ${g.workdir ? `<div class="muted mono" style="font-size:11px">${g.workdir_resolved ? "compose: " + esc(g.workdir_resolved) : "⚠ compose-Ordner nicht gefunden"}</div>` : ""}</td>
          <td>${g.containers.map((c) => `<div style="font-size:12.5px">${c.state === "running" ? "🟢" : "⚪"} ${esc(c.name)}${c.db && c.db !== "cache" ? ` <span class="tag">${c.db === "postgres" ? "PostgreSQL" : c.db === "mysql" ? "MariaDB/MySQL" : "MongoDB"}</span>` : ""}${c.server ? ' <span class="tag">BBS-Server</span>' : ""}${c.self ? ' <span class="tag">dieser Agent</span>' : ""}</div>`).join("")}</td>
          <td>${ms.length ? `<details><summary>${ms.length} Ordner${bad.length ? ` <span style="color:var(--warn)">· ${bad.length} nicht erreichbar</span>` : ""}</summary>
            ${ms.map((m) => `<div class="mono" style="font-size:11px">${m.reachable ? "" : "⚠ "}${esc(m.source)}${m.rw ? "" : " (nur lesen)"}</div>`).join("")}</details>` : '<span class="muted">–</span>'}</td>
          <td><select data-m="${i}" ${locked ? "disabled" : ""}>${["running", "stop", "dump"].map((k) => `<option value="${k}" ${mode === k ? "selected" : ""} ${k === "dump" && !dbs.length ? "disabled" : ""}>${MODE[k][0].toUpperCase() + MODE[k].slice(1)}</option>`).join("")}</select>
            ${locked ? '<div class="hint">läuft immer weiter</div>' : ""}</td></tr>`;
      }).join("")}</tbody></table>
      ${groups.some((g) => g.containers.some((c) => c.mounts.some((m) => !m.skip && !m.reachable))) ? `<div class="hint" style="color:var(--warn)">⚠ Einige Ordner sind für den Agent nicht erreichbar. Läuft er als Container, diese Ordner (oder <code>/:/host</code> mit <code>BBS_HOST_ROOT=/host</code>) einbinden.</div>` : ""}`;
    $$("[data-g]", box).forEach((cb) => cb.onchange = () => { const g = groups[cb.dataset.g]; cb.checked ? dkSel.set(g.name, $(`[data-m="${cb.dataset.g}"]`, box).value) : dkSel.delete(g.name); });
    $$("[data-m]", box).forEach((sel) => sel.onchange = () => { const g = groups[sel.dataset.m]; if (dkSel.has(g.name)) dkSel.set(g.name, sel.value); });
  };
  const loadDocker = async () => {
    const box = $("#dkList", body); const a = agents.find((x) => x.id === +f.agent_id.value);
    if (a && !a.docker) { box.innerHTML = `<div class="hint" style="color:var(--warn)">Auf <b>${esc(a.name)}</b> ist kein Docker erreichbar. Für Docker-Hosts wie die NAS den Agent als Container installieren (Agents → Agent hinzufügen → Docker).</div>`; dkGroups = []; if (dkSel.size) drawDocker(); return; }
    box.innerHTML = `<span class="spinner"></span> Frage <b>${esc(a?.name || "")}</b> nach Containern …`;
    try {
      const t = await api(`/api/agents/${a.id}/docker`, { method: "POST" });
      const r = await waitRun(t.run_id);
      if (r.status !== "success") throw new Error((r.log || "").trim().split("\n").slice(-1)[0]);
      dkGroups = r.result.groups || []; drawDocker();
    } catch (e) { box.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  };
  const srcUpd = () => {
    const d = f.src.value === "docker";
    $("#pathsL", body).classList.toggle("hidden", d); $("#pickBtn", body).classList.toggle("hidden", d);
    $("#dockerBox", body).classList.toggle("hidden", !d);
    if (d) $("#picker", body).classList.add("hidden");
    if (d && dkGroups === null) loadDocker();
  };
  f.src.onchange = srcUpd;
  f.agent_id.addEventListener("change", () => { dkGroups = null; if (f.src.value === "docker") loadDocker(); });
  srcUpd();
  const bwHint = () => {
    const kb = +f.bwlimit_kb.value || 0, a = f.bw_start.value, b = f.bw_end.value;
    $("#bwHint", body).innerHTML = !kb ? "Keine Begrenzung. Tipp: z. B. 2000 KB/s ≈ 16 Mbit/s, damit ein Backup über VPN tagsüber nicht die Leitung belegt."
      : `≈ ${(kb * 8 / 1000).toFixed(1).replace(".", ",")} Mbit/s – ${a && b ? `nur von <b>${esc(a)}</b> bis <b>${esc(b)}</b> Uhr${a > b ? " (über Mitternacht)" : ""}, sonst volle Geschwindigkeit. Maßgeblich ist die Startzeit des Backups (Zeitzone des Servers).` : "immer (kein Zeitfenster gesetzt)."}`;
  };
  ["bwlimit_kb", "bw_start", "bw_end"].forEach((k) => f[k].addEventListener("input", bwHint)); bwHint();
  $("#preset", body).onchange = (e) => { if (e.target.value !== "custom") f.schedule.value = e.target.value; else f.schedule.focus(); };
  f.onsubmit = async (e) => {
    e.preventDefault();
    const ret = {}; ["last", "hourly", "daily", "weekly", "monthly", "yearly"].forEach((k) => (ret[k] = +f["ret_" + k].value || 0));
    const tt = f.target_id.selectedOptions[0].dataset.type;
    if (tt === "rsync" && curOs() === "windows" && !confirm("rsync-Ziele funktionieren nur mit Linux-Agents (oder installiertem cwRsync). Trotzdem speichern?")) return;
    const payload = {
      name: f.name.value, enabled: f.enabled.checked, agent_id: +f.agent_id.value, target_id: +f.target_id.value,
      paths: f.paths.value, excludes: f.excludes.value, schedule: f.schedule.value, retention: ret,
      options: { vss: f.vss.checked, exclude_caches: f.exclude_caches.checked, one_file_system: f.one_file_system.checked, bwlimit_kb: +f.bwlimit_kb.value || 0, bw_start: f.bw_start.value, bw_end: f.bw_end.value, compression: f.compression.value, verify: f.verify.value, pre_cmd: f.pre_cmd.value, post_cmd: f.post_cmd.value },
    };
    if (f.src.value === "docker") {
      if (!dkSel.size) { $("#jerr", body).textContent = "Bitte mindestens einen Stack oder Container ankreuzen."; return; }
      payload.paths = "";
      payload.options.docker = { groups: [...dkSel].map(([name, mode]) => ({ name, mode })), skip_readonly: f.dk_ro.checked, include_db_files: f.dk_dbfiles.checked, max_stop_min: +f.dk_max.value || 60 };
    } else if (!f.paths.value.trim()) { $("#jerr", body).textContent = "Bitte mindestens einen Pfad angeben."; return; }
    try { await api(j ? "/api/jobs/" + j.id : "/api/jobs", { method: j ? "PUT" : "POST", body: payload }); closeModal(); toast("Job gespeichert"); pages.jobs(); }
    catch (err) { $("#jerr", body).textContent = err.message; }
  };
}

/* ------------------------------------------------------------ Verlauf */
pages.runs = async () => {
  const main = $("#main");
  const [jobs, agents] = await Promise.all([api("/api/jobs"), api("/api/agents")]);
  const filt = state.runFilter || (state.runFilter = { job_id: "", agent_id: "", status: "", kind: "" });
  main.innerHTML = `<div class="head"><div><h1>Verlauf</h1><div class="sub">Alle Backups, Wiederherstellungen und Prüfungen</div></div>
    <div class="actions">
      <select id="fj"><option value="">Alle Jobs</option>${jobs.map((j) => `<option value="${j.id}">${esc(j.name)}</option>`).join("")}</select>
      <select id="fa"><option value="">Alle Agents</option>${agents.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("")}</select>
      <select id="fk"><option value="">Alle Arten</option>${["backup", "restore", "check"].map((k) => `<option value="${k}">${KIND[k]}</option>`).join("")}</select>
      <select id="fs"><option value="">Alle Status</option>${Object.keys(STATUS).map((k) => `<option value="${k}">${STATUS[k]}</option>`).join("")}</select>
    </div></div><div class="tbl-wrap" id="rt"></div>`;
  $("#fj").value = filt.job_id; $("#fa").value = filt.agent_id; $("#fs").value = filt.status; $("#fk").value = filt.kind;
  const load = async () => {
    const qs = new URLSearchParams(Object.entries(filt).filter(([, v]) => v)).toString();
    $("#rt").innerHTML = runsTable(await api("/api/runs?limit=200&" + qs));
  };
  [["#fj", "job_id"], ["#fa", "agent_id"], ["#fs", "status"], ["#fk", "kind"]].forEach(([s, k]) => ($(s).onchange = (e) => { filt[k] = e.target.value; load(); }));
  await load(); every(load, 6000, { live: true });
};

/* ------------------------------------------------------------ Wiederherstellen */
async function waitRun(id, onTick) {
  for (let i = 0; i < 600; i++) {
    const r = await api("/api/runs/" + id);
    if (onTick) onTick(r);
    if (!["queued", "running"].includes(r.status)) return r;
    await new Promise((res) => setTimeout(res, i < 40 ? 300 : 1200));
  }
  throw new Error("Zeitüberschreitung – ist der Agent online?");
}

pages.restore = async () => {
  const main = $("#main");
  const jobs = await api("/api/jobs");
  const agents = await api("/api/agents");
  const rs = { job: null, snaps: [], snap: null, path: "/", sel: new Map() };
  main.innerHTML = `<div class="head"><div><h1>Wiederherstellen</h1><div class="sub">Dateien und Ordner aus einer älteren Version zurückholen</div></div></div>
    <div class="steps"><span class="on" id="s1">1 · Job wählen</span><span id="s2">2 · Version wählen</span><span id="s3">3 · Dateien wählen</span><span id="s4">4 · Wiederherstellen</span></div>
    <div class="card" id="rarea">${jobs.length ? `<div class="form"><div class="row"><label>Backup-Job<select id="rj"><option value="">– bitte wählen –</option>${jobs.map((j) => `<option value="${j.id}">${esc(j.name)} (${esc(j.agent_name)} → ${esc(j.target_name)})</option>`).join("")}</select></label>
      <label>Zugriff auf die Backups über Agent<select id="rvia" disabled></select><span class="hint">Standard ist der gesicherte Rechner. Ist er nicht mehr verfügbar (Defekt, Verlust), einen anderen Agent wählen – er liest die Backups direkt vom Ziel.</span></label></div>
      <div id="rwarn"></div></div>` : `<div class="empty">Noch keine Jobs vorhanden.</div>`}</div>
    <div id="rmore"></div>`;
  const step = (n) => [1, 2, 3, 4].forEach((i) => $("#s" + i).classList.toggle("on", i <= n));
  const more = $("#rmore");
  const sel = $("#rj"); if (!sel) return;

  const via = $("#rvia");
  const viaAgent = () => agents.find((a) => a.id === rs.via) || {};
  sel.onchange = () => {
    rs.job = jobs.find((j) => j.id == sel.value); rs.sel.clear();
    if (!rs.job) { more.innerHTML = ""; via.disabled = true; via.innerHTML = ""; $("#rwarn").innerHTML = ""; return; }
    const own = agents.find((a) => a.id === rs.job.agent_id);
    const online = agents.filter((a) => a.online && a.enabled);
    const sameOs = online.find((a) => own && a.os === own.os);
    rs.via = own && own.online ? own.id : (sameOs || online[0] || own || {}).id;
    via.innerHTML = agents.map((a) => `<option value="${a.id}" ${a.id === rs.via ? "selected" : ""}>${esc(a.name)}${a.id === rs.job.agent_id ? " (gesicherter Rechner)" : ""}${a.online ? "" : " – offline"}</option>`).join("");
    via.disabled = false;
    loadSnaps();
  };
  via.onchange = () => { rs.via = +via.value; rs.sel.clear(); loadSnaps(); };

  async function loadSnaps() {
    step(2);
    const own = agents.find((a) => a.id === rs.job.agent_id);
    const va = viaAgent();
    $("#rwarn").innerHTML = (own && !own.online && va.id !== own.id) ? `<div class="hint" style="color:var(--warn)">⚠️ Der gesicherte Rechner <b>${esc(own.name)}</b> ist offline – Zugriff erfolgt über <b>${esc(va.name)}</b>.</div>`
      : !va.online ? `<div class="hint" style="color:var(--bad)">⚠️ <b>${esc(va.name || "?")}</b> ist offline. Bitte oben einen erreichbaren Agent wählen.</div>` : "";
    if (!va.online) { more.innerHTML = ""; return; }
    more.innerHTML = `<div class="card" style="margin-top:14px"><span class="spinner"></span> Lade Versionen über Agent <b>${esc(va.name)}</b> …</div>`;
    try {
      const t = await api("/api/tasks", { method: "POST", body: { kind: "snapshots", job_id: rs.job.id, agent_id: rs.via } });
      const r = await waitRun(t.run_id);
      if (r.status !== "success") throw new Error((r.log || "").trim().split("\n").slice(-2).join(" "));
      rs.snaps = (r.result || []).sort((a, b) => new Date(b.time) - new Date(a.time));
      renderSnaps();
    } catch (e) { more.innerHTML = `<div class="card err" style="margin-top:14px">Versionen konnten nicht geladen werden: ${esc(e.message)}</div>`; }
  }

  function renderSnaps() {
    more.innerHTML = `<div class="tbl-wrap" style="margin-top:14px">${rs.snaps.length ? `<table><thead><tr><th>Zeitpunkt</th><th>ID</th><th>Pfade</th><th>Dateien</th><th>Größe</th><th></th></tr></thead><tbody>
      ${rs.snaps.map((s, i) => `<tr class="click" data-i="${i}"><td><b>${fmtTime(s.time)}</b></td><td class="mono">${esc(s.short_id)}</td><td class="mono" style="font-size:11.5px">${stackOf(s) ? `<span class="tag">🐳 ${esc(stackOf(s))}</span> ` : ""}${esc((s.paths || []).filter((p) => !p.includes("docker-dumps")).join(", "))}</td>
      <td>${s.summary?.total_files_processed ?? "–"}</td><td>${s.summary ? fmtBytes(s.summary.total_bytes_processed) : "–"}</td><td class="actions"><button class="btn sm">Öffnen →</button></td></tr>`).join("")}
      </tbody></table>` : `<div class="empty">Für diesen Job gibt es noch keine Versionen.</div>`}</div>`;
    $$("tr[data-i]", more).forEach((tr) => tr.onclick = () => { rs.snap = rs.snaps[tr.dataset.i]; rs.sel.clear(); more.innerHTML = ""; browse("/"); });
  }

  // Cache: Pfad -> Einträge. Der Agent liefert pro Abruf auch die Unterordner mit,
  // dadurch öffnen sich die meisten Ordner ohne Wartezeit.
  const lsCache = new Map(); const pending = new Map();
  const ckey = (p) => rs.snap.id + "|" + p;
  async function fetchLs(p) {
    const k = ckey(p);
    if (pending.has(k)) return pending.get(k);
    const pr = (async () => {
      const t = await api("/api/tasks", { method: "POST", body: { kind: "ls", job_id: rs.job.id, agent_id: rs.via, params: { snapshot: rs.snap.id, path: p } } });
      const r = await waitRun(t.run_id);
      if (r.status !== "success") throw new Error((r.log || "").trim().split("\n").slice(-2).join(" "));
      lsCache.set(k, { entries: r.result?.entries || [], full: true });
      for (const [cp, ents] of Object.entries(r.result?.children || {})) if (!lsCache.has(ckey(cp))) lsCache.set(ckey(cp), { entries: ents, full: false });
      return lsCache.get(k);
    })();
    pending.set(k, pr);
    try { return await pr; } finally { pending.delete(k); }
  }

  async function browse(p) {
    rs.path = p; step(3);
    const parts = p.split("/").filter(Boolean);
    if (!$("#lsCard")) {
      more.innerHTML = `<div class="card" style="margin-top:14px" id="lsCard">
        <div class="head" style="margin-bottom:8px"><div><b>Version ${fmtTime(rs.snap.time)}</b> <span class="mono muted">${esc(rs.snap.short_id)}</span></div>
          <div class="actions"><input id="lsFilter" placeholder="Filtern …" style="width:200px"><button class="btn sm" id="back">← Andere Version</button></div></div>
        <div class="crumbs" id="crumbs"></div><div id="ls"></div></div><div id="rsel"></div>`;
      $("#back").onclick = () => { step(2); renderSnaps(); };
      $("#lsFilter").oninput = () => draw();
      renderSel();
    }
    $("#crumbs").innerHTML = `<a data-p="/">⛁ Wurzel</a>${parts.map((x, i) => ` <span class="muted">/</span> <a data-p="/${parts.slice(0, i + 1).join("/")}">${esc(x)}</a>`).join("")}`;
    $$("#crumbs a").forEach((a) => a.onclick = () => browse(a.dataset.p));
    $("#lsFilter").value = "";
    let ent = null;
    const draw = () => {
      if (rs.path !== p || !ent) return;
      const f = $("#lsFilter").value.trim().toLowerCase();
      const list = f ? ent.filter((e) => e.name.toLowerCase().includes(f)) : ent;
      const allSel = list.length && list.every((e) => rs.sel.has(e.path));
      $("#ls").innerHTML = list.length ? `<table><thead><tr><th style="width:30px"><input type="checkbox" id="selAll" title="Alle auswählen" ${allSel ? "checked" : ""}></th><th>Name</th><th>Größe</th><th>Geändert</th></tr></thead><tbody>
        ${list.map((e, i) => `<tr class="${e.type === "dir" ? "click" : ""}" data-row="${i}"><td><input type="checkbox" data-c="${i}" ${rs.sel.has(e.path) ? "checked" : ""}></td>
        <td>${e.type === "dir" ? `📁 <b>${esc(e.name)}</b>` : `📄 ${esc(e.name)}`}</td>
        <td>${e.type === "dir" ? "" : fmtBytes(e.size)}</td><td class="muted">${fmtTime(e.mtime)}</td></tr>`).join("")}</tbody></table>`
        : `<div class="empty">${f ? "Keine Treffer" : "Leeres Verzeichnis"}</div>`;
      $$("[data-row]", more).forEach((tr) => tr.onclick = (ev) => {
        const e = list[tr.dataset.row];
        if (ev.target.matches("input")) return;
        if (e.type === "dir") browse(e.path); else { const c = $("input", tr); c.checked = !c.checked; c.onchange(); }
      });
      $$("[data-c]", more).forEach((c) => c.onchange = () => { const e = list[c.dataset.c]; c.checked ? rs.sel.set(e.path, e.type) : rs.sel.delete(e.path); updateSel(); });
      const sa = $("#selAll"); if (sa) sa.onchange = () => { list.forEach((e) => sa.checked ? rs.sel.set(e.path, e.type) : rs.sel.delete(e.path)); draw(); updateSel(); };
    };
    const cached = lsCache.get(ckey(p));
    if (cached) {
      ent = cached.entries; draw();
      // vorab geladene Ordner im Hintergrund vervollständigen (Unterordner der nächsten Ebene)
      if (!cached.full || ent.some((e) => e.type === "dir" && !lsCache.has(ckey(e.path)))) {
        fetchLs(p).then((c) => { if (rs.path === p) { ent = c.entries; draw(); } }).catch(() => {});
      }
      return;
    }
    $("#ls").innerHTML = `<span class="spinner"></span> Lese Verzeichnis … <span class="muted">(beim ersten Öffnen einer Version wird der Inhalt einmal eingelesen, danach geht es sofort)</span>`;
    try { const c = await fetchLs(p); ent = c.entries; draw(); }
    catch (e) { if (rs.path === p) $("#ls").innerHTML = `<div class="err">${esc(e.message)}</div>`; }
  }

  function updateSel() {
    const el = $("#selList"); if (!el) return;
    el.innerHTML = rs.sel.size ? `<b>${rs.sel.size} ausgewählt:</b> ` + [...rs.sel.keys()].slice(0, 30).map((p) => `<span class="tag mono">${esc(p)} <a data-un="${esc(p)}" style="cursor:pointer">×</a></span>`).join("") + (rs.sel.size > 30 ? ` <span class="muted">… und ${rs.sel.size - 30} weitere</span>` : "") + ` <a id="clrSel" style="cursor:pointer">Auswahl leeren</a>`
      : `<span class="muted">Nichts ausgewählt → <b>gesamte Version</b> wird wiederhergestellt.</span>`;
    $$("[data-un]", el).forEach((a) => a.onclick = () => { rs.sel.delete(a.dataset.un); updateSel(); browse(rs.path); });
    const c = $("#clrSel"); if (c) c.onclick = () => { rs.sel.clear(); updateSel(); browse(rs.path); };
  }

  function renderSel() {
    const isWin = (agents.find((a) => a.id === rs.via) || {}).os === "windows";
    $("#rsel").innerHTML = `<div class="card" style="margin-top:14px"><h3>Wiederherstellen</h3><div class="form">
      <div id="selList"></div>
      <div class="row"><label>Auf Agent<select id="ragent">${agents.map((a) => `<option value="${a.id}" ${a.id === rs.via ? "selected" : ""}>${esc(a.name)}${a.online ? "" : " (offline)"}</option>`).join("")}</select></label>
      <label>Wohin<select id="rmode"><option value="alt">In einen anderen Ordner (sicher)</option><option value="orig">An den Originalort (überschreibt!)</option></select></label></div>
      <span class="hint">Tipp bei Geräteverlust: Nichts auswählen, als Agent das Ersatz- oder Exportsystem wählen und „In einen anderen Ordner“ – dann wird die komplette Version dorthin exportiert. Funktioniert auch von Windows nach Linux und umgekehrt (Pfade werden als Unterordner nachgebildet, z. B. <code>/export/C/Users/…</code>).</span>
      <label id="rdirL">Zielordner auf dem Agent<input id="rdir" value="${isWin ? "C:\\Restore" : "/tmp/restore"}"><span class="hint">Die Ordnerstruktur wird darunter nachgebildet.</span></label>
      ${isDockerJob(rs.job) ? `<div id="rdock" class="hidden"><label class="inline"><input type="checkbox" id="rimp" checked> Datenbank-Dumps danach automatisch einspielen</label>
        <span class="hint">🐳 Am Originalort wird der Stack <b>${esc(stackOf(rs.snap) || "")}</b> dafür angehalten, die Dateien werden zurückgespielt, Datenbanken gestartet und ihre Dumps eingespielt, danach starten alle Container wieder. In einen anderen Ordner bekommst du nur die Dateien, Dumps (<code>*.sql</code>) und die Container-Konfiguration (<code>*.inspect.json</code>).</span></div>` : ""}
      <div class="foot"><button class="btn primary" id="rgo">↺ Wiederherstellung starten</button></div></div></div>`;
    updateSel();
    $("#rmode").onchange = (e) => { $("#rdirL").classList.toggle("hidden", e.target.value === "orig"); if ($("#rdock")) $("#rdock").classList.toggle("hidden", e.target.value !== "orig"); };
    $("#rgo").onclick = async () => {
      const inPlace = $("#rmode").value === "orig";
      if (inPlace && !confirm("Vorhandene Dateien am Originalort werden überschrieben. Fortfahren?")) return;
      step(4);
      try {
        const t = await api("/api/tasks", { method: "POST", body: { kind: "restore", job_id: rs.job.id, agent_id: +$("#ragent").value,
          params: { snapshot: rs.snap.id, paths: [...rs.sel.keys()], types: [...rs.sel.values()], snap_paths: rs.snap.paths || [], in_place: inPlace, target_dir: $("#rdir").value, import_dumps: $("#rimp") ? $("#rimp").checked : true } } });
        toast("Wiederherstellung gestartet"); showRun(t.run_id);
      } catch (e) { toast(e.message, true); }
    };
  }
};

/* ------------------------------------------------------------ Einstellungen */
const pwCard = () => `<div class="card"><h3>Passwort ändern</h3><form class="form" id="pf">
  <label>Altes Passwort<input type="password" name="old" required autocomplete="current-password"></label>
  <label>Neues Passwort (min. 10 Zeichen)<input type="password" name="new" required minlength="10" autocomplete="new-password"></label>
  <div class="foot"><button class="btn primary">Ändern</button></div></form></div>`;
function bindPw() {
  $("#pf").onsubmit = async (e) => {
    e.preventDefault(); const p = e.target;
    try { await api("/api/me/password", { method: "POST", body: { old: p.old.value, new: p.new.value } }); toast("Passwort geändert"); p.reset(); } catch (err) { toast(err.message, true); }
  };
}

pages.settings = async () => {
  if (!isAdmin()) {
    $("#main").innerHTML = `<div class="head"><div><h1>Mein Konto</h1><div class="sub">${esc(state.me.username)} · Rolle <b>${esc(state.me.role_name)}</b></div></div></div>
      <div class="grid g2">${pwCard()}<div class="card"><h3>Deine Rechte</h3><p class="muted">${state.me.role === "restore"
        ? "Du kannst Backups ansehen und Dateien wiederherstellen" : "Du kannst Backups und den Verlauf ansehen"}${state.me.scope ? " – für die Rechner, die dir freigegeben wurden." : "."} Änderungen an Jobs, Zielen und Agents nimmt ein Administrator vor.</p></div></div>`;
    bindPw(); return;
  }
  const [s, us, toks, agents, sb, targets, chlog] = await Promise.all([api("/api/settings"), api("/api/users"), api("/api/api-tokens"), api("/api/agents"),
    api("/api/selfbackup"), api("/api/targets"), fetch("/api/changelog").then((r) => r.text()).catch(() => "")]);
  const n = s.notify || {};
  const agentName = (id) => (agents.find((a) => a.id === id) || {}).name || `#${id}`;
  $("#main").innerHTML = `<div class="head"><div><h1>Einstellungen</h1></div></div>
    <div class="grid g2">
      <div class="card"><h3>Allgemein</h3><form class="form" id="sf">
        <label>Öffentliche URL des Servers (für Agents)<input name="public_url" value="${esc(s.public_url)}" placeholder="${esc(s.detected_url)}"><span class="hint">Leer = automatisch (${esc(s.detected_url)}). Setzen, wenn Agents den Server über eine andere Adresse erreichen (z. B. https://backup.example.com über einen Reverse Proxy).</span></label>
        <div class="row"><label>Verlauf aufbewahren (Tage)<input type="number" min="7" name="history_days" value="${s.history_days}"></label>
        <label>Abfrageintervall der Agents (Sek.)<input type="number" min="5" max="300" name="poll_interval" value="${s.poll_interval}"></label></div>
        <h3 style="margin-top:10px">Benachrichtigungen</h3>
        <label>Webhook-URL<input name="nurl" value="${esc(n.url || "")}" placeholder="https://webexapis.com/v1/webhooks/incoming/…"><span class="hint">Webex-Incoming-Webhook, ntfy (https://ntfy.sh/thema), Gotify (…/message?token=…) oder beliebiger JSON-Webhook (z. B. Home Assistant).</span></label>
        <div class="row"><label>Benachrichtigen bei<select name="non">${[["failed", "Nur Fehler"], ["warning", "Fehler und Warnungen"], ["all", "Jedem Lauf"], ["off", "Nie"]].map(([k, l]) => `<option value="${k}" ${n.on === k ? "selected" : ""}>${l}</option>`).join("")}</select></label>
        <div style="display:grid;gap:6px;align-self:end"><label class="inline"><input type="checkbox" name="noff" ${n.agent_offline !== false ? "checked" : ""}> Agent länger als 1 Std. offline</label>
        <label class="inline"><input type="checkbox" name="nstale" ${n.stale !== false ? "checked" : ""}> Backup überfällig (zu lange kein erfolgreicher Lauf)</label></div></div>
        <div class="foot"><button type="button" class="btn" id="tn">Testnachricht senden</button><button class="btn primary">Speichern</button></div></form></div>
      <div>${pwCard()}
        <div class="card" style="margin-top:14px"><h3>Version</h3>
          <p style="margin:0">Server <b>${esc(state.me.version)}</b>${agents.some((a) => a.outdated) ? ` · <span style="color:var(--warn)">${agents.filter((a) => a.outdated).length} Agent(s) veraltet</span>` : " · alle Agents aktuell"}</p>
          <details style="margin-top:8px"><summary class="muted">Was ist neu?</summary><div class="changelog">${mdLite(chlog)}</div></details></div>
        <div class="card" style="margin-top:14px"><h3>Agent-Downloads</h3>
          <p><a href="/downloads/bbs-agent-linux-amd64">Linux x64</a> · <a href="/downloads/bbs-agent-linux-arm64">Linux ARM64</a> · <a href="/downloads/bbs-agent-windows-amd64.exe">Windows x64</a> · <a href="/downloads/bbs-agent-darwin-arm64">macOS Apple Silicon</a> · <a href="/downloads/bbs-agent-darwin-amd64">macOS Intel</a></p></div>
      </div></div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card" id="sbCard"><h3>Server-Sicherung</h3>
        <p class="muted" style="margin-top:0">Sichert die Datenbank (Agents, Ziele, Jobs, Benutzer) und den Schlüssel <code>secret.key</code> des Servers über einen Agent in ein restic-Ziel – verschlüsselt und versioniert. Ohne sie müsste nach einem Ausfall alles neu eingerichtet werden.</p>
        <div class="sbstate">${serverBackupNote(sb)}${sb.last_run_id ? ` <a class="click" onclick="showRun(${sb.last_run_id})">letzter Lauf</a>` : ""}${sb.next_run ? ` <span class="muted">· nächster ${fmtTime(sb.next_run)}</span>` : ""}</div>
        <form class="form" id="sbf">
          <label class="inline"><input type="checkbox" name="enabled" ${sb.enabled ? "checked" : ""}> Server-Sicherung aktiv</label>
          <div class="row"><label>Über Agent<select name="agent_id">${agents.map((a) => `<option value="${a.id}" ${sb.agent_id === a.id ? "selected" : ""}>${esc(a.name)} (${esc(a.version || "?")})</option>`).join("")}</select></label>
          <label>In Ziel<select name="target_id">${targets.filter((t) => t.type !== "rsync").map((t) => `<option value="${t.id}" ${sb.target_id === t.id ? "selected" : ""}>${esc(t.name)} (${TTYPE[t.type]})</option>`).join("")}</select></label></div>
          <div class="row"><label>Zeitplan (Cron)<input name="schedule" value="${esc(sb.schedule)}" placeholder="30 3 * * *"><span class="hint">${esc(describeCron(sb.schedule))}</span></label>
          <label>Aufbewahren (Anzahl)<input type="number" name="keep" min="1" max="365" value="${sb.keep}"></label></div>
          <span class="hint">Tipp: ein Ziel außer Haus wählen (Offsite, S3), damit die Sicherung einen Ausfall der NAS übersteht.</span>
          <div class="err" id="sberr"></div>
          <div class="foot"><a class="btn" href="/api/selfbackup/download" onclick="return confirm('Die Datei enthält Datenbank und Schlüssel – damit sind alle gespeicherten Passwörter lesbar. Nur sicher ablegen. Herunterladen?')">Jetzt herunterladen</a>
            <button type="button" class="btn" id="sbRun">Jetzt sichern</button><button class="btn primary">Speichern</button></div></form></div>
      <div class="card"><h3>Notfall-Kit</h3>
        <p class="muted" style="margin-top:0">Eine druckbare Übersicht aller Ziele mit Repository-Passwörtern, Zugangsdaten, SSH-Schlüsseln und den restic-Befehlen, um auch <b>ohne BACKUPbutSMART</b> an die Daten zu kommen. Als PDF speichern und z. B. in Bitwarden ablegen oder ausdrucken.</p>
        <p class="muted">Nach jeder Passwortänderung an einem Ziel neu erstellen.</p>
        <div class="foot" style="justify-content:flex-start"><button class="btn primary" id="kitBtn">Notfall-Kit erstellen …</button></div></div>
    </div>
    <div class="card" style="margin-top:14px"><div class="head" style="margin-bottom:6px"><h3 style="margin:0">Benutzer &amp; Rollen</h3><button class="btn sm primary" id="addU">+ Benutzer anlegen</button></div>
      <table><thead><tr><th>Benutzer</th><th>Rolle</th><th>Rechner</th><th>Angelegt</th><th></th></tr></thead><tbody>
      ${us.users.map((x) => `<tr><td><b>${esc(x.username)}</b>${x.id === state.me.id ? ' <span class="tag">du</span>' : ""}</td><td><span class="tag role-${x.role}">${esc(us.roles[x.role])}</span></td>
        <td>${x.role === "admin" || x.agent_ids === null ? '<span class="muted">alle</span>' : x.agent_ids.length ? x.agent_ids.map((i) => `<span class="tag">${esc(agentName(i))}</span>`).join("") : '<span style="color:var(--warn)">keine</span>'}</td>
        <td class="muted">${fmtTime(x.created)}</td>
        <td class="actions"><button class="btn sm" data-ue="${x.id}">Bearbeiten</button>${x.id === state.me.id ? "" : `<button class="btn sm danger" data-ud="${x.id}">Löschen</button>`}</td></tr>`).join("")}
      </tbody></table>
      <p class="hint"><b>Administrator</b>: alles. <b>Wiederherstellen</b>: Übersicht, Jobs und Verlauf ansehen, Versionen durchsuchen und Dateien zurückholen. <b>Nur lesen</b>: nur ansehen. Für die beiden letzten Rollen kannst du die sichtbaren Rechner einschränken – z. B. nur den eigenen Laptop.</p></div>
    <div class="card" style="margin-top:14px"><div class="head" style="margin-bottom:6px"><h3 style="margin:0">Home Assistant &amp; API</h3><button class="btn sm primary" id="addTok">+ Token für Home Assistant erzeugen</button></div>
      <p class="muted" style="margin-top:0">Home Assistant fragt den Status über <code>${esc((s.public_url || s.detected_url))}/api/ha/status</code> ab (REST-Sensor) – pro Rechner eine Ampel, Zeitpunkt der letzten Sicherung und ein Sensor „Problem“. Darüber kann Home Assistant dich z. B. per Telegram benachrichtigen.</p>
      ${toks.length ? `<table><thead><tr><th>Name</th><th>Erstellt</th><th>Zuletzt benutzt</th><th></th></tr></thead><tbody>${toks.map((t) => `<tr><td>${esc(t.name)}</td><td class="muted">${fmtTime(t.created)}</td><td>${t.last_used ? ago(t.last_used) : '<span class="muted">nie</span>'}</td>
        <td class="actions"><button class="btn sm danger" data-td="${t.id}">Widerrufen</button></td></tr>`).join("")}</tbody></table>` : `<div class="empty" style="padding:14px">Noch kein Token.</div>`}
      <div class="foot" style="justify-content:flex-start"><button class="btn sm" id="haYaml">YAML für Home Assistant anzeigen</button></div></div>`;
  const f = $("#sf");
  const save = async () => api("/api/settings", { method: "PUT", body: {
    public_url: f.public_url.value.trim(), history_days: +f.history_days.value, poll_interval: +f.poll_interval.value,
    notify: { url: f.nurl.value.trim(), on: f.non.value, agent_offline: f.noff.checked, stale: f.nstale.checked } } });
  f.onsubmit = async (e) => { e.preventDefault(); try { await save(); toast("Gespeichert"); } catch (err) { toast(err.message, true); } };
  $("#tn").onclick = async () => { try { await save(); await api("/api/settings/test-notify", { method: "POST" }); toast("Testnachricht gesendet"); } catch (e) { toast(e.message, true); } };
  bindPw();
  $("#addU").onclick = () => editUser(null, us.roles, agents);
  $$("[data-ue]").forEach((b) => b.onclick = () => editUser(us.users.find((x) => x.id == b.dataset.ue), us.roles, agents));
  $$("[data-ud]").forEach((b) => b.onclick = async () => {
    const x = us.users.find((y) => y.id == b.dataset.ud);
    if (!confirm(`Benutzer „${x.username}“ löschen?`)) return;
    try { await api("/api/users/" + x.id, { method: "DELETE" }); toast("Benutzer gelöscht"); pages.settings(); } catch (e) { toast(e.message, true); }
  });
  $$("[data-td]").forEach((b) => b.onclick = async () => {
    if (!confirm("Token widerrufen? Home Assistant bekommt danach keine Daten mehr, bis ein neuer Token eingetragen ist.")) return;
    await api("/api/api-tokens/" + b.dataset.td, { method: "DELETE" }); pages.settings();
  });
  const base = (s.public_url || s.detected_url).replace(/\/$/, "");
  $("#addTok").onclick = async () => {
    const name = prompt("Name für den Token:", "Home Assistant"); if (name === null) return;
    const t = await api("/api/api-tokens", { method: "POST", body: { name } });
    haDialog(base, t.token); 
  };
  $("#haYaml").onclick = () => haDialog(base, null);
  const sf2 = $("#sbf");
  sf2.schedule.addEventListener("input", () => (sf2.schedule.nextElementSibling.textContent = describeCron(sf2.schedule.value)));
  sf2.onsubmit = async (e) => {
    e.preventDefault(); $("#sberr").textContent = "";
    try {
      await api("/api/selfbackup", { method: "PUT", body: { enabled: sf2.enabled.checked, agent_id: +sf2.agent_id.value || null, target_id: +sf2.target_id.value || null, schedule: sf2.schedule.value.trim(), keep: +sf2.keep.value } });
      toast("Server-Sicherung gespeichert"); pages.settings();
    } catch (err) { $("#sberr").textContent = err.message; }
  };
  $("#sbRun").onclick = async () => {
    try { const r = await api("/api/selfbackup/run", { method: "POST" }); showRun(r.run_id); } catch (err) { $("#sberr").textContent = err.message; }
  };
  $("#kitBtn").onclick = () => {
    const body = modal("Notfall-Kit erstellen", `<form class="form" id="kitf"><p>Das Notfall-Kit zeigt alle Passwörter im Klartext. Bitte zur Bestätigung dein Passwort eingeben.</p>
      <label>Dein Passwort<input type="password" name="pw" required autocomplete="current-password"></label><div class="err" id="kerr"></div>
      <div class="foot"><button type="button" class="btn" onclick="closeModal()">Abbrechen</button><button class="btn primary">Erstellen</button></div></form>`);
    $("#kitf", body).onsubmit = async (e) => {
      e.preventDefault();
      const w = window.open("", "_blank");
      const r = await fetch("/api/emergency-kit", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: e.target.pw.value }) });
      if (!r.ok) { if (w) w.close(); $("#kerr", body).textContent = (await r.json().catch(() => ({}))).detail || "Fehler"; return; }
      const html = await r.text(); closeModal();
      if (w) { w.document.open(); w.document.write(html); w.document.close(); }
      else { const u = URL.createObjectURL(new Blob([html], { type: "text/html" })); location.href = u; }
    };
  };
};

function mdLite(md) {
  return esc(md).split(/\n/).map((l) => l.startsWith("## ") ? `<h4>${l.slice(3)}</h4>` : l.startsWith("# ") ? "" : l.startsWith("- ") ? `<li>${l.slice(2)}</li>` : l.trim() ? `<p>${l}</p>` : "")
    .join("").replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`(.+?)`/g, "<code>$1</code>").replace(/(<li>.*?<\/li>)+/g, (m) => `<ul>${m}</ul>`);
}

function editUser(x, roles, agents) {
  const body = modal(x ? `Benutzer „${x.username}“ bearbeiten` : "Neuer Benutzer", `<form class="form" id="uf">
    ${x ? "" : `<label>Benutzername<input name="username" required autocomplete="off" data-lpignore="true" data-1p-ignore data-bwignore placeholder="z. B. anna"></label>`}
    <label>${x ? "Neues Passwort (leer = unverändert)" : "Passwort (min. 10 Zeichen)"}<input name="password" type="password" ${x ? "" : "required"} minlength="10" autocomplete="new-password"></label>
    <label>Rolle<select name="role">${Object.entries(roles).map(([k, l]) => `<option value="${k}" ${(x ? x.role : "restore") === k ? "selected" : ""}>${l}</option>`).join("")}</select></label>
    <fieldset id="scopeBox"><legend>Sichtbare Rechner</legend>
      <label class="inline"><input type="radio" name="scope" value="all" ${!x || x.agent_ids === null ? "checked" : ""}> Alle Rechner</label>
      <label class="inline"><input type="radio" name="scope" value="some" ${x && x.agent_ids !== null ? "checked" : ""}> Nur diese:</label>
      <div class="agentpick">${agents.length ? agents.map((a) => `<label class="inline"><input type="checkbox" name="ag" value="${a.id}" ${x && x.agent_ids && x.agent_ids.includes(a.id) ? "checked" : ""}> ${esc(a.name)} <span class="muted">${osName(a.os)}</span></label>`).join("") : '<span class="muted">Noch keine Agents</span>'}</div>
      <span class="hint">Der Benutzer sieht nur Jobs, Verlauf und Versionen dieser Rechner und kann nur auf ihnen wiederherstellen.</span></fieldset>
    <div class="err" id="uerr"></div>
    <div class="foot"><button type="button" class="btn" onclick="closeModal()">Abbrechen</button><button class="btn primary">Speichern</button></div></form>`);
  const f = $("#uf", body);
  const upd = () => { $("#scopeBox", body).classList.toggle("hidden", f.role.value === "admin"); $$("[name=ag]", body).forEach((c) => (c.disabled = f.querySelector("[name=scope]:checked").value === "all")); };
  f.role.onchange = upd; $$("[name=scope]", body).forEach((r) => (r.onchange = upd)); upd();
  f.onsubmit = async (e) => {
    e.preventDefault();
    const some = f.querySelector("[name=scope]:checked").value === "some";
    const payload = { role: f.role.value, password: f.password.value, agent_ids: some ? $$("[name=ag]:checked", body).map((c) => +c.value) : null };
    if (!x) payload.username = f.username.value.trim();
    try { await api(x ? "/api/users/" + x.id : "/api/users", { method: x ? "PUT" : "POST", body: payload }); closeModal(); toast("Benutzer gespeichert"); pages.settings(); }
    catch (err) { $("#uerr", body).textContent = err.message; }
  };
}

async function haDialog(base, token) {
  const st = await api("/api/ha/preview");
  const ent = (name) => name.toLowerCase().replace(/ä/g, "ae").replace(/ö/g, "oe").replace(/ü/g, "ue").replace(/ß/g, "ss").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
  const tsv = (path) => `"{{ ${path} or 'unknown' }}"`;
  const agentSensors = Object.entries(st.agents).map(([k, a]) => `      - name: "Backup ${a.name}"
        unique_id: bbs_agent_${k}
        value_template: "{{ value_json.agents.${k}.state }}"
        json_attributes_path: "$.agents.${k}"
        json_attributes: [reason, online, last_success]
        icon: mdi:shield-check
      - name: "Backup ${a.name} letzte Sicherung"
        unique_id: bbs_agent_${k}_last
        value_template: ${tsv(`value_json.agents.${k}.last_success`)}
        device_class: timestamp`).join("\n");
  const yaml = `# configuration.yaml – BACKUPbutSMART
rest:
  - resource: ${base}/api/ha/status
    headers:
      Authorization: !secret backupbutsmart_token
    scan_interval: 60
    sensor:
      - name: "BACKUPbutSMART Status"
        unique_id: bbs_status
        value_template: "{{ value_json.summary.state }}"
        json_attributes_path: "$.summary"
        json_attributes: [problems, agents_online, agents_total, running, ok_24h, failed_24h]
        icon: mdi:backup-restore
      - name: "BACKUPbutSMART letztes Backup"
        unique_id: bbs_last_backup
        value_template: ${tsv("value_json.summary.last_backup")}
        device_class: timestamp
${agentSensors}
    binary_sensor:
      - name: "BACKUPbutSMART Problem"
        unique_id: bbs_problem
        value_template: "{{ value_json.summary.problem }}"
        device_class: problem`;
  const secret = `# secrets.yaml\nbackupbutsmart_token: "Bearer ${token || "bbs_…dein-Token…"}"`;
  const auto = `# Automation: Benachrichtigung bei Backup-Problem
alias: BACKUPbutSMART – Problem melden
triggers:
  - trigger: state
    entity_id: binary_sensor.backupbutsmart_problem
    to: "on"
    for: "00:05:00"
actions:
  - action: notify.telegram   # ← hier deinen Notify-Dienst eintragen (z. B. Telegram, Mobile App)
    data:
      title: "💾 BACKUPbutSMART"
      message: >-
        {{ state_attr('sensor.backupbutsmart_status', 'problems') | join('\\n') }}
mode: single`;
  const names = Object.values(st.agents).map((a) => `<code>sensor.backup_${ent(a.name)}</code>`).join(", ");
  modal("Home Assistant einrichten", `
    ${token ? `<div class="card warnbox"><b>Neuer Token – wird nur jetzt angezeigt:</b>${copyBtn(token)}<span class="hint">Am besten zusätzlich in Bitwarden ablegen.</span></div>` : ""}
    <p>1. In <code>secrets.yaml</code> eintragen:</p>${copyBtn(secret)}
    <p>2. In <code>configuration.yaml</code> einfügen (oder als Package), danach Home Assistant neu starten bzw. „REST-Entitäten neu laden“:</p>${copyBtn(yaml)}
    <p class="hint">Es entstehen u. a. <code>sensor.backupbutsmart_status</code> (ok / warnung / fehler), <code>binary_sensor.backupbutsmart_problem</code> und pro Rechner ${names || "ein Sensor"} mit den Zuständen ok, warnung, fehler, inaktiv. Kommt ein neuer Rechner dazu, diese YAML einfach neu erzeugen.</p>
    <p>3. Optional – Automation für die Meldung per Telegram:</p>${copyBtn(auto)}
    <details style="margin-top:10px"><summary class="muted">Aktuelle Antwort von /api/ha/status</summary><div class="log" style="max-height:300px">${esc(JSON.stringify(st, null, 2))}</div></details>
    <div class="foot"><button class="btn primary" onclick="closeModal();pages.settings()">Fertig</button></div>`, true);
}

start();
