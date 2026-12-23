package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"path"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

type Engine interface {
	Backup(ctx context.Context, r Run) (any, error)
	Snapshots(ctx context.Context, r Run) (any, error)
	Ls(ctx context.Context, r Run) (any, error)
	Restore(ctx context.Context, r Run) (any, error)
	Check(ctx context.Context, r Run) (any, error)
	Unlock(ctx context.Context, r Run) (any, error)
}

// ResticEngine: deduplizierte, verschlüsselte, inkrementelle Backups.
type ResticEngine struct {
	ag  *Agent
	t   *Target
	rep *Reporter
	env []string
	pre []string // globale Optionen (z. B. -o sftp.command=...)
}

func (e *ResticEngine) prepare(ctx context.Context) error {
	if resticBin(e.ag.cfg) == "" {
		return fmt.Errorf("restic nicht gefunden – bitte Installer erneut ausführen oder restic in den PATH legen")
	}
	cache := filepath.Join(e.ag.cfg.DataDir, "cache")
	e.env = []string{"RESTIC_PASSWORD=" + e.t.RepoPassword, "RESTIC_CACHE_DIR=" + cache}
	e.pre = []string{}
	if (e.t.Type == "rest" && isStorageBox(e.t.URL)) || (e.t.Type == "s3" && isStorageBox(e.t.S3Endpoint)) {
		return fmt.Errorf(storageBoxHint)
	}
	var repo string
	switch e.t.Type {
	case "local":
		repo = e.t.Path
		if runtime.GOOS == "windows" && strings.HasPrefix(repo, `\\`) && e.t.SMBUser != "" {
			parts := strings.Split(strings.TrimPrefix(repo, `\\`), `\`)
			if len(parts) >= 2 {
				share := `\\` + parts[0] + `\` + parts[1]
				out, err := runCmd(ctx, nil, "net", "use", share, e.t.SMBPassword, "/user:"+e.t.SMBUser, "/persistent:no")
				if err != nil && !strings.Contains(out, "1219") && !strings.Contains(strings.ToLower(out), "bereits") {
					e.rep.Logf("Hinweis net use: %s", strings.TrimSpace(out))
				}
			}
		}
	case "sftp":
		ssh := sshBin(e.ag.cfg)
		if ssh == "" {
			return fmt.Errorf("ssh nicht gefunden (Windows: Optionales Feature 'OpenSSH-Client' installieren)")
		}
		port := e.t.Port
		if port == "" {
			port = "22"
		}
		p := e.t.Path
		if !strings.HasPrefix(p, "/") {
			p = "/" + p
		}
		repo = fmt.Sprintf("sftp:%s@%s:%s", e.t.User, e.t.Host, p)
		cmd := fmt.Sprintf("%s -p %s -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=60 -o UserKnownHostsFile=%s",
			quoteArg(ssh), port, quoteArg(filepath.Join(e.ag.cfg.DataDir, "known_hosts")))
		if strings.TrimSpace(e.t.SSHKey) != "" {
			kp, err := writeSecretFile(filepath.Join(e.ag.cfg.DataDir, "keys"), fmt.Sprintf("target-%d.key", e.t.ID), e.t.SSHKey)
			if err != nil {
				return err
			}
			cmd += " -i " + quoteArg(kp)
		}
		cmd += fmt.Sprintf(" %s@%s -s sftp", e.t.User, e.t.Host)
		e.pre = append(e.pre, "-o", "sftp.command="+cmd)
	case "rest":
		u, err := url.Parse(e.t.URL)
		if err != nil {
			return fmt.Errorf("ungültige REST-URL: %w", err)
		}
		if e.t.RestUser != "" {
			u.User = url.UserPassword(e.t.RestUser, e.t.RestPassword)
		}
		repo = "rest:" + u.String()
	case "s3":
		// S3-kompatibler Speicher: Hetzner Object Storage, Backblaze B2, AWS, MinIO, Wasabi …
		ep := strings.TrimRight(strings.TrimSpace(e.t.S3Endpoint), "/")
		if ep == "" || e.t.S3Bucket == "" {
			return fmt.Errorf("S3-Ziel unvollständig: Endpoint und Bucket sind Pflicht")
		}
		if !strings.Contains(ep, "://") {
			ep = "https://" + ep
		}
		repo = "s3:" + ep + "/" + strings.Trim(e.t.S3Bucket, "/")
		if pfx := strings.Trim(e.t.S3Prefix, "/"); pfx != "" {
			repo += "/" + pfx
		}
		e.env = append(e.env, "AWS_ACCESS_KEY_ID="+e.t.S3AccessKey, "AWS_SECRET_ACCESS_KEY="+e.t.S3SecretKey)
		if e.t.S3Region != "" {
			e.env = append(e.env, "AWS_DEFAULT_REGION="+e.t.S3Region)
		}
		if e.t.S3PathStyle {
			e.pre = append(e.pre, "-o", "s3.bucket-lookup=path")
		}
	default:
		return fmt.Errorf("Zieltyp %q wird von restic nicht unterstützt", e.t.Type)
	}
	e.env = append(e.env, "RESTIC_REPOSITORY="+repo)
	return nil
}

const storageBoxHint = "Die Hetzner Storage Box ist weder ein restic REST-Server noch S3 (dort läuft nur WebDAV, daher HTTP 405). " +
	"Ziel bearbeiten und Zieltyp „SFTP / SSH“ wählen: Host uXXXXX.your-storagebox.de, Port 23, Benutzer uXXXXX, SSH-Schlüssel hinterlegen – am einfachsten mit dem Assistenten „Hetzner Storage Box“ unter Ziele"

func isStorageBox(s string) bool {
	return strings.Contains(strings.ToLower(s), "your-storagebox.de")
}

func quoteArg(s string) string {
	if strings.ContainsAny(s, " \t") {
		return `"` + s + `"`
	}
	return s
}

func (e *ResticEngine) args(a ...string) []string {
	return append(append([]string{}, e.pre...), a...)
}

func (e *ResticEngine) run(ctx context.Context, a ...string) (string, error) {
	return runCmd(ctx, e.env, resticBin(e.ag.cfg), e.args(a...)...)
}

// ensureRepo legt das Repository bei Bedarf an.
func (e *ResticEngine) ensureRepo(ctx context.Context) error {
	out, err := e.run(ctx, "cat", "config", "--no-lock")
	if err == nil {
		return nil
	}
	low := strings.ToLower(out)
	if e.t.Type == "rest" && (strings.Contains(low, "401") || strings.Contains(low, "unauthorized")) {
		return fmt.Errorf("REST-Server lehnt die Anmeldung ab (HTTP 401). Benutzer/Passwort im Ziel passen nicht zur .htpasswd auf dem REST-Server. " +
			"Häufige Ursachen: Assistent mehrfach ausgeführt (jeder Lauf erzeugt neue Zugangsdaten – nur das zuletzt angelegte Ziel verwenden), " +
			"Browser hat beim Bearbeiten des Ziels ein falsches Passwort eingefüllt, oder in Docker Compose wurden die $-Zeichen des Hashes nicht als $$ geschrieben. " +
			"Lösung: Ziel bearbeiten und REST-Passwort neu eintragen oder den Assistenten erneut ausführen")
	}
	if e.t.Type == "rest" && (strings.Contains(low, "403") || strings.Contains(low, "forbidden")) {
		return fmt.Errorf("REST-Server verweigert den Zugriff (HTTP 403). Läuft er mit --private-repos, muss die URL auf /<benutzer>/ enden, z. B. http://host:8000/backup/")
	}
	if e.t.Type == "s3" && (strings.Contains(low, "access denied") || strings.Contains(low, "invalidaccesskeyid") ||
		strings.Contains(low, "signaturedoesnotmatch") || strings.Contains(low, "403")) {
		return fmt.Errorf("S3 verweigert den Zugriff – Access Key / Secret Key, Bucket-Rechte und Region prüfen: %s", lastLines(out, 3))
	}
	missing := strings.Contains(low, "does not exist") || strings.Contains(low, "is there a repository") ||
		strings.Contains(low, "no such file") || strings.Contains(low, "unable to open config file") ||
		strings.Contains(low, "404")
	if !missing {
		if strings.Contains(low, "wrong password") {
			return fmt.Errorf("falsches Repository-Passwort")
		}
		return fmt.Errorf("Repository nicht erreichbar: %s", lastLines(out, 5))
	}
	e.rep.Logf("Repository existiert noch nicht – wird angelegt …")
	out, err = e.run(ctx, "init")
	if err != nil {
		if l := strings.ToLower(out); e.t.Type == "rest" && (strings.Contains(l, "401") || strings.Contains(l, "unauthorized")) {
			return fmt.Errorf("Repository anlegen fehlgeschlagen: REST-Server lehnt die Anmeldung ab (HTTP 401). Benutzer/Passwort im Ziel passen nicht zur .htpasswd – Ziel bearbeiten und REST-Passwort neu eintragen oder den Assistenten erneut ausführen")
		}
		if l := strings.ToLower(out); (e.t.Type == "rest" || e.t.Type == "s3") && strings.Contains(l, "405") && strings.Contains(l, "method not allowed") {
			return fmt.Errorf("Repository anlegen fehlgeschlagen (HTTP 405): Unter dieser Adresse läuft kein restic REST-Server bzw. kein S3, sondern vermutlich WebDAV. " +
				"Hetzner Storage Box: Zieltyp „SFTP / SSH“ verwenden (Port 23, Benutzer uXXXXX, SSH-Schlüssel hinterlegen)")
		}
		return fmt.Errorf("Repository anlegen fehlgeschlagen: %s", lastLines(out, 5))
	}
	e.rep.Logf("Repository angelegt.")
	return nil
}

func lastLines(s string, n int) string {
	l := strings.Split(strings.TrimSpace(s), "\n")
	// Absturz von restic (Go-Panic): die eigentliche Meldung steht oben, nicht im Stacktrace am Ende
	for i, x := range l {
		t := strings.TrimSpace(x)
		if strings.HasPrefix(t, "panic:") || strings.HasPrefix(t, "fatal error:") || strings.HasPrefix(t, "SIGILL") || strings.HasPrefix(t, "SIGSEGV") || strings.HasPrefix(t, "[signal") {
			end := i + 4
			if end > len(l) {
				end = len(l)
			}
			msg := []string{"restic ist abgestürzt:"}
			for _, y := range l[i:end] {
				if y = strings.TrimSpace(y); y != "" {
					msg = append(msg, y)
				}
			}
			return strings.Join(msg, " | ")
		}
	}
	if len(l) > n {
		l = l[len(l)-n:]
	}
	return strings.Join(l, " | ")
}

func (e *ResticEngine) hostName(r Run) string {
	if r.Job != nil && r.Job.AgentName != "" {
		return r.Job.AgentName
	}
	return r.AgentName
}

func (e *ResticEngine) Backup(ctx context.Context, r Run) (any, error) {
	if r.Job == nil {
		return nil, fmt.Errorf("kein Job übermittelt")
	}
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	if err := e.ensureRepo(ctx); err != nil {
		return nil, err
	}
	stats, code, errorsN, err := e.snapshotPaths(ctx, r, r.Job.Paths, nil)
	if err != nil {
		return nil, err
	}
	return e.finishBackup(ctx, r, stats, code, errorsN)
}

// snapshotPaths erstellt einen restic-Snapshot der angegebenen Pfade (mit Live-Fortschritt).
func (e *ResticEngine) snapshotPaths(ctx context.Context, r Run, paths []string, extraTags []string) (map[string]any, int, int, error) {
	host := e.hostName(r)
	tag := fmt.Sprintf("job-%d", r.Job.ID)
	a := []string{"backup", "--json", "--host", host, "--tag", "bbs", "--tag", tag, "--retry-lock", "10m"}
	for _, t := range extraTags {
		a = append(a, "--tag", t)
	}
	for _, ex := range r.Job.Excludes {
		a = append(a, "--exclude", ex)
	}
	opt := r.Job.Options
	if runtime.GOOS == "windows" && boolParam(opt, "vss", true) {
		a = append(a, "--use-fs-snapshot")
	}
	if bw := intParam(opt, "bwlimit_kb"); bw > 0 {
		a = append(a, "--limit-upload", fmt.Sprint(bw))
	}
	if c := strParam(opt, "compression"); c != "" && c != "auto" {
		a = append(a, "--compression", c)
	}
	if boolParam(opt, "one_file_system", false) && runtime.GOOS != "windows" {
		a = append(a, "--one-file-system")
	}
	if boolParam(opt, "exclude_caches", true) {
		a = append(a, "--exclude-caches")
	}
	a = append(a, paths...)
	e.rep.Logf("Sichere %s → %s (%s)", strings.Join(paths, ", "), e.t.Name, e.t.Type)

	var summary map[string]any
	errorsN := 0
	lastProgress := time.Time{}
	code, _ := runStream(ctx, e.env, func(isErr bool, line string) {
		if !strings.HasPrefix(line, "{") {
			if strings.TrimSpace(line) != "" {
				e.rep.Raw(line + "\n")
			}
			return
		}
		var m map[string]any
		if json.Unmarshal([]byte(line), &m) != nil {
			e.rep.Raw(line + "\n")
			return
		}
		switch m["message_type"] {
		case "status":
			if time.Since(lastProgress) > 3*time.Second {
				lastProgress = time.Now()
				cur := ""
				if cf, ok := m["current_files"].([]any); ok && len(cf) > 0 {
					cur = fmt.Sprint(cf[0])
				}
				e.rep.Stats(map[string]any{
					"percent":           m["percent_done"],
					"bytes_done":        m["bytes_done"],
					"total_bytes":       m["total_bytes"],
					"files_done":        m["files_done"],
					"total_files":       m["total_files"],
					"seconds_elapsed":   m["seconds_elapsed"],
					"seconds_remaining": m["seconds_remaining"],
					"current_file":      cur,
					"running":           true,
				})
			}
		case "error":
			errorsN++
			if errorsN <= 200 {
				item := strParam(m, "item")
				msg := ""
				if em, ok := m["error"].(map[string]any); ok {
					msg = strParam(em, "message")
				}
				e.rep.Logf("Warnung: %s %s", item, msg)
			}
		case "summary":
			summary = m
		}
	}, resticBin(e.ag.cfg), e.args(a...)...)

	if ctx.Err() != nil {
		return nil, code, errorsN, ctx.Err()
	}
	if summary == nil {
		return nil, code, errorsN, fmt.Errorf("restic backup fehlgeschlagen (Exitcode %d)", code)
	}
	stats := map[string]any{
		"files_new":             summary["files_new"],
		"files_changed":         summary["files_changed"],
		"files_unmodified":      summary["files_unmodified"],
		"dirs_new":              summary["dirs_new"],
		"data_added":            summary["data_added"],
		"total_files":           summary["total_files_processed"],
		"total_bytes_processed": summary["total_bytes_processed"],
		"duration":              summary["total_duration"],
		"snapshot_id":           summary["snapshot_id"],
		"errors":                errorsN,
	}
	e.rep.Stats(stats)
	added, _ := summary["data_added"].(float64)
	total, _ := summary["total_bytes_processed"].(float64)
	e.rep.Logf("Snapshot %v: %v neue, %v geänderte Dateien – %s neu im Repository (von %s geprüft)",
		short(summary["snapshot_id"]), summary["files_new"], summary["files_changed"], humanBytes(added), humanBytes(total))
	return stats, code, errorsN, nil
}

// finishBackup wendet die Aufbewahrung an und ermittelt die Repository-Größe.
func (e *ResticEngine) finishBackup(ctx context.Context, r Run, stats map[string]any, code, errorsN int) (any, error) {
	host := e.hostName(r)
	tag := fmt.Sprintf("job-%d", r.Job.ID)
	// Aufbewahrung
	forgetErr := e.forget(ctx, host, tag, r.Job.Retention)
	if forgetErr != nil {
		e.rep.Logf("Aufräumen fehlgeschlagen: %v", forgetErr)
	}
	// Belegter Platz im Repository (für den Speicherverlauf im Dashboard)
	if out, err := e.run(ctx, "stats", "--json", "--mode", "raw-data", "--no-lock"); err == nil {
		var m map[string]any
		if json.Unmarshal([]byte(jsonPart(out)), &m) == nil && m["total_size"] != nil {
			stats["repo_size"] = m["total_size"]
			if v, ok := m["total_uncompressed_size"]; ok {
				stats["repo_uncompressed"] = v
			}
			if v, ok := m["snapshots_count"]; ok {
				stats["snapshots"] = v
			}
			e.rep.Stats(stats)
			e.rep.Logf("Repository belegt jetzt %s", humanBytes(toF(m["total_size"])))
		}
	}
	if forgetErr != nil {
		return stats, errWarning
	}
	if code == 3 || errorsN > 0 {
		return stats, errWarning
	}
	return stats, nil
}

func short(v any) string {
	s := fmt.Sprint(v)
	if len(s) > 8 {
		return s[:8]
	}
	return s
}

func (e *ResticEngine) forget(ctx context.Context, host, tag string, ret map[string]int) error {
	flags := map[string]string{"last": "--keep-last", "hourly": "--keep-hourly", "daily": "--keep-daily",
		"weekly": "--keep-weekly", "monthly": "--keep-monthly", "yearly": "--keep-yearly"}
	a := []string{"forget", "--host", host, "--tag", tag, "--group-by", "host,tags", "--prune", "--retry-lock", "30m"}
	has := false
	for k, f := range flags {
		if v := ret[k]; v > 0 {
			a = append(a, f, fmt.Sprint(v))
			has = true
		}
	}
	if !has {
		e.rep.Logf("Keine Aufbewahrungsregel – alle Snapshots bleiben erhalten.")
		return nil
	}
	e.clearStaleLocks(ctx)
	e.rep.Logf("Wende Aufbewahrung an und räume auf (prune) …")
	out, err := e.run(ctx, a...)
	if err != nil {
		return fmt.Errorf("%s", lastLines(out, 6))
	}
	for _, l := range strings.Split(out, "\n") {
		if strings.Contains(l, "snapshots") && (strings.Contains(l, "keep") || strings.Contains(l, "remove")) {
			e.rep.Logf("%s", strings.TrimSpace(l))
		}
	}
	return nil
}

func (e *ResticEngine) Snapshots(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	a := []string{"snapshots", "--json", "--no-lock"}
	if r.Job != nil {
		a = append(a, "--host", e.hostName(r), "--tag", fmt.Sprintf("job-%d", r.Job.ID))
	}
	out, err := e.run(ctx, a...)
	if err != nil {
		if strings.Contains(strings.ToLower(out), "does not exist") || strings.Contains(strings.ToLower(out), "is there a repository") {
			return []any{}, nil
		}
		return nil, fmt.Errorf("%s", lastLines(out, 5))
	}
	var list []map[string]any
	if err := json.Unmarshal([]byte(jsonPart(out)), &list); err != nil {
		return nil, fmt.Errorf("Antwort unlesbar: %v", err)
	}
	res := []map[string]any{}
	for _, s := range list {
		res = append(res, map[string]any{
			"id": s["id"], "short_id": s["short_id"], "time": s["time"], "paths": s["paths"],
			"hostname": s["hostname"], "tags": s["tags"], "summary": s["summary"],
		})
	}
	e.rep.Logf("%d Snapshots gefunden.", len(res))
	return res, nil
}

func jsonPart(s string) string {
	if i := strings.IndexAny(s, "[{"); i > 0 {
		return s[i:]
	}
	return s
}

func (e *ResticEngine) Ls(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	snap := strParam(r.Params, "snapshot")
	dir := strParam(r.Params, "path")
	if dir == "" {
		dir = "/"
	}
	dir = path.Clean(dir)
	if idx, err := e.snapshotIndex(ctx, snap); err != nil {
		return nil, err
	} else if idx != nil {
		return idx.listing(dir), nil
	}
	// Sehr große Snapshots: direkt (ohne Index) lesen
	out, err := e.run(ctx, "ls", "--json", "--no-lock", snap, dir)
	if err != nil {
		return nil, fmt.Errorf("%s", lastLines(out, 5))
	}
	entries := []map[string]any{}
	for _, line := range strings.Split(out, "\n") {
		var m map[string]any
		if json.Unmarshal([]byte(line), &m) != nil {
			continue
		}
		if m["struct_type"] != "node" {
			continue
		}
		p := strParam(m, "path")
		if p == dir || path.Dir(p) != path.Clean(dir) {
			continue
		}
		entries = append(entries, map[string]any{
			"name": m["name"], "path": p, "type": m["type"], "size": m["size"], "mtime": m["mtime"],
		})
	}
	return map[string]any{"path": dir, "entries": entries}, nil
}

func (e *ResticEngine) Restore(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	snap := strParam(r.Params, "snapshot")
	inPlace := boolParam(r.Params, "in_place", false)
	targetDir := strParam(r.Params, "target_dir")
	items := listParam(r.Params, "paths")      // ausgewählte Pfade im Snapshot
	types := listParam(r.Params, "types")      // dir|file parallel zu paths
	roots := listParam(r.Params, "snap_paths") // gesicherte Wurzelpfade
	if snap == "" {
		return nil, fmt.Errorf("kein Snapshot angegeben")
	}
	runRestore := func(a ...string) error {
		e.rep.Logf("restic %s", strings.Join(a, " "))
		code, _ := runStream(ctx, e.env, func(isErr bool, line string) {
			if strings.TrimSpace(line) != "" {
				e.rep.Raw(line + "\n")
			}
		}, resticBin(e.ag.cfg), e.args(a...)...)
		if code != 0 {
			return fmt.Errorf("restic restore Exitcode %d", code)
		}
		return nil
	}

	if !inPlace {
		a := []string{"restore", snap, "--target", targetDir}
		for _, it := range items {
			a = append(a, "--include", globEscape(it))
		}
		e.rep.Logf("Stelle nach %s wieder her …", targetDir)
		return map[string]any{"target": targetDir}, runRestore(a...)
	}

	// Am Originalort wiederherstellen
	if runtime.GOOS != "windows" {
		a := []string{"restore", snap, "--target", "/"}
		for _, it := range items {
			a = append(a, "--include", globEscape(it))
		}
		e.rep.Logf("Stelle am Originalort wieder her …")
		return map[string]any{"target": "/"}, runRestore(a...)
	}
	// Windows: pro Element über snapshot:unterordner
	if len(items) == 0 {
		items = roots
		types = nil
	}
	for i, it := range items {
		isFile := i < len(types) && types[i] == "file"
		src, dst, inc := it, toLocalPath(it), ""
		if isFile {
			src = path.Dir(it)
			dst = toLocalPath(src)
			inc = "/" + globEscape(path.Base(it))
		}
		a := []string{"restore", snap + ":" + src, "--target", dst}
		if inc != "" {
			a = append(a, "--include", inc)
		}
		if err := runRestore(a...); err != nil {
			return nil, err
		}
	}
	return map[string]any{"target": "original"}, nil
}

func (e *ResticEngine) Check(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	if err := e.ensureRepo(ctx); err != nil {
		return nil, err
	}
	if boolParam(r.Params, "quick", false) {
		e.rep.Logf("Verbindung zum Ziel %q OK, Repository bereit.", e.t.Name)
		out, _ := e.run(ctx, "stats", "--json", "--mode", "raw-data", "--no-lock")
		var m map[string]any
		_ = json.Unmarshal([]byte(jsonPart(out)), &m)
		if m != nil {
			e.rep.Logf("Repository-Größe: %s", humanBytes(toF(m["total_size"])))
		}
		return m, nil
	}
	e.clearStaleLocks(ctx)
	a := []string{"check", "--retry-lock", "10m"}
	if pct := intParam(r.Params, "read_data_percent"); pct > 0 {
		a = append(a, fmt.Sprintf("--read-data-subset=%d%%", pct))
	}
	e.rep.Logf("Prüfe Repository-Integrität …")
	code, _ := runStream(ctx, e.env, func(isErr bool, line string) {
		if strings.TrimSpace(line) != "" {
			e.rep.Raw(line + "\n")
		}
	}, resticBin(e.ag.cfg), e.args(a...)...)
	if code != 0 {
		return nil, fmt.Errorf("Prüfung meldet Fehler (Exitcode %d)", code)
	}
	return map[string]any{"ok": true}, nil
}

func toF(v any) float64 {
	f, _ := v.(float64)
	return f
}

func (e *ResticEngine) Unlock(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	out, err := e.run(ctx, "unlock")
	e.rep.Raw(out + "\n")
	return nil, err
}
