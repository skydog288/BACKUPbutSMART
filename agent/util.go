package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

// runCmd führt ein Programm aus und liefert stdout+stderr zusammen.
// removedGodebug sind GODEBUG-Einstellungen, die neuere Go-Versionen entfernt haben.
// Ist eine davon gesetzt, bricht z. B. restic 0.20 (Go 1.27) sofort mit
// "fatal error: removed GODEBUG ..." ab. UGOS (Ugreen-NAS) setzt systemweit GODEBUG=tlskyber=0.
var removedGodebug = map[string]bool{"tlskyber": true, "x509sha1": true, "tls10server": true, "tlsrsakex": true, "tls3des": true, "x509keypairleaf": true, "tlsunsafeekm": true, "x509usefallbackroots": false}

// childEnv liefert die Umgebung für Unterprozesse ohne veraltete GODEBUG-Werte.
func childEnv() []string {
	src := os.Environ()
	out := make([]string, 0, len(src))
	for _, kv := range src {
		if !strings.HasPrefix(kv, "GODEBUG=") {
			out = append(out, kv)
			continue
		}
		var keep []string
		for _, it := range strings.Split(strings.TrimPrefix(kv, "GODEBUG="), ",") {
			k := strings.TrimSpace(strings.SplitN(it, "=", 2)[0])
			if k != "" && !removedGodebug[k] {
				keep = append(keep, strings.TrimSpace(it))
			}
		}
		if len(keep) > 0 {
			out = append(out, "GODEBUG="+strings.Join(keep, ","))
		}
	}
	return out
}

func runCmd(ctx context.Context, env []string, name string, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Env = append(childEnv(), env...)
	hideWindow(cmd)
	gentleCancel(cmd)
	out, err := cmd.CombinedOutput()
	return strings.TrimRight(string(out), "\r\n"), err
}

// runStream führt ein Programm aus und ruft für jede Zeile onLine auf.
func runStream(ctx context.Context, env []string, onLine func(stderr bool, line string), name string, args ...string) (int, error) {
	return runStreamIn(ctx, "", env, onLine, name, args...)
}

// runStreamIn wie runStream, aber mit dir als Arbeitsordner.
func runStreamIn(ctx context.Context, dir string, env []string, onLine func(stderr bool, line string), name string, args ...string) (int, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.Env = append(childEnv(), env...)
	hideWindow(cmd)
	gentleCancel(cmd)
	so, _ := cmd.StdoutPipe()
	se, _ := cmd.StderrPipe()
	if err := cmd.Start(); err != nil {
		return -1, err
	}
	var wg sync.WaitGroup
	var mu sync.Mutex
	read := func(r io.Reader, isErr bool) {
		defer wg.Done()
		sc := bufio.NewScanner(r)
		sc.Buffer(make([]byte, 1024*1024), 16*1024*1024)
		for sc.Scan() {
			mu.Lock()
			onLine(isErr, strings.TrimRight(sc.Text(), "\r"))
			mu.Unlock()
		}
	}
	wg.Add(2)
	go read(so, false)
	go read(se, true)
	wg.Wait()
	err := cmd.Wait()
	code := 0
	if err != nil {
		var ee *exec.ExitError
		if errors.As(err, &ee) {
			code = ee.ExitCode()
		} else {
			code = -1
		}
	}
	return code, err
}

func exeDir() string {
	p, err := os.Executable()
	if err != nil {
		return "."
	}
	return filepath.Dir(p)
}

func findBin(configured string, names ...string) string {
	if configured != "" {
		if _, err := os.Stat(configured); err == nil {
			return configured
		}
	}
	for _, n := range names {
		if runtime.GOOS == "windows" && !strings.HasSuffix(n, ".exe") {
			n += ".exe"
		}
		cand := filepath.Join(exeDir(), n)
		if _, err := os.Stat(cand); err == nil {
			return cand
		}
		if p, err := exec.LookPath(n); err == nil {
			return p
		}
	}
	return ""
}

func resticBin(c *Config) string { return findBin(c.ResticPath, "restic") }
func rsyncPath(c *Config) string { return findBin(c.RsyncPath, "rsync") }
func sshBin(c *Config) string {
	if p := findBin(c.SSHPath, "ssh"); p != "" {
		return p
	}
	if runtime.GOOS == "windows" {
		p := filepath.Join(os.Getenv("WINDIR"), "System32", "OpenSSH", "ssh.exe")
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return ""
}

var (
	rvMu    sync.Mutex
	rvCache string
	rvTime  time.Time
)

func resticVersion(c *Config) string {
	rvMu.Lock()
	defer rvMu.Unlock()
	if time.Since(rvTime) < 10*time.Minute && rvCache != "" {
		return rvCache
	}
	bin := resticBin(c)
	if bin == "" {
		return ""
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	out, err := runCmd(ctx, nil, bin, "version")
	if err != nil {
		return ""
	}
	f := strings.Fields(out)
	if len(f) >= 2 {
		rvCache = f[1]
	}
	rvTime = time.Now()
	return rvCache
}

// restrictFile setzt die Rechte so, dass nur root/SYSTEM die Datei lesen kann.
func restrictFile(p string) {
	if runtime.GOOS == "windows" {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		_, _ = runCmd(ctx, nil, "icacls", p, "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F")
		return
	}
	_ = os.Chmod(p, 0o600)
}

// writeSecretFile schreibt z. B. einen SSH-Schlüssel ins Datenverzeichnis.
func writeSecretFile(dir, name, content string) (string, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	p := filepath.Join(dir, name)
	content = strings.ReplaceAll(content, "\r\n", "\n")
	if !strings.HasSuffix(content, "\n") {
		content += "\n"
	}
	_ = os.Remove(p)
	if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
		return "", err
	}
	restrictFile(p)
	return p, nil
}

// shq quotet für die entfernte POSIX-Shell.
func shq(s string) string {
	return "'" + strings.ReplaceAll(s, "'", `'"'"'`) + "'"
}

// globEscape maskiert Sonderzeichen, damit restic einen Dateinamen wie "Foto [2024].jpg" bei
// --include nicht als Muster liest. Unter Windows kennt restic kein Maskieren, dort passt "?" auf jedes Zeichen.
func globEscape(p string) string {
	if runtime.GOOS == "windows" {
		return strings.NewReplacer("[", "?", "*", "?").Replace(p)
	}
	return strings.NewReplacer(`\`, `\\`, "[", `\[`, "*", `\*`, "?", `\?`).Replace(p)
}

var slugRe = regexp.MustCompile(`[^A-Za-z0-9._-]+`)

func slug(s string) string {
	s = slugRe.ReplaceAllString(s, "_")
	s = strings.Trim(s, "_")
	if s == "" {
		s = "job"
	}
	return s
}

// toLocalPath wandelt einen restic-Pfad (/C/Users/x) unter Windows in C:\Users\x um.
func toLocalPath(p string) string {
	if runtime.GOOS != "windows" {
		return p
	}
	p = strings.TrimPrefix(p, "/")
	parts := strings.SplitN(p, "/", 2)
	if len(parts[0]) == 1 {
		rest := ""
		if len(parts) > 1 {
			rest = parts[1]
		}
		return parts[0] + `:\` + strings.ReplaceAll(rest, "/", `\`)
	}
	return `\\` + strings.ReplaceAll(p, "/", `\`)
}

func strParam(m map[string]any, k string) string {
	if m == nil {
		return ""
	}
	if v, ok := m[k]; ok && v != nil {
		return fmt.Sprint(v)
	}
	return ""
}

func boolParam(m map[string]any, k string, def bool) bool {
	if m == nil {
		return def
	}
	v, ok := m[k]
	if !ok || v == nil {
		return def
	}
	switch t := v.(type) {
	case bool:
		return t
	case float64:
		return t != 0
	case string:
		return t == "1" || strings.EqualFold(t, "true") || strings.EqualFold(t, "yes")
	}
	return def
}

func intParam(m map[string]any, k string) int {
	if m == nil {
		return 0
	}
	switch t := m[k].(type) {
	case float64:
		return int(t)
	case int:
		return t
	case string:
		var n int
		fmt.Sscan(t, &n)
		return n
	}
	return 0
}

func listParam(m map[string]any, k string) []string {
	out := []string{}
	if m == nil {
		return out
	}
	if arr, ok := m[k].([]any); ok {
		for _, v := range arr {
			if s := strings.TrimSpace(fmt.Sprint(v)); s != "" {
				out = append(out, s)
			}
		}
	}
	return out
}

// keepSet berechnet die zu behaltenden Versionen (wie restic forget).
func keepSet(times []time.Time, ret map[string]int) map[int]bool {
	keep := map[int]bool{}
	idx := make([]int, len(times))
	for i := range idx {
		idx[i] = i
	}
	sort.Slice(idx, func(a, b int) bool { return times[idx[a]].After(times[idx[b]]) })
	total := 0
	for _, v := range ret {
		total += v
	}
	if total == 0 {
		for i := range times {
			keep[i] = true
		}
		return keep
	}
	for n, i := range idx {
		if n < ret["last"] {
			keep[i] = true
		}
	}
	buckets := []struct {
		key string
		fn  func(t time.Time) string
	}{
		{"hourly", func(t time.Time) string { return t.Format("2006-01-02 15") }},
		{"daily", func(t time.Time) string { return t.Format("2006-01-02") }},
		{"weekly", func(t time.Time) string { y, w := t.ISOWeek(); return fmt.Sprintf("%d-%02d", y, w) }},
		{"monthly", func(t time.Time) string { return t.Format("2006-01") }},
		{"yearly", func(t time.Time) string { return t.Format("2006") }},
	}
	for _, b := range buckets {
		limit := ret[b.key]
		if limit <= 0 {
			continue
		}
		seen := map[string]bool{}
		for _, i := range idx {
			k := b.fn(times[i])
			if seen[k] {
				continue
			}
			seen[k] = true
			keep[i] = true
			if len(seen) >= limit {
				break
			}
		}
	}
	return keep
}

func humanBytes(n float64) string {
	units := []string{"B", "KB", "MB", "GB", "TB"}
	i := 0
	for n >= 1024 && i < len(units)-1 {
		n /= 1024
		i++
	}
	return fmt.Sprintf("%.1f %s", n, units[i])
}

// gentleCancel: bei Abbruch erst Strg+C senden, damit restic seine Sperre im Repository
// selbst entfernt; nach 20 Sekunden wird hart beendet.
func gentleCancel(cmd *exec.Cmd) {
	if runtime.GOOS == "windows" {
		return
	}
	cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) }
	cmd.WaitDelay = 20 * time.Second
}
