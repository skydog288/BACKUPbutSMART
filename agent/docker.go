package main

// Docker-Unterstützung: Container/Stacks erkennen, vor dem Backup anhalten oder Datenbanken
// per Dump sichern, danach garantiert wieder starten. Spricht die Docker Engine API direkt
// über den Unix-Socket an (keine docker-CLI nötig) – funktioniert auf dem Host und im Container.

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

// ---------------------------------------------------------------- Docker-Client

type dockerClient struct {
	sock string
	hc   *http.Client
}

type dMount struct {
	Type        string `json:"Type"`
	Name        string `json:"Name"`
	Source      string `json:"Source"`
	Destination string `json:"Destination"`
	RW          bool   `json:"RW"`
}

type dContainer struct {
	ID     string            `json:"Id"`
	Names  []string          `json:"Names"`
	Image  string            `json:"Image"`
	State  string            `json:"State"`
	Labels map[string]string `json:"Labels"`
	Mounts []dMount          `json:"Mounts"`
}

func (c dContainer) Name() string {
	if len(c.Names) > 0 {
		return strings.TrimPrefix(c.Names[0], "/")
	}
	return c.ID[:12]
}

func dockerSocket() string {
	if s := os.Getenv("BBS_DOCKER_SOCKET"); s != "" {
		return strings.TrimPrefix(s, "unix://")
	}
	if h := os.Getenv("DOCKER_HOST"); strings.HasPrefix(h, "unix://") {
		return strings.TrimPrefix(h, "unix://")
	}
	return "/var/run/docker.sock"
}

func newDocker() *dockerClient {
	if runtime.GOOS == "windows" {
		return nil
	}
	sock := dockerSocket()
	if fi, err := os.Stat(sock); err != nil || fi.Mode()&os.ModeSocket == 0 {
		return nil
	}
	tr := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(ctx, "unix", sock)
	}}
	return &dockerClient{sock: sock, hc: &http.Client{Transport: tr, Timeout: 5 * time.Minute}}
}

// dockerAvailable meldet dem Server, ob auf diesem Rechner Docker erreichbar ist.
func dockerAvailable() bool {
	d := newDocker()
	if d == nil {
		return false
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	code, _, err := d.do(ctx, "GET", "/_ping", nil)
	return err == nil && code == 200
}

func (d *dockerClient) do(ctx context.Context, method, p string, body any) (int, []byte, error) {
	var rd io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, "http://docker"+p, rd)
	if err != nil {
		return 0, nil, err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := d.hc.Do(req)
	if err != nil {
		return 0, nil, fmt.Errorf("Docker nicht erreichbar (%s): %w", d.sock, err)
	}
	defer resp.Body.Close()
	out, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, out, nil
}

func (d *dockerClient) list(ctx context.Context) ([]dContainer, error) {
	code, b, err := d.do(ctx, "GET", "/containers/json?all=true", nil)
	if err != nil {
		return nil, err
	}
	if code != 200 {
		return nil, fmt.Errorf("Docker antwortet %d: %s", code, strings.TrimSpace(string(b)))
	}
	var cs []dContainer
	return cs, json.Unmarshal(b, &cs)
}

func (d *dockerClient) inspect(ctx context.Context, id string) (map[string]any, []byte, error) {
	code, b, err := d.do(ctx, "GET", "/containers/"+id+"/json", nil)
	if err != nil {
		return nil, nil, err
	}
	if code != 200 {
		return nil, nil, fmt.Errorf("Container %s: Docker antwortet %d", id, code)
	}
	var m map[string]any
	return m, b, json.Unmarshal(b, &m)
}

func (d *dockerClient) stop(ctx context.Context, id string, timeout int) error {
	code, b, err := d.do(ctx, "POST", fmt.Sprintf("/containers/%s/stop?t=%d", id, timeout), nil)
	if err != nil {
		return err
	}
	if code != 204 && code != 304 {
		return fmt.Errorf("Anhalten fehlgeschlagen (%d): %s", code, strings.TrimSpace(string(b)))
	}
	return nil
}

func (d *dockerClient) start(ctx context.Context, id string) error {
	code, b, err := d.do(ctx, "POST", "/containers/"+id+"/start", nil)
	if err != nil {
		return err
	}
	if code != 204 && code != 304 {
		return fmt.Errorf("Starten fehlgeschlagen (%d): %s", code, strings.TrimSpace(string(b)))
	}
	return nil
}

// exec führt einen Befehl im Container aus. stdout geht nach out, optional wird stdin eingespeist.
func (d *dockerClient) exec(ctx context.Context, id string, cmd []string, stdin io.Reader, out io.Writer) (int, string, error) {
	code, b, err := d.do(ctx, "POST", "/containers/"+id+"/exec", map[string]any{
		"AttachStdin": stdin != nil, "AttachStdout": true, "AttachStderr": true, "Tty": false, "Cmd": cmd,
	})
	if err != nil {
		return -1, "", err
	}
	if code != 201 {
		return -1, "", fmt.Errorf("exec anlegen fehlgeschlagen (%d): %s", code, strings.TrimSpace(string(b)))
	}
	var created struct {
		ID string `json:"Id"`
	}
	_ = json.Unmarshal(b, &created)

	var dl net.Dialer
	conn, err := dl.DialContext(ctx, "unix", d.sock)
	if err != nil {
		return -1, "", err
	}
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { conn.Close() })
	defer stop()
	payload := []byte(`{"Detach":false,"Tty":false}`)
	fmt.Fprintf(conn, "POST /exec/%s/start HTTP/1.1\r\nHost: docker\r\nContent-Type: application/json\r\n"+
		"Connection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: %d\r\n\r\n", created.ID, len(payload))
	conn.Write(payload)
	br := bufio.NewReaderSize(conn, 64*1024)
	resp, err := http.ReadResponse(br, nil)
	if err != nil {
		return -1, "", fmt.Errorf("exec starten: %w", err)
	}
	var src io.Reader = br
	if resp.StatusCode == 200 {
		src = resp.Body
	} else if resp.StatusCode != 101 {
		msg, _ := io.ReadAll(resp.Body)
		return -1, "", fmt.Errorf("exec starten fehlgeschlagen (%d): %s", resp.StatusCode, strings.TrimSpace(string(msg)))
	}
	if stdin != nil {
		go func() {
			io.Copy(conn, stdin)
			if uc, ok := conn.(*net.UnixConn); ok {
				uc.CloseWrite()
			}
		}()
	}
	var stderr bytes.Buffer
	hdr := make([]byte, 8)
	for {
		if _, err := io.ReadFull(src, hdr); err != nil {
			break
		}
		n := int64(binary.BigEndian.Uint32(hdr[4:8]))
		var w io.Writer = io.Discard
		switch hdr[0] {
		case 1:
			if out != nil {
				w = out
			}
		case 2:
			w = &limitedBuf{b: &stderr, max: 64 * 1024}
		}
		if _, err := io.CopyN(w, src, n); err != nil {
			return -1, stderr.String(), fmt.Errorf("Ausgabe lesen: %w", err)
		}
	}
	if ctx.Err() != nil {
		return -1, stderr.String(), ctx.Err()
	}
	// Exitcode abfragen (kann kurz nach Stream-Ende noch "running" sein)
	for i := 0; i < 50; i++ {
		_, ib, err := d.do(ctx, "GET", "/exec/"+created.ID+"/json", nil)
		if err != nil {
			return -1, stderr.String(), err
		}
		var st struct {
			Running  bool `json:"Running"`
			ExitCode int  `json:"ExitCode"`
		}
		_ = json.Unmarshal(ib, &st)
		if !st.Running {
			return st.ExitCode, stderr.String(), nil
		}
		time.Sleep(200 * time.Millisecond)
	}
	return -1, stderr.String(), fmt.Errorf("Befehl beendet sich nicht")
}

type limitedBuf struct {
	b   *bytes.Buffer
	max int
}

func (l *limitedBuf) Write(p []byte) (int, error) {
	if room := l.max - l.b.Len(); room > 0 {
		if len(p) > room {
			l.b.Write(p[:room])
		} else {
			l.b.Write(p)
		}
	}
	return len(p), nil
}

// ---------------------------------------------------------------- Stacks, Datenbanken, Pfade

type dGroup struct {
	Name       string
	Kind       string // compose | container
	Containers []dContainer
	WorkDir    string // Ordner mit compose.yaml/.env (wie Docker ihn kennt)
}

func groupContainers(cs []dContainer) []dGroup {
	idx := map[string]*dGroup{}
	order := []string{}
	for _, c := range cs {
		name, kind := c.Labels["com.docker.compose.project"], "compose"
		if name == "" {
			name, kind = c.Name(), "container"
		}
		g, ok := idx[name]
		if !ok {
			g = &dGroup{Name: name, Kind: kind, WorkDir: c.Labels["com.docker.compose.project.working_dir"]}
			idx[name] = g
			order = append(order, name)
		}
		g.Containers = append(g.Containers, c)
	}
	sort.Strings(order)
	out := []dGroup{}
	for _, n := range order {
		out = append(out, *idx[n])
	}
	return out
}

// dbKind erkennt Datenbank-Container am Image-Namen.
func dbKind(image string) string {
	im := strings.ToLower(image)
	if i := strings.LastIndex(im, "@"); i > 0 {
		im = im[:i]
	}
	switch {
	case strings.Contains(im, "postgres") || strings.Contains(im, "pgvecto") || strings.Contains(im, "postgis") ||
		strings.Contains(im, "timescale"):
		return "postgres"
	case strings.Contains(im, "mariadb") || strings.Contains(im, "mysql") || strings.Contains(im, "percona"):
		return "mysql"
	case strings.Contains(im, "mongo"):
		return "mongo"
	case strings.Contains(im, "redis") || strings.Contains(im, "valkey") || strings.Contains(im, "keydb"):
		return "cache"
	}
	return ""
}

const pgDump = `exec pg_dumpall -U "${POSTGRES_USER:-postgres}" --clean --if-exists`
const pgImport = `exec psql -U "${POSTGRES_USER:-postgres}" -d postgres -q -f -`
const pgPing = `psql -U "${POSTGRES_USER:-postgres}" -d postgres -tAc 'SELECT 1'`
const myPrefix = `C=mariadb-dump; command -v $C >/dev/null 2>&1 || C=mysqldump; Q=mariadb; command -v $Q >/dev/null 2>&1 || Q=mysql; ` +
	`P="${MARIADB_ROOT_PASSWORD:-$MYSQL_ROOT_PASSWORD}"; U=root; ` +
	`if [ -z "$P" ]; then U="${MARIADB_USER:-$MYSQL_USER}"; P="${MARIADB_PASSWORD:-$MYSQL_PASSWORD}"; fi; export MYSQL_PWD="$P"; `
const myDump = myPrefix + `if [ "$U" = root ]; then exec $C -uroot --all-databases --single-transaction --routines --events --triggers; ` +
	`else exec $C -u"$U" --single-transaction --routines --triggers --databases "${MARIADB_DATABASE:-$MYSQL_DATABASE}"; fi`
const myImport = myPrefix + `exec $Q -u"$U"`
const myPing = myPrefix + `$Q -u"$U" -e 'SELECT 1'`

func dumpCmd(kind string) []string {
	switch kind {
	case "postgres":
		return []string{"sh", "-c", pgDump}
	case "mysql":
		return []string{"sh", "-c", myDump}
	}
	return nil
}

var skipDest = map[string]bool{"/var/run/docker.sock": true, "/run/docker.sock": true, "/etc/localtime": true,
	"/etc/timezone": true, "/etc/hosts": true, "/etc/resolv.conf": true, "/etc/hostname": true}

func hostRoot() string { return os.Getenv("BBS_HOST_ROOT") }

// hp: Host-Pfad so, wie der Agent ihn sieht (im Container mit BBS_HOST_ROOT=/host z. B. /host/volume1/…)
func hp(p string) string {
	if r := hostRoot(); r != "" && !strings.HasPrefix(p, r+"/") {
		return filepath.Join(r, p)
	}
	return p
}

func exists(p string) bool { _, err := os.Stat(p); return err == nil }

// resolveDir übersetzt einen Ordner, den Docker aus Sicht eines anderen Containers kennt
// (z. B. Compose-Ordner von Dockhand /app/data/stacks/…), in den echten Host-Pfad.
func resolveDir(dir string, all []dContainer) string {
	if dir == "" {
		return ""
	}
	if exists(hp(dir)) {
		return hp(dir)
	}
	best, bestLen := "", 0
	for _, c := range all {
		for _, m := range c.Mounts {
			if m.Type != "bind" || m.Destination == "/" {
				continue
			}
			if (dir == m.Destination || strings.HasPrefix(dir, m.Destination+"/")) && len(m.Destination) > bestLen {
				cand := hp(m.Source + strings.TrimPrefix(dir, m.Destination))
				if exists(cand) {
					best, bestLen = cand, len(m.Destination)
				}
			}
		}
	}
	return best
}

var dockerCache struct {
	at time.Time
	ok bool
}

// dockerAvailableCached prüft höchstens einmal pro Minute.
func dockerAvailableCached() bool {
	if time.Since(dockerCache.at) > time.Minute {
		dockerCache.ok, dockerCache.at = dockerAvailable(), time.Now()
	}
	return dockerCache.ok
}

var hexID = regexp.MustCompile(`/containers/([0-9a-f]{64})/`)

// selfContainerID: läuft der Agent selbst in einem Container, darf er sich nie anhalten.
func selfContainerID() string {
	b, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil {
		return ""
	}
	if m := hexID.FindSubmatch(b); m != nil {
		return string(m[1])
	}
	return ""
}

func isServerContainer(c dContainer) bool {
	im := strings.ToLower(c.Image)
	return strings.Contains(im, "backupbutsmart") && !strings.Contains(im, "agent")
}

// startOrder sortiert Container so, dass Abhängigkeiten (depends_on) zuerst starten.
func startOrder(cs []dContainer) []dContainer {
	bySvc := map[string]dContainer{}
	for _, c := range cs {
		bySvc[c.Labels["com.docker.compose.service"]] = c
	}
	seen := map[string]bool{}
	out := []dContainer{}
	var visit func(c dContainer)
	visit = func(c dContainer) {
		if seen[c.ID] {
			return
		}
		seen[c.ID] = true
		for _, dep := range strings.Split(c.Labels["com.docker.compose.depends_on"], ",") {
			svc := strings.SplitN(strings.TrimSpace(dep), ":", 2)[0]
			if d, ok := bySvc[svc]; ok && svc != "" {
				visit(d)
			}
		}
		out = append(out, c)
	}
	// Datenbanken zuerst, falls keine depends_on-Angaben existieren
	sorted := append([]dContainer{}, cs...)
	sort.SliceStable(sorted, func(i, j int) bool {
		return dbKind(sorted[i].Image) != "" && dbKind(sorted[j].Image) == ""
	})
	for _, c := range sorted {
		visit(c)
	}
	return out
}

func safeName(s string) string {
	return regexp.MustCompile(`[^A-Za-z0-9._-]+`).ReplaceAllString(s, "_")
}

// ---------------------------------------------------------------- Übersicht für die WebUI

func dockerList(ctx context.Context) (any, error) {
	d := newDocker()
	if d == nil {
		return nil, fmt.Errorf("Docker ist auf diesem Rechner nicht erreichbar (%s). Läuft der Agent als Container, den Socket einbinden: -v /var/run/docker.sock:/var/run/docker.sock", dockerSocket())
	}
	cs, err := d.list(ctx)
	if err != nil {
		return nil, err
	}
	self := selfContainerID()
	groups := []map[string]any{}
	for _, g := range groupContainers(cs) {
		list := []map[string]any{}
		for _, c := range g.Containers {
			ms := []map[string]any{}
			for _, m := range c.Mounts {
				if m.Type != "bind" && m.Type != "volume" {
					continue
				}
				ms = append(ms, map[string]any{"type": m.Type, "source": m.Source, "dest": m.Destination, "rw": m.RW,
					"skip":      skipDest[m.Destination] || strings.HasSuffix(m.Source, "docker.sock"),
					"reachable": exists(hp(m.Source))})
			}
			list = append(list, map[string]any{"name": c.Name(), "image": c.Image, "state": c.State,
				"db": dbKind(c.Image), "mounts": ms, "self": c.ID == self, "server": isServerContainer(c)})
		}
		wd := resolveDir(g.WorkDir, cs)
		groups = append(groups, map[string]any{"name": g.Name, "kind": g.Kind, "containers": list,
			"workdir": g.WorkDir, "workdir_resolved": wd})
	}
	return map[string]any{"groups": groups, "host_root": hostRoot(), "in_container": self != ""}, nil
}

// ---------------------------------------------------------------- Backup

type dockerSel struct {
	Name string `json:"name"`
	Mode string `json:"mode"` // running | stop | dump
}

func dockerOpts(job *Job) (sel []dockerSel, skipRO, includeDB bool, maxStop time.Duration) {
	dm, _ := job.Options["docker"].(map[string]any)
	b, _ := json.Marshal(dm["groups"])
	_ = json.Unmarshal(b, &sel)
	skipRO = boolParam(dm, "skip_readonly", true)
	includeDB = boolParam(dm, "include_db_files", false)
	m := intParam(dm, "max_stop_min")
	if m <= 0 {
		m = 60
	}
	return sel, skipRO, includeDB, time.Duration(m) * time.Minute
}

func isDockerJob(job *Job) bool {
	if job == nil {
		return false
	}
	_, ok := job.Options["docker"].(map[string]any)
	return ok
}

func dumpDir(ag *Agent, group string) string {
	return filepath.Join(ag.cfg.DataDir, "docker-dumps", safeName(group))
}

// startAll startet die angehaltenen Container wieder – auch wenn das Backup abgebrochen wurde.
func startAll(d *dockerClient, rep *Reporter, cs []dContainer, since time.Time) error {
	var firstErr error
	for _, c := range startOrder(cs) {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
		err := d.start(ctx, c.ID)
		cancel()
		if err != nil {
			rep.Logf("  ✕ %s konnte nicht gestartet werden: %v", c.Name(), err)
			if firstErr == nil {
				firstErr = err
			}
			continue
		}
		rep.Logf("  ▶ %s gestartet (war %s angehalten)", c.Name(), time.Since(since).Round(time.Second))
	}
	return firstErr
}

// Angehaltene Container werden auf der Platte vermerkt: Wird der Agent während der Sicherung beendet
// (Update, Neustart, Stromausfall), startet er sie beim nächsten Mal wieder. Docker selbst täte das
// nicht – bewusst gestoppte Container bleiben trotz "restart: unless-stopped" aus.
var dockerMu sync.Mutex // hält Sicherung und Nachholen auseinander

func stoppedFile(cfg *Config) string { return filepath.Join(cfg.DataDir, "docker-stopped.json") }

func rememberStopped(cfg *Config, cs []dContainer) error {
	b, _ := json.Marshal(cs)
	tmp := stoppedFile(cfg) + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, stoppedFile(cfg))
}

// restartRemembered startet vermerkte Container und liefert true, wenn nichts mehr offen ist.
// dockerMu muss gehalten werden.
func restartRemembered(cfg *Config) bool {
	b, err := os.ReadFile(stoppedFile(cfg))
	if err != nil {
		return true
	}
	var cs, open []dContainer
	_ = json.Unmarshal(b, &cs)
	d := newDocker()
	if d == nil {
		return false
	}
	for _, c := range startOrder(cs) {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
		code, _, err := d.do(ctx, "POST", "/containers/"+c.ID+"/start", nil)
		cancel()
		switch {
		case err == nil && (code == 204 || code == 304):
			log.Printf("Container %s wieder gestartet (war für eine unterbrochene Sicherung angehalten)", c.Name())
		case err == nil && code == 404: // inzwischen gelöscht oder neu angelegt
		default:
			log.Printf("Container %s konnte nicht gestartet werden (Status %d, %v)", c.Name(), code, err)
			open = append(open, c)
		}
	}
	if len(open) > 0 {
		_ = rememberStopped(cfg, open)
		return false
	}
	_ = os.Remove(stoppedFile(cfg))
	return true
}

// recoverStopped läuft beim Agent-Start; Docker ist nach einem Neustart evtl. noch nicht bereit.
func recoverStopped(cfg *Config) {
	for i := 0; i < 60; i++ {
		dockerMu.Lock()
		done := restartRemembered(cfg)
		dockerMu.Unlock()
		if done {
			return
		}
		time.Sleep(10 * time.Second)
	}
}

func dockerBackup(ctx context.Context, ag *Agent, e *ResticEngine, r Run) (any, error) {
	if r.Job == nil {
		return nil, fmt.Errorf("kein Job übermittelt")
	}
	d := newDocker()
	if d == nil {
		return nil, fmt.Errorf("Docker ist auf diesem Rechner nicht erreichbar (%s)", dockerSocket())
	}
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	if err := e.ensureRepo(ctx); err != nil {
		return nil, err
	}
	dockerMu.Lock()
	defer dockerMu.Unlock()
	restartRemembered(ag.cfg)
	sel, skipRO, includeDB, maxStop := dockerOpts(r.Job)
	if len(sel) == 0 {
		return nil, fmt.Errorf("keine Container/Stacks ausgewählt")
	}
	all, err := d.list(ctx)
	if err != nil {
		return nil, err
	}
	groups := map[string]dGroup{}
	for _, g := range groupContainers(all) {
		groups[g.Name] = g
	}
	self := selfContainerID()
	total := map[string]float64{}
	warn := false
	failed := []string{}
	var lastCode, lastErrN int
	for i, s := range sel {
		if ctx.Err() != nil {
			break
		}
		g, ok := groups[s.Name]
		if !ok {
			e.rep.Logf("⚠ Stack/Container %q gibt es nicht mehr – übersprungen.", s.Name)
			warn = true
			continue
		}
		e.rep.Logf("── [%d/%d] %s (%s) ──", i+1, len(sel), g.Name, map[string]string{"stop": "anhalten", "dump": "Datenbank-Dump", "running": "laufen lassen"}[s.Mode])
		st, code, errN, gerr := dockerGroup(ctx, ag, e, d, r, g, s.Mode, all, self, skipRO, includeDB, maxStop)
		if gerr != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			e.rep.Logf("✕ %s: %v", g.Name, gerr)
			failed = append(failed, g.Name)
			continue
		}
		if errN > 0 || code == 3 {
			warn = true
		}
		lastCode, lastErrN = code, errN
		for _, k := range []string{"data_added", "total_bytes_processed", "total_files", "files_new", "files_changed"} {
			total[k] += toF(st[k])
		}
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	stats := map[string]any{"stacks": len(sel), "stacks_failed": len(failed)}
	for k, v := range total {
		stats[k] = v
	}
	e.rep.Stats(stats)
	if len(failed) == len(sel) {
		return stats, fmt.Errorf("kein Stack konnte gesichert werden")
	}
	res, ferr := e.finishBackup(ctx, r, stats, lastCode, lastErrN)
	if len(failed) > 0 {
		e.rep.Logf("Nicht gesichert: %s", strings.Join(failed, ", "))
		return res, errWarning
	}
	if warn && ferr == nil {
		return res, errWarning
	}
	return res, ferr
}

func dockerGroup(ctx context.Context, ag *Agent, e *ResticEngine, d *dockerClient, r Run, g dGroup, mode string,
	all []dContainer, self string, skipRO, includeDB bool, maxStop time.Duration) (map[string]any, int, int, error) {
	dir := dumpDir(ag, g.Name)
	_ = os.RemoveAll(dir)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, 0, 0, err
	}
	defer os.RemoveAll(dir)

	// Container-Konfiguration (docker inspect) mitsichern – hilft beim Neuaufbau
	for _, c := range g.Containers {
		if _, raw, err := d.inspect(ctx, c.ID); err == nil {
			_ = os.WriteFile(filepath.Join(dir, safeName(c.Name())+".inspect.json"), raw, 0o600)
		}
	}

	// Datenbank-Dumps
	dumped := map[string]bool{}
	if mode == "dump" {
		for _, c := range g.Containers {
			kind := dbKind(c.Image)
			cmd := dumpCmd(kind)
			if cmd == nil || c.State != "running" {
				if kind == "mongo" {
					e.rep.Logf("  ⚠ %s: MongoDB-Dump wird noch nicht unterstützt – Stack wird stattdessen angehalten.", c.Name())
					mode = "stop"
				}
				continue
			}
			file := filepath.Join(dir, safeName(c.Name())+"."+kind+".sql")
			f, err := os.OpenFile(file, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
			if err != nil {
				return nil, 0, 0, err
			}
			t0 := time.Now()
			code, stderr, err := d.exec(ctx, c.ID, cmd, nil, f)
			f.Close()
			fi, _ := os.Stat(file)
			var size int64
			if fi != nil {
				size = fi.Size()
			}
			if err != nil || code != 0 || size == 0 {
				msg := strings.TrimSpace(stderr)
				if err != nil {
					msg = err.Error()
				}
				e.rep.Logf("  ⚠ Dump von %s fehlgeschlagen (Exitcode %d): %s – Stack wird stattdessen angehalten.", c.Name(), code, lastLines(msg, 3))
				_ = os.Remove(file)
				mode = "stop"
				break
			}
			dumped[c.ID] = true
			e.rep.Logf("  ✓ %s-Dump von %s: %s in %s", kind, c.Name(), humanBytes(float64(size)), time.Since(t0).Round(time.Second))
		}
		if mode == "stop" {
			dumped = map[string]bool{}
			for _, f := range mustGlob(filepath.Join(dir, "*.sql")) {
				os.Remove(f)
			}
		}
	}

	// Pfade einsammeln
	seen := map[string]bool{}
	paths := []string{dir}
	add := func(p, why string) {
		if p == "" || seen[p] {
			return
		}
		seen[p] = true
		if !exists(p) {
			e.rep.Logf("  ⚠ %s nicht erreichbar (%s) – übersprungen. Läuft der Agent als Container, den Ordner einbinden.", p, why)
			return
		}
		paths = append(paths, p)
	}
	for _, c := range g.Containers {
		for _, m := range c.Mounts {
			if (m.Type != "bind" && m.Type != "volume") || skipDest[m.Destination] || strings.HasSuffix(m.Source, "docker.sock") {
				continue
			}
			if skipRO && !m.RW {
				e.rep.Logf("  – %s (%s) ist schreibgeschützt eingebunden – ausgelassen.", m.Source, c.Name())
				continue
			}
			if dumped[c.ID] && !includeDB {
				e.rep.Logf("  – Datenbank-Dateien %s von %s ausgelassen (Dump wird gesichert).", m.Source, c.Name())
				continue
			}
			add(hp(m.Source), c.Name()+":"+m.Destination)
		}
	}
	if wd := resolveDir(g.WorkDir, all); wd != "" {
		add(wd, "Compose-Ordner")
	} else if g.WorkDir != "" {
		e.rep.Logf("  ⚠ Compose-Ordner %s nicht gefunden – compose.yaml wird nicht mitgesichert.", g.WorkDir)
	}
	paths = dedupePaths(paths)

	// Anhalten
	var stopped []dContainer
	var since time.Time
	defer func() {
		if len(stopped) > 0 {
			if err := startAll(d, e.rep, stopped, since); err == nil {
				_ = os.Remove(stoppedFile(ag.cfg))
			}
		}
	}()
	if mode == "stop" {
		order := startOrder(g.Containers)
		for i := len(order) - 1; i >= 0; i-- {
			c := order[i]
			if c.State != "running" {
				continue
			}
			if c.ID == self {
				e.rep.Logf("  – %s ist der Agent selbst – läuft weiter.", c.Name())
				continue
			}
			if isServerContainer(c) {
				e.rep.Logf("  – %s ist der BACKUPbutSMART-Server – läuft weiter (dafür gibt es die Server-Sicherung).", c.Name())
				continue
			}
			if since.IsZero() {
				since = time.Now()
			}
			// Vor dem Anhalten vormerken: auch bei Abbruch oder Zeitüberschreitung kann Docker ihn noch stoppen
			stopped = append(stopped, c)
			if err := rememberStopped(ag.cfg, stopped); err != nil {
				return nil, 0, 0, fmt.Errorf("angehaltene Container können nicht vermerkt werden: %w", err)
			}
			if err := d.stop(ctx, c.ID, 60); err != nil {
				e.rep.Logf("  ✕ %s anhalten fehlgeschlagen: %v", c.Name(), err)
				return nil, 0, 0, fmt.Errorf("Container %s ließ sich nicht anhalten", c.Name())
			}
			e.rep.Logf("  ⏸ %s angehalten", c.Name())
		}
	}

	gctx := ctx
	if len(stopped) > 0 {
		var cancel context.CancelFunc
		gctx, cancel = context.WithTimeout(ctx, maxStop)
		defer cancel()
	}
	st, code, errN, err := e.snapshotPaths(gctx, r, paths, []string{"stack-" + safeName(g.Name)})
	if err != nil && gctx.Err() == context.DeadlineExceeded && ctx.Err() == nil {
		return nil, code, errN, fmt.Errorf("länger als %s angehalten – Backup abgebrochen, Container werden wieder gestartet", maxStop)
	}
	return st, code, errN, err
}

func mustGlob(p string) []string { m, _ := filepath.Glob(p); return m }

// dedupePaths entfernt Pfade, die in einem anderen enthalten sind.
func dedupePaths(ps []string) []string {
	sort.Strings(ps)
	out := []string{}
	for _, p := range ps {
		if len(out) > 0 {
			last := out[len(out)-1]
			if p == last || strings.HasPrefix(p, strings.TrimRight(last, "/")+"/") {
				continue
			}
		}
		out = append(out, p)
	}
	return out
}

// ---------------------------------------------------------------- Wiederherstellung am Originalort

func dockerRestore(ctx context.Context, ag *Agent, e *ResticEngine, r Run) (any, error) {
	d := newDocker()
	if d == nil {
		return nil, fmt.Errorf("Docker ist auf diesem Rechner nicht erreichbar – für eine Wiederherstellung am Originalort nötig")
	}
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	snap := strParam(r.Params, "snapshot")
	out, err := e.run(ctx, "snapshots", "--json", "--no-lock", snap)
	if err != nil {
		return nil, fmt.Errorf("Version nicht lesbar: %s", lastLines(out, 3))
	}
	var sn []map[string]any
	_ = json.Unmarshal([]byte(jsonPart(out)), &sn)
	group := ""
	if len(sn) > 0 {
		for _, t := range listParam(sn[0], "tags") {
			if strings.HasPrefix(t, "stack-") {
				group = strings.TrimPrefix(t, "stack-")
			}
		}
	}
	all, err := d.list(ctx)
	if err != nil {
		return nil, err
	}
	var g dGroup
	for _, x := range groupContainers(all) {
		if safeName(x.Name) == group {
			g = x
		}
	}
	self := selfContainerID()
	var stopped []dContainer
	since := time.Now()
	if group != "" && len(g.Containers) > 0 {
		e.rep.Logf("Stack %s wird für die Wiederherstellung angehalten …", g.Name)
		order := startOrder(g.Containers)
		for i := len(order) - 1; i >= 0; i-- {
			c := order[i]
			if c.State != "running" || c.ID == self || isServerContainer(c) {
				continue
			}
			stopped = append(stopped, c) // vor dem Anhalten: bei Abbruch kann Docker ihn trotzdem noch stoppen
			if err := d.stop(ctx, c.ID, 60); err != nil {
				_ = startAll(d, e.rep, stopped, since)
				return nil, fmt.Errorf("%s ließ sich nicht anhalten: %v", c.Name(), err)
			}
			e.rep.Logf("  ⏸ %s angehalten", c.Name())
		}
	} else if group != "" {
		e.rep.Logf("⚠ Stack %s läuft auf diesem Rechner nicht – Dateien werden nur zurückkopiert.", group)
	}
	started := false
	defer func() {
		if !started && len(stopped) > 0 {
			_ = startAll(d, e.rep, stopped, since)
		}
	}()

	res, err := e.Restore(ctx, r)
	if err != nil {
		return res, err
	}
	// Datenbank-Dumps einspielen
	dir := dumpDir(ag, group)
	if group != "" && boolParam(r.Params, "import_dumps", true) {
		dumps := mustGlob(filepath.Join(hp(dir), "*.sql"))
		if len(dumps) == 0 {
			dumps = mustGlob(filepath.Join(dir, "*.sql"))
		}
		byName := map[string]dContainer{}
		for _, c := range g.Containers {
			byName[safeName(c.Name())] = c
		}
		order := startOrder(stopped)
		startedDB := map[string]bool{}
		for _, f := range dumps {
			base := filepath.Base(f)
			parts := strings.Split(strings.TrimSuffix(base, ".sql"), ".")
			if len(parts) < 2 {
				continue
			}
			kind := parts[len(parts)-1]
			c, ok := byName[strings.Join(parts[:len(parts)-1], ".")]
			if !ok {
				e.rep.Logf("⚠ Kein Container für %s gefunden – Dump liegt unter %s", base, f)
				continue
			}
			if err := d.start(ctx, c.ID); err != nil {
				return res, fmt.Errorf("%s starten: %v", c.Name(), err)
			}
			startedDB[c.ID] = true
			ping, imp := []string{"sh", "-c", pgPing}, []string{"sh", "-c", pgImport}
			if kind == "mysql" {
				ping, imp = []string{"sh", "-c", myPing}, []string{"sh", "-c", myImport}
			}
			e.rep.Logf("Warte, bis %s bereit ist …", c.Name())
			ready := false
			for i := 0; i < 90 && ctx.Err() == nil; i++ {
				if code, _, err := d.exec(ctx, c.ID, ping, nil, nil); err == nil && code == 0 {
					ready = true
					break
				}
				time.Sleep(2 * time.Second)
			}
			if !ready {
				return res, fmt.Errorf("%s wurde nicht bereit – Dump liegt unter %s und kann von Hand eingespielt werden", c.Name(), f)
			}
			fh, err := os.Open(f)
			if err != nil {
				return res, err
			}
			code, stderr, err := d.exec(ctx, c.ID, imp, fh, nil)
			fh.Close()
			if err != nil || code != 0 {
				return res, fmt.Errorf("Dump in %s einspielen fehlgeschlagen (Exitcode %d): %s", c.Name(), code, lastLines(stderr, 4))
			}
			if strings.TrimSpace(stderr) != "" {
				e.rep.Logf("Hinweise beim Einspielen: %s", lastLines(stderr, 4))
			}
			e.rep.Logf("✓ Dump %s in %s eingespielt", base, c.Name())
		}
		rest := []dContainer{}
		for _, c := range order {
			if !startedDB[c.ID] {
				rest = append(rest, c)
			}
		}
		started = true
		if err := startAll(d, e.rep, rest, since); err != nil {
			return res, errWarning
		}
		_ = os.RemoveAll(dir)
	}
	return res, nil
}
