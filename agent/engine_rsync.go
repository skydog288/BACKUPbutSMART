package main

import (
	"context"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"
)

// RsyncEngine: versionierte Spiegelung per rsync. Unveränderte Dateien werden per
// Hardlink (--link-dest) aus der vorherigen Version übernommen – jede Version ist
// vollständig, belegt aber nur Platz für Änderungen.
type RsyncEngine struct {
	ag  *Agent
	t   *Target
	rep *Reporter
	key string
}

const tsLayout = "2006-01-02_150405"

var tsRe = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}_\d{6}$`)

func (e *RsyncEngine) remote() bool { return strings.TrimSpace(e.t.Host) != "" }

func (e *RsyncEngine) prepare() error {
	if rsyncPath(e.ag.cfg) == "" {
		if runtime.GOOS == "windows" {
			return fmt.Errorf("rsync ist unter Windows nicht vorhanden – bitte ein restic-Ziel (NAS/SFTP) verwenden oder cwRsync installieren")
		}
		if runtime.GOOS == "darwin" {
			return fmt.Errorf("rsync nicht gefunden (macOS bringt es unter /usr/bin mit, sonst: brew install rsync)")
		}
		return fmt.Errorf("rsync nicht installiert (apt install rsync)")
	}
	if e.remote() && strings.TrimSpace(e.t.SSHKey) != "" {
		kp, err := writeSecretFile(filepath.Join(e.ag.cfg.DataDir, "keys"), fmt.Sprintf("target-%d.key", e.t.ID), e.t.SSHKey)
		if err != nil {
			return err
		}
		e.key = kp
	}
	return nil
}

func (e *RsyncEngine) sshArgs() []string {
	port := e.t.Port
	if port == "" {
		port = "22"
	}
	a := []string{"-p", port, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
		"-o", "UserKnownHostsFile=" + filepath.Join(e.ag.cfg.DataDir, "known_hosts"), "-o", "ServerAliveInterval=60"}
	if e.key != "" {
		a = append(a, "-i", e.key)
	}
	return a
}

func (e *RsyncEngine) sshE() string {
	parts := []string{quoteArg(sshBin(e.ag.cfg))}
	for _, a := range e.sshArgs() {
		parts = append(parts, quoteArg(a))
	}
	return strings.Join(parts, " ")
}

func (e *RsyncEngine) userHost() string {
	if e.t.User != "" {
		return e.t.User + "@" + e.t.Host
	}
	return e.t.Host
}

// sh führt einen Shell-Befehl auf dem Ziel aus (entfernt per ssh, lokal per sh).
func (e *RsyncEngine) sh(ctx context.Context, script string) (string, error) {
	if e.remote() {
		a := append(e.sshArgs(), e.userHost(), script)
		return runCmd(ctx, nil, sshBin(e.ag.cfg), a...)
	}
	return runCmd(ctx, nil, "/bin/sh", "-c", script)
}

func (e *RsyncEngine) base(r Run) string {
	agent := r.AgentName
	jobName := "job"
	if r.Job != nil {
		if r.Job.AgentName != "" {
			agent = r.Job.AgentName
		}
		jobName = fmt.Sprintf("%d-%s", r.Job.ID, slug(r.Job.Name))
	}
	return path.Join(strings.TrimRight(e.t.Path, "/"), slug(agent), jobName)
}

func (e *RsyncEngine) dest(p string) string {
	if e.remote() {
		return e.userHost() + ":" + p
	}
	return p
}

func (e *RsyncEngine) versions(ctx context.Context, base string) ([]string, error) {
	out, err := e.sh(ctx, "ls -1 "+shq(base)+" 2>/dev/null || true")
	if err != nil {
		return nil, fmt.Errorf("Ziel nicht erreichbar: %s", lastLines(out, 3))
	}
	v := []string{}
	for _, l := range strings.Split(out, "\n") {
		l = strings.TrimSpace(l)
		if tsRe.MatchString(l) {
			v = append(v, l)
		}
	}
	sort.Strings(v)
	return v, nil
}

func (e *RsyncEngine) Backup(ctx context.Context, r Run) (any, error) {
	if r.Job == nil {
		return nil, fmt.Errorf("kein Job übermittelt")
	}
	if err := e.prepare(); err != nil {
		return nil, err
	}
	base := e.base(r)
	if out, err := e.sh(ctx, "mkdir -p "+shq(base)); err != nil {
		return nil, fmt.Errorf("Zielordner anlegen fehlgeschlagen: %s", lastLines(out, 3))
	}
	vers, err := e.versions(ctx, base)
	if err != nil {
		return nil, err
	}
	ts := time.Now().Format(tsLayout)
	partial := path.Join(base, ts+".partial")
	a := []string{"-a", "--relative", "--delete", "--numeric-ids", "--stats",
		"--partial"}
	if boolParam(r.Job.Options, "one_file_system", false) {
		a = append(a, "--one-file-system")
	}
	if len(vers) > 0 {
		a = append(a, "--link-dest="+path.Join(base, vers[len(vers)-1]))
	}
	for _, ex := range r.Job.Excludes {
		a = append(a, "--exclude="+ex)
	}
	if bw := intParam(r.Job.Options, "bwlimit_kb"); bw > 0 {
		a = append(a, fmt.Sprintf("--bwlimit=%d", bw))
	}
	if e.remote() {
		a = append(a, "-e", e.sshE())
	}
	a = append(a, r.Job.Paths...)
	a = append(a, e.dest(partial)+"/")
	e.rep.Logf("rsync %s → %s", strings.Join(r.Job.Paths, ", "), e.dest(path.Join(base, ts)))
	if len(vers) > 0 {
		e.rep.Logf("Unveränderte Dateien werden aus Version %s verlinkt (nur Änderungen belegen Platz).", vers[len(vers)-1])
	}
	stats := map[string]any{}
	code, _ := runStream(ctx, nil, func(isErr bool, line string) {
		parseRsyncStat(line, stats)
		if strings.TrimSpace(line) != "" {
			e.rep.Raw(line + "\n")
		}
	}, rsyncPath(e.ag.cfg), a...)
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	warn := false
	switch code {
	case 0:
	case 23, 24:
		warn = true
		e.rep.Logf("rsync meldet teilweise übertragene/verschwundene Dateien (Code %d).", code)
	default:
		return nil, fmt.Errorf("rsync fehlgeschlagen (Exitcode %d)", code)
	}
	final := path.Join(base, ts)
	if out, err := e.sh(ctx, fmt.Sprintf("mv %s %s && ln -sfn %s %s", shq(partial), shq(final), shq(ts),
		shq(path.Join(base, "latest")))); err != nil {
		return nil, fmt.Errorf("Version abschließen fehlgeschlagen: %s", lastLines(out, 3))
	}
	stats["snapshot_id"] = ts
	e.rep.Stats(stats)
	e.rep.Logf("Version %s erstellt: %s übertragen, %s gesamt.", ts,
		humanBytes(toF(stats["data_added"])), humanBytes(toF(stats["total_bytes_processed"])))

	// Aufbewahrung
	vers = append(vers, ts)
	times := make([]time.Time, len(vers))
	for i, v := range vers {
		times[i], _ = time.ParseInLocation(tsLayout, v, time.Local)
	}
	keep := keepSet(times, r.Job.Retention)
	del := []string{}
	for i, v := range vers {
		if !keep[i] {
			del = append(del, shq(path.Join(base, v)))
		}
	}
	// Reste abgebrochener Läufe ebenfalls entfernen
	del = append(del, shq(base)+"/*.partial")
	if len(del) > 1 {
		e.rep.Logf("Entferne %d alte Versionen gemäß Aufbewahrung.", len(del)-1)
	}
	if out, err := e.sh(ctx, "rm -rf "+strings.Join(del, " ")); err != nil {
		e.rep.Logf("Aufräumen fehlgeschlagen: %s", lastLines(out, 3))
		warn = true
	}
	if warn {
		return stats, errWarning
	}
	return stats, nil
}

var rsyncNum = regexp.MustCompile(`[\d,.]+`)

func parseRsyncStat(line string, stats map[string]any) {
	num := func() float64 {
		parts := strings.SplitN(line, ":", 2)
		if len(parts) < 2 {
			return 0
		}
		m := rsyncNum.FindString(parts[1])
		m = strings.ReplaceAll(strings.ReplaceAll(m, ",", ""), ".", "")
		f, _ := strconv.ParseFloat(m, 64)
		return f
	}
	switch {
	case strings.HasPrefix(line, "Number of files:"):
		stats["total_files"] = num()
	case strings.HasPrefix(line, "Number of created files:"):
		stats["files_new"] = num()
	case strings.HasPrefix(line, "Number of regular files transferred:"):
		stats["files_changed"] = num()
	case strings.HasPrefix(line, "Total file size:"):
		stats["total_bytes_processed"] = num()
	case strings.HasPrefix(line, "Total transferred file size:"):
		stats["data_added"] = num()
	}
}

func (e *RsyncEngine) Snapshots(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(); err != nil {
		return nil, err
	}
	vers, err := e.versions(ctx, e.base(r))
	if err != nil {
		return nil, err
	}
	paths := []string{}
	if r.Job != nil {
		for _, p := range r.Job.Paths {
			paths = append(paths, path.Clean("/"+strings.TrimLeft(p, "/")))
		}
	}
	res := []map[string]any{}
	for _, v := range vers {
		t, _ := time.ParseInLocation(tsLayout, v, time.Local)
		res = append(res, map[string]any{"id": v, "short_id": v, "time": t.Format(time.RFC3339),
			"paths": paths, "hostname": r.AgentName})
	}
	e.rep.Logf("%d Versionen gefunden.", len(res))
	return res, nil
}

func (e *RsyncEngine) Ls(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(); err != nil {
		return nil, err
	}
	snap := strParam(r.Params, "snapshot")
	if !tsRe.MatchString(snap) {
		return nil, fmt.Errorf("ungültige Version")
	}
	dir := path.Clean("/" + strParam(r.Params, "path"))
	full := path.Join(e.base(r), snap, dir)
	// zwei Ebenen auf einmal lesen, damit Unterordner sofort angezeigt werden
	out, err := e.sh(ctx, listScript(full))
	if err != nil {
		return nil, fmt.Errorf("Version lesen fehlgeschlagen: %s", lastLines(out, 3))
	}
	byDir := readFindListing(out, full, dir)
	entries := byDir[dir]
	if entries == nil {
		entries = []fsEntry{}
	}
	children := map[string][]fsEntry{}
	for _, en := range entries {
		if en.Type == "dir" {
			c := byDir[en.Path]
			if c == nil {
				c = []fsEntry{}
			}
			children[en.Path] = c
		}
	}
	return map[string]any{"path": dir, "entries": entries, "children": children}, nil
}

// listScript listet zwei Ebenen unter dir als Zeilen "Typ<Tab>Größe<Tab>Zeit<Tab>Pfad". find -printf gibt es
// nur bei GNU, macOS/BSD und BusyBox (viele NAS) brauchen stat – dort steht als Typ der Dateimodus in Hex.
// Der Umweg über /bin/sh ist nötig, weil die Anmelde-Shell auf dem Ziel z. B. fish oder csh sein kann.
func listScript(dir string) string {
	find := "find " + shq(dir) + " -mindepth 1 -maxdepth 2 "
	tail := " 2>/dev/null | head -n 20000\n"
	return "/bin/sh -c " + shq("if find / -maxdepth 0 -printf x >/dev/null 2>&1; then\n"+
		find+`-printf '%y\t%s\t%T@\t%p\n'`+tail+
		"elif stat -c %f / >/dev/null 2>&1; then\n"+
		find+"-exec stat -c '%f\t%s\t%Y\t%n' {} +"+tail+
		"elif stat -f %Xp / >/dev/null 2>&1; then\n"+
		find+"-exec stat -f '%Xp\t%z\t%m\t%N' {} +"+tail+
		"else echo 'weder find -printf noch stat auf dem Ziel verfügbar'; exit 1; fi")
}

func (e *RsyncEngine) Restore(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(); err != nil {
		return nil, err
	}
	snap := strParam(r.Params, "snapshot")
	if !tsRe.MatchString(snap) {
		return nil, fmt.Errorf("ungültige Version")
	}
	items := listParam(r.Params, "paths")
	if len(items) == 0 {
		items = listParam(r.Params, "snap_paths")
	}
	if len(items) == 0 {
		items = []string{"/"}
	}
	target := "/"
	if !boolParam(r.Params, "in_place", false) {
		target = strParam(r.Params, "target_dir")
		if err := os.MkdirAll(target, 0o755); err != nil {
			return nil, err
		}
	}
	root := path.Join(e.base(r), snap)
	a := []string{"-a", "--relative", "--numeric-ids", "--stats"}
	if e.remote() {
		a = append(a, "-e", e.sshE())
	}
	// Der Pfad ab "/./" soll im Ziel landen. openrsync (macOS) kennt diese Markierung nicht und würde den
	// ganzen Versionspfad anlegen – dort deshalb aus dem Versionsordner heraus mit relativen Pfaden arbeiten.
	dir, prefix := "", root+"/."
	if !e.remote() {
		dir, prefix = root, "."
	} else if v, _ := e.sh(ctx, "rsync --version"); strings.Contains(v, "openrsync") {
		a = append(a, "--rsync-path=cd "+shq(root)+" && rsync")
		prefix = "."
	}
	for _, it := range items {
		a = append(a, e.dest(prefix+path.Clean("/"+it)))
	}
	a = append(a, strings.TrimRight(target, "/")+"/")
	e.rep.Logf("Stelle Version %s nach %s wieder her …", snap, target)
	code, _ := runStreamIn(ctx, dir, nil, func(isErr bool, line string) {
		if strings.TrimSpace(line) != "" {
			e.rep.Raw(line + "\n")
		}
	}, rsyncPath(e.ag.cfg), a...)
	if code != 0 && code != 24 {
		return nil, fmt.Errorf("rsync fehlgeschlagen (Exitcode %d)", code)
	}
	return map[string]any{"target": target}, nil
}

func (e *RsyncEngine) Check(ctx context.Context, r Run) (any, error) {
	if err := e.prepare(); err != nil {
		return nil, err
	}
	p := strings.TrimRight(e.t.Path, "/")
	out, err := e.sh(ctx, fmt.Sprintf("mkdir -p %s && touch %s/.bbs-test && rm -f %s/.bbs-test && df -Pk %s | tail -1",
		shq(p), shq(p), shq(p), shq(p)))
	if err != nil {
		return nil, fmt.Errorf("Ziel nicht beschreibbar: %s", lastLines(out, 3))
	}
	e.rep.Logf("Ziel %q erreichbar und beschreibbar.", e.t.Name)
	f := strings.Fields(out)
	res := map[string]any{"ok": true}
	if len(f) >= 4 {
		free, _ := strconv.ParseFloat(f[3], 64)
		res["free_bytes"] = free * 1024
		e.rep.Logf("Freier Speicher: %s", humanBytes(free*1024))
	}
	return res, nil
}

func (e *RsyncEngine) Unlock(ctx context.Context, r Run) (any, error) {
	e.rep.Logf("rsync-Ziele benötigen kein Entsperren.")
	return nil, nil
}
