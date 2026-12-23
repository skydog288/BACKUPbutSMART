// BACKUPbutSMART Agent – holt Aufträge vom Server und führt Backups mit restic oder rsync aus.
package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"maps"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

var Version = "1.1.2" // wird beim Docker-Build aus der Datei VERSION gesetzt

type Config struct {
	ServerURL   string `json:"server_url"`
	AgentToken  string `json:"agent_token"`
	AgentID     int    `json:"agent_id"`
	DataDir     string `json:"data_dir"`
	ResticPath  string `json:"restic_path,omitempty"`
	RsyncPath   string `json:"rsync_path,omitempty"`
	SSHPath     string `json:"ssh_path,omitempty"`
	InsecureTLS bool   `json:"insecure_tls,omitempty"`
}

func defaultConfigPath() string {
	if runtime.GOOS == "windows" {
		pd := os.Getenv("ProgramData")
		if pd == "" {
			pd = `C:\ProgramData`
		}
		return filepath.Join(pd, "BACKUPbutSMART", "agent.json")
	}
	if runtime.GOOS == "darwin" {
		// /etc ist unter macOS nur ein Link nach /private/etc – /usr/local bleibt bei Updates erhalten.
		return "/usr/local/etc/backupbutsmart/agent.json"
	}
	return "/etc/backupbutsmart/agent.json"
}

func defaultDataDir() string {
	if d := os.Getenv("BBS_DATA_DIR"); d != "" {
		return d
	}
	if runtime.GOOS == "windows" {
		pd := os.Getenv("ProgramData")
		if pd == "" {
			pd = `C:\ProgramData`
		}
		return filepath.Join(pd, "BACKUPbutSMART")
	}
	if runtime.GOOS == "darwin" {
		return "/usr/local/var/backupbutsmart"
	}
	return "/var/lib/backupbutsmart"
}

func loadConfig(p string) (*Config, error) {
	b, err := os.ReadFile(p)
	if err != nil {
		return nil, err
	}
	c := &Config{}
	if err := json.Unmarshal(b, c); err != nil {
		return nil, err
	}
	if c.DataDir == "" {
		c.DataDir = defaultDataDir()
	}
	c.ServerURL = strings.TrimRight(c.ServerURL, "/")
	return c, nil
}

func saveConfig(p string, c *Config) error {
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return err
	}
	b, _ := json.MarshalIndent(c, "", "  ")
	if err := os.WriteFile(p, b, 0o600); err != nil {
		return err
	}
	restrictFile(p)
	return nil
}

// ---------------------------------------------------------------- HTTP

type API struct {
	cfg    *Config
	client *http.Client
}

func newAPI(c *Config) *API {
	tr := http.DefaultTransport.(*http.Transport).Clone()
	if c.InsecureTLS {
		tr.TLSClientConfig = &tls.Config{InsecureSkipVerify: true} //nolint:gosec – bewusst wählbar für Self-Signed
	}
	return &API{cfg: c, client: &http.Client{Timeout: 90 * time.Second, Transport: tr}}
}

// httpError: der Server hat geantwortet, aber mit einem Fehlerstatus.
type httpError struct {
	code int
	msg  string
}

func (e *httpError) Error() string { return fmt.Sprintf("server antwortet %d: %s", e.code, e.msg) }

// rejected: Wiederholen ist zwecklos (z. B. Lauf gelöscht oder Agent deaktiviert).
func rejected(err error) bool {
	var he *httpError
	return errors.As(err, &he) && he.code >= 400 && he.code < 500 && he.code != 408 && he.code != 429
}

func (a *API) post(path string, in any, out any) error {
	b, _ := json.Marshal(in)
	req, err := http.NewRequest("POST", a.cfg.ServerURL+path, bytes.NewReader(b))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	if a.cfg.AgentToken != "" {
		req.Header.Set("Authorization", "Bearer "+a.cfg.AgentToken)
	}
	resp, err := a.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	if resp.StatusCode >= 300 {
		return &httpError{resp.StatusCode, strings.TrimSpace(string(body))}
	}
	if out != nil {
		return json.Unmarshal(body, out)
	}
	return nil
}

// ---------------------------------------------------------------- Aufträge

type Target struct {
	ID           int    `json:"id"`
	Name         string `json:"name"`
	Type         string `json:"type"`
	Path         string `json:"path"`
	Host         string `json:"host"`
	Port         string `json:"port"`
	User         string `json:"user"`
	URL          string `json:"url"`
	RepoPassword string `json:"repo_password"`
	SSHKey       string `json:"ssh_key"`
	SMBUser      string `json:"smb_user"`
	SMBPassword  string `json:"smb_password"`
	RestUser     string `json:"rest_user"`
	RestPassword string `json:"rest_password"`
	S3Endpoint   string `json:"s3_endpoint"`
	S3Bucket     string `json:"s3_bucket"`
	S3Prefix     string `json:"s3_prefix"`
	S3Region     string `json:"s3_region"`
	S3AccessKey  string `json:"s3_access_key"`
	S3SecretKey  string `json:"s3_secret_key"`
	S3PathStyle  bool   `json:"s3_path_style"`
}

type Job struct {
	ID        int            `json:"id"`
	Name      string         `json:"name"`
	Paths     []string       `json:"paths"`
	Excludes  []string       `json:"excludes"`
	Retention map[string]int `json:"retention"`
	Options   map[string]any `json:"options"`
	AgentName string         `json:"agent_name"`
}

type Run struct {
	ID        int            `json:"id"`
	Kind      string         `json:"kind"`
	Params    map[string]any `json:"params"`
	AgentName string         `json:"agent_name"`
	Job       *Job           `json:"job"`
	Target    *Target        `json:"target"`
}

type PollResp struct {
	Runs         []Run `json:"runs"`
	Cancel       []int `json:"cancel"`
	PollInterval int   `json:"poll_interval"`
}

// Reporter sammelt Logzeilen und schickt sie gebündelt an den Server.
type Reporter struct {
	api   *API
	runID int
	mu    sync.Mutex
	buf   strings.Builder
	stats map[string]any
	dirty bool
	stop  chan struct{}
	done  chan struct{}
}

func newReporter(api *API, id int) *Reporter {
	r := &Reporter{api: api, runID: id, stop: make(chan struct{}), done: make(chan struct{})}
	go func() {
		t := time.NewTicker(3 * time.Second)
		defer t.Stop()
		defer close(r.done)
		for {
			select {
			case <-t.C:
				r.flush(nil)
			case <-r.stop:
				return
			}
		}
	}()
	return r
}

func (r *Reporter) Logf(format string, args ...any) {
	line := fmt.Sprintf(format, args...)
	log.Printf("[run %d] %s", r.runID, line)
	r.mu.Lock()
	r.buf.WriteString(time.Now().Format("15:04:05") + " " + line + "\n")
	r.mu.Unlock()
}

func (r *Reporter) Raw(s string) {
	r.mu.Lock()
	r.buf.WriteString(s)
	r.mu.Unlock()
}

func (r *Reporter) Stats(s map[string]any) {
	r.mu.Lock()
	r.stats = maps.Clone(s) // der Aufrufer ergänzt die Map später noch, während sie hier gesendet wird
	r.dirty = true
	r.mu.Unlock()
}

// flush sendet Log und Fortschritt. Klappt es nicht, bleibt beides für den nächsten Versuch erhalten.
func (r *Reporter) flush(extra map[string]any) error {
	r.mu.Lock()
	body := map[string]any{}
	text := r.buf.String()
	if text != "" {
		body["log"] = text
		r.buf.Reset()
	}
	sentStats := r.dirty
	if r.dirty {
		body["stats"] = r.stats
		r.dirty = false
	}
	r.mu.Unlock()
	for k, v := range extra {
		body[k] = v
	}
	if len(body) == 0 {
		return nil
	}
	err := r.api.post(fmt.Sprintf("/api/agent/runs/%d", r.runID), body, nil)
	if err != nil {
		log.Printf("Status senden fehlgeschlagen: %v", err)
		r.mu.Lock()
		newer := r.buf.String()
		r.buf.Reset()
		r.buf.WriteString(text + newer)
		r.dirty = r.dirty || sentStats
		r.mu.Unlock()
	}
	return err
}

// Finish meldet das Ergebnis. Ist der Server gerade nicht erreichbar (Update, Neustart), wird es
// bis zu 12 Stunden weiter versucht – sonst ginge das Ergebnis eines fertigen Backups verloren.
func (r *Reporter) Finish(status string, result any) {
	close(r.stop)
	<-r.done
	extra := map[string]any{"status": status}
	if result != nil {
		extra["result"] = result
	}
	wait := 3 * time.Second
	for end := time.Now().Add(12 * time.Hour); time.Now().Before(end); {
		if err := r.flush(extra); err == nil || rejected(err) {
			return
		}
		time.Sleep(wait)
		wait = min(wait*2, time.Minute)
	}
}

// ---------------------------------------------------------------- Ausführung

type Agent struct {
	cfg   *Config
	api   *API
	mu    sync.Mutex
	busy  map[int]context.CancelFunc
	light map[int]bool
}

func isLight(kind string) bool {
	return kind == "snapshots" || kind == "ls" || kind == "browse" || kind == "docker_ls"
}

var errWarning = errors.New("mit Warnungen abgeschlossen")

func (ag *Agent) execute(run Run) {
	ctx, cancel := context.WithCancel(context.Background())
	ag.mu.Lock()
	ag.busy[run.ID] = cancel
	if isLight(run.Kind) {
		ag.light[run.ID] = true
	}
	ag.mu.Unlock()
	defer func() {
		ag.mu.Lock()
		delete(ag.busy, run.ID)
		delete(ag.light, run.ID)
		ag.mu.Unlock()
		cancel()
	}()

	rep := newReporter(ag.api, run.ID)
	rep.Logf("BACKUPbutSMART Agent %s – Auftrag %q gestartet (restic %s: %s)", Version, run.Kind, nz(resticVersion(ag.cfg)), nz(resticBin(ag.cfg)))
	if run.Kind == "browse" {
		res, err := browseLocal(strParam(run.Params, "path"))
		if err != nil {
			rep.Logf("FEHLER: %v", err)
			rep.Finish("failed", nil)
			return
		}
		rep.Finish("success", res)
		return
	}
	if run.Kind == "docker_ls" {
		res, err := dockerList(ctx)
		if err != nil {
			rep.Logf("FEHLER: %v", err)
			rep.Finish("failed", nil)
			return
		}
		rep.Finish("success", res)
		return
	}
	if run.Kind == "install_restserver" {
		if err := installRestServer(ctx, ag, rep, strParam(run.Params, "token")); err != nil {
			rep.Logf("FEHLER: %v", err)
			rep.Finish("failed", nil)
			return
		}
		rep.Logf("REST-Server eingerichtet.")
		rep.Finish("success", nil)
		return
	}
	if run.Kind == "storagebox_key" {
		if err := storageBoxInstallKey(ctx, ag, rep, run.Target, strParam(run.Params, "pubkey"), strParam(run.Params, "password")); err != nil {
			rep.Logf("FEHLER: %v", err)
			rep.Finish("failed", nil)
			return
		}
		rep.Logf("Storage Box eingerichtet – das Ziel ist bereit.")
		rep.Finish("success", nil)
		return
	}
	if run.Target == nil {
		rep.Logf("FEHLER: kein Ziel übermittelt")
		rep.Finish("failed", nil)
		return
	}
	var eng Engine
	if run.Target.Type == "rsync" {
		eng = &RsyncEngine{ag: ag, t: run.Target, rep: rep}
	} else {
		eng = &ResticEngine{ag: ag, t: run.Target, rep: rep}
	}
	var result any
	var err error
	func() {
		defer func() {
			if p := recover(); p != nil {
				err = fmt.Errorf("interner Fehler: %v", p)
			}
		}()
		switch run.Kind {
		case "backup":
			err = runHooks(ctx, rep, run.Job, "pre_cmd")
			if err == nil {
				if re, ok := eng.(*ResticEngine); ok && isDockerJob(run.Job) {
					result, err = dockerBackup(ctx, ag, re, run)
				} else if isDockerJob(run.Job) {
					err = fmt.Errorf("Docker-Backups brauchen ein restic-Ziel (nicht rsync)")
				} else {
					result, err = eng.Backup(ctx, run)
				}
			}
			// Auch nach einem Abbruch ausführen: der Befehl macht oft rückgängig, was pre_cmd getan hat
			// (z. B. einen angehaltenen Dienst wieder starten).
			pctx := ctx
			if ctx.Err() != nil {
				var pcancel context.CancelFunc
				pctx, pcancel = context.WithTimeout(context.Background(), 10*time.Minute)
				defer pcancel()
			}
			if herr := runHooks(pctx, rep, run.Job, "post_cmd"); herr != nil {
				rep.Logf("Warnung: %v", herr)
				if err == nil {
					err = errWarning
				}
			}
		case "snapshots":
			result, err = eng.Snapshots(ctx, run)
		case "ls":
			result, err = eng.Ls(ctx, run)
		case "restore":
			if re, ok := eng.(*ResticEngine); ok && isDockerJob(run.Job) && boolParam(run.Params, "in_place", false) && runtime.GOOS != "windows" {
				result, err = dockerRestore(ctx, ag, re, run)
			} else {
				result, err = eng.Restore(ctx, run)
			}
		case "check":
			result, err = eng.Check(ctx, run)
		case "unlock":
			result, err = eng.Unlock(ctx, run)
		case "verify":
			if re, ok := eng.(*ResticEngine); ok {
				result, err = re.Verify(ctx, run)
			} else {
				err = fmt.Errorf("Wiederherstellungstest gibt es nur für restic-Ziele (rsync-Kopien sind direkt lesbar)")
			}
		case "selfbackup":
			if re, ok := eng.(*ResticEngine); ok {
				result, err = selfBackup(ctx, ag, re, run)
			} else {
				err = fmt.Errorf("Server-Sicherung braucht ein restic-Ziel (nicht rsync)")
			}
		default:
			err = fmt.Errorf("unbekannter Auftrag %q", run.Kind)
		}
	}()
	status := "success"
	switch {
	case ctx.Err() != nil:
		status = "cancelled"
		rep.Logf("Abgebrochen.")
	case errors.Is(err, errWarning):
		status = "warning"
		rep.Logf("Abgeschlossen mit Warnungen.")
	case err != nil:
		status = "failed"
		rep.Logf("FEHLER: %v", err)
	default:
		rep.Logf("Erfolgreich abgeschlossen.")
	}
	rep.Finish(status, result)
}

func runHooks(ctx context.Context, rep *Reporter, job *Job, key string) error {
	if job == nil || job.Options == nil {
		return nil
	}
	cmd, _ := job.Options[key].(string)
	cmd = strings.TrimSpace(cmd)
	if cmd == "" {
		return nil
	}
	rep.Logf("Starte %s: %s", key, cmd)
	var c []string
	if runtime.GOOS == "windows" {
		c = []string{"cmd", "/C", cmd}
	} else {
		c = []string{"/bin/sh", "-c", cmd}
	}
	out, err := runCmd(ctx, nil, c[0], c[1:]...)
	if strings.TrimSpace(out) != "" {
		rep.Raw(out + "\n")
	}
	if err != nil {
		return fmt.Errorf("%s fehlgeschlagen: %w", key, err)
	}
	return nil
}

func (ag *Agent) poll(wait int) (*PollResp, error) {
	ag.mu.Lock()
	busy := []int{}
	for id := range ag.busy {
		busy = append(busy, id)
	}
	nLight := len(ag.light)
	nHeavy := len(ag.busy) - nLight
	ag.mu.Unlock()
	free, light := maxInt(0, 1-nHeavy), maxInt(0, 3-nLight)
	if wait == 0 { // nur Verbindungstest (Befehl „status“) – keine Aufträge annehmen
		free, light = 0, 0
	}
	host, _ := os.Hostname()
	body := map[string]any{
		"version":        Version,
		"os":             runtime.GOOS,
		"arch":           runtime.GOARCH,
		"hostname":       host,
		"restic_version": resticVersion(ag.cfg),
		"rsync":          rsyncPath(ag.cfg) != "",
		"docker":         dockerAvailableCached(),
		"busy":           busy,
		"free_slots":     free,
		"light_slots":    light,
		"wait":           wait,
	}
	out := &PollResp{}
	err := ag.api.post("/api/agent/poll", body, out)
	return out, err
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

func (ag *Agent) loop() {
	log.Printf("BACKUPbutSMART Agent %s gestartet, Server %s", Version, ag.cfg.ServerURL)
	interval := 20 * time.Second
	for {
		t0 := time.Now()
		// Long-Polling: der Server antwortet sofort, sobald ein Auftrag vorliegt
		resp, err := ag.poll(25)
		if err != nil {
			log.Printf("Server nicht erreichbar: %v", err)
			time.Sleep(interval)
			continue
		}
		if resp.PollInterval > 0 {
			interval = time.Duration(resp.PollInterval) * time.Second
		}
		for _, id := range resp.Cancel {
			ag.mu.Lock()
			if c, ok := ag.busy[id]; ok {
				log.Printf("Abbruch von Lauf %d angefordert", id)
				c()
			}
			ag.mu.Unlock()
		}
		for _, r := range resp.Runs {
			go ag.execute(r)
		}
		if len(resp.Runs) > 0 {
			time.Sleep(300 * time.Millisecond)
			continue
		}
		// Älterer Server ohne Long-Polling (antwortet sofort): normal warten
		if time.Since(t0) < 3*time.Second && len(resp.Cancel) == 0 {
			time.Sleep(interval)
		} else if len(resp.Cancel) > 0 {
			time.Sleep(time.Second)
		}
	}
}

// ---------------------------------------------------------------- CLI

func usage() {
	fmt.Printf(`BACKUPbutSMART Agent %s

Befehle:
  enroll -server URL -token TOKEN [-insecure]   Agent am Server registrieren
  run                                            Agent starten (Dienst)
  status                                         Konfiguration & Werkzeuge prüfen
  version                                        Version anzeigen

Option für alle Befehle: -config PFAD (Standard: %s)
`, Version, defaultConfigPath())
}

func main() {
	if askpassMain() {
		return
	}
	if len(os.Args) < 2 {
		usage()
		os.Exit(1)
	}
	cmd := os.Args[1]
	fs := flag.NewFlagSet(cmd, flag.ExitOnError)
	cfgPath := fs.String("config", defaultConfigPath(), "Pfad zur Konfiguration")
	server := fs.String("server", "", "Server-URL")
	token := fs.String("token", "", "Registrierungs-Token")
	insecure := fs.Bool("insecure", false, "TLS-Zertifikat nicht prüfen (Self-Signed)")
	_ = fs.Parse(os.Args[2:])

	switch cmd {
	case "version", "-v", "--version":
		fmt.Println(Version)
	case "enroll":
		if *server == "" || *token == "" {
			fmt.Println("Bitte -server und -token angeben.")
			os.Exit(1)
		}
		c := &Config{ServerURL: strings.TrimRight(*server, "/"), DataDir: defaultDataDir(), InsecureTLS: *insecure}
		if old, err := loadConfig(*cfgPath); err == nil {
			c.ResticPath, c.RsyncPath, c.SSHPath = old.ResticPath, old.RsyncPath, old.SSHPath
		}
		api := newAPI(c)
		host, _ := os.Hostname()
		var out struct {
			AgentID    int    `json:"agent_id"`
			AgentToken string `json:"agent_token"`
			Name       string `json:"name"`
		}
		err := api.post("/api/agent/enroll", map[string]any{
			"token": *token, "hostname": host, "os": runtime.GOOS, "arch": runtime.GOARCH, "version": Version,
		}, &out)
		if err != nil {
			fmt.Println("Registrierung fehlgeschlagen:", err)
			os.Exit(1)
		}
		c.AgentID, c.AgentToken = out.AgentID, out.AgentToken
		if err := saveConfig(*cfgPath, c); err != nil {
			fmt.Println("Konfiguration speichern fehlgeschlagen:", err)
			os.Exit(1)
		}
		fmt.Printf("Agent als %q registriert (ID %d). Konfiguration: %s\n", out.Name, out.AgentID, *cfgPath)
	case "run":
		c, err := loadConfig(*cfgPath)
		if err != nil {
			fmt.Println("Konfiguration fehlt – zuerst 'enroll' ausführen:", err)
			os.Exit(1)
		}
		_ = os.MkdirAll(c.DataDir, 0o700)
		setupLogging(c)
		ag := &Agent{cfg: c, api: newAPI(c), busy: map[int]context.CancelFunc{}, light: map[int]bool{}}
		go recoverStopped(c)
		ag.loop()
	case "status":
		c, err := loadConfig(*cfgPath)
		if err != nil {
			fmt.Println("Keine Konfiguration:", err)
			os.Exit(1)
		}
		fmt.Println("Server:   ", c.ServerURL)
		fmt.Println("Agent-ID: ", c.AgentID)
		fmt.Println("Daten:    ", c.DataDir)
		fmt.Println("restic:   ", nz(resticBin(c)), nz(resticVersion(c)))
		fmt.Println("rsync:    ", nz(rsyncPath(c)))
		fmt.Println("ssh:      ", nz(sshBin(c)))
		ag := &Agent{cfg: c, api: newAPI(c), busy: map[int]context.CancelFunc{}, light: map[int]bool{}}
		if _, err := ag.poll(0); err != nil {
			fmt.Println("Verbindung:", err)
		} else {
			fmt.Println("Verbindung: OK")
		}
	default:
		usage()
		os.Exit(1)
	}
}

func nz(s string) string {
	if s == "" {
		return "(nicht gefunden)"
	}
	return s
}

func setupLogging(c *Config) {
	p := filepath.Join(c.DataDir, "agent.log")
	if st, err := os.Stat(p); err == nil && st.Size() > 10<<20 {
		_ = os.Rename(p, p+".1")
	}
	f, err := os.OpenFile(p, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err == nil {
		log.SetOutput(io.MultiWriter(os.Stderr, f))
	}
}
