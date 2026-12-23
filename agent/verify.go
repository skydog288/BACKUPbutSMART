package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// get lädt eine Datei vom Server (mit Agent-Token).
func (a *API) get(path string) ([]byte, error) {
	req, err := http.NewRequest("GET", a.cfg.ServerURL+path, nil)
	if err != nil {
		return nil, err
	}
	if a.cfg.AgentToken != "" {
		req.Header.Set("Authorization", "Bearer "+a.cfg.AgentToken)
	}
	resp, err := a.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode >= 300 {
		return nil, fmt.Errorf("server antwortet %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return body, nil
}

type sampleFile struct {
	Path string
	Size int64
}

// Verify prüft, ob sich ein Backup wirklich wiederherstellen lässt:
//  1. restic check mit Lesen eines Teils der Daten (--read-data-subset)
//  2. zufällig ausgewählte Dateien der neuesten Version in einen Testordner
//     wiederherstellen (mit --verify), Größe vergleichen und den Ordner wieder löschen.
func (e *ResticEngine) Verify(ctx context.Context, r Run) (any, error) {
	if r.Job == nil {
		return nil, fmt.Errorf("kein Job übermittelt")
	}
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	pct := intParam(r.Params, "read_data_percent")
	if pct <= 0 {
		pct = 2
	}
	want := intParam(r.Params, "files")
	if want <= 0 {
		want = 10
	}
	maxMB := intParam(r.Params, "max_mb")
	if maxMB <= 0 {
		maxMB = 1024
	}
	stats := map[string]any{"read_data_percent": pct}

	e.clearStaleLocks(ctx)
	// --- Schritt 1: Integrität + Teil der Daten lesen
	e.rep.Logf("Schritt 1/2: Repository prüfen und %d %% der gespeicherten Daten lesen …", pct)
	code, _ := runStream(ctx, e.env, func(isErr bool, line string) {
		if strings.TrimSpace(line) != "" {
			e.rep.Raw(line + "\n")
		}
	}, resticBin(e.ag.cfg), e.args("check", "--retry-lock", "10m", fmt.Sprintf("--read-data-subset=%d%%", pct))...)
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	if code != 0 {
		return stats, fmt.Errorf("Repository-Prüfung meldet Fehler (Exitcode %d) – die Daten auf dem Ziel sind möglicherweise beschädigt", code)
	}
	stats["check_ok"] = true

	// --- Schritt 2: neueste Version des Jobs suchen
	host := e.hostName(r)
	tag := fmt.Sprintf("job-%d", r.Job.ID)
	out, err := e.run(ctx, "snapshots", "--json", "--no-lock", "--latest", "1", "--host", host, "--tag", tag)
	if err != nil {
		return stats, fmt.Errorf("Versionen nicht lesbar: %s", lastLines(out, 4))
	}
	var snaps []map[string]any
	_ = json.Unmarshal([]byte(jsonPart(out)), &snaps)
	if len(snaps) == 0 {
		return stats, fmt.Errorf("keine Version dieses Jobs im Repository gefunden – erst ein Backup ausführen")
	}
	snap := snaps[len(snaps)-1]
	sid := strParam(snap, "id")
	stats["snapshot"] = short(sid)
	e.rep.Logf("Schritt 2/2: %d zufällige Dateien aus Version %s (%s) testweise wiederherstellen …",
		want, short(sid), strParam(snap, "time"))

	// Dateien per Reservoir-Stichprobe auswählen (funktioniert auch bei Millionen Dateien)
	rnd := rand.New(rand.NewSource(time.Now().UnixNano()))
	pool := []sampleFile{}
	k := want * 5
	seen := 0
	code, _ = runStream(ctx, e.env, func(isErr bool, line string) {
		if isErr || !strings.HasPrefix(line, "{") {
			return
		}
		var m map[string]any
		if json.Unmarshal([]byte(line), &m) != nil || m["type"] != "file" {
			return
		}
		sz := int64(toF(m["size"]))
		if sz <= 0 {
			return
		}
		seen++
		f := sampleFile{Path: strParam(m, "path"), Size: sz}
		if len(pool) < k {
			pool = append(pool, f)
		} else if j := rnd.Intn(seen); j < k {
			pool[j] = f
		}
	}, resticBin(e.ag.cfg), e.args("ls", "--json", "--no-lock", sid)...)
	if code != 0 {
		return stats, fmt.Errorf("Inhalt der Version nicht lesbar (Exitcode %d)", code)
	}
	if len(pool) == 0 {
		e.rep.Logf("Die Version enthält keine Dateien mit Inhalt – nur die Repository-Prüfung wurde durchgeführt.")
		stats["files_tested"] = 0
		return stats, nil
	}
	rnd.Shuffle(len(pool), func(i, j int) { pool[i], pool[j] = pool[j], pool[i] })
	limit := int64(maxMB) * 1024 * 1024
	var chosen []sampleFile
	var total int64
	for _, f := range pool {
		if len(chosen) >= want {
			break
		}
		if total+f.Size > limit && len(chosen) > 0 {
			continue
		}
		chosen = append(chosen, f)
		total += f.Size
	}

	tmp := filepath.Join(e.ag.cfg.DataDir, fmt.Sprintf("verify-%d", r.ID))
	_ = os.RemoveAll(tmp)
	defer os.RemoveAll(tmp)
	a := []string{"restore", sid, "--target", tmp, "--verify", "--no-lock"}
	for _, f := range chosen {
		a = append(a, "--include", globEscape(f.Path))
	}
	rout, err := e.run(ctx, a...)
	if err != nil {
		return stats, fmt.Errorf("Testwiederherstellung fehlgeschlagen: %s", lastLines(rout, 6))
	}
	ok := 0
	for _, f := range chosen {
		local := filepath.Join(tmp, filepath.FromSlash(strings.TrimPrefix(f.Path, "/")))
		fi, err := os.Stat(local)
		switch {
		case err != nil:
			e.rep.Logf("  ✕ %s fehlt nach der Wiederherstellung", f.Path)
		case fi.Size() != f.Size:
			e.rep.Logf("  ✕ %s hat %d statt %d Bytes", f.Path, fi.Size(), f.Size)
		default:
			ok++
			e.rep.Logf("  ✓ %s (%s)", f.Path, humanBytes(float64(f.Size)))
		}
	}
	stats["files_tested"] = ok
	stats["bytes_tested"] = total
	e.rep.Stats(stats)
	if ok != len(chosen) {
		return stats, fmt.Errorf("%d von %d Testdateien ließen sich nicht korrekt wiederherstellen", len(chosen)-ok, len(chosen))
	}
	e.rep.Logf("Wiederherstellungstest bestanden: %d Dateien (%s) korrekt wiederhergestellt und geprüft. Testordner gelöscht.",
		ok, humanBytes(float64(total)))
	return stats, nil
}

// selfBackup sichert die Konfiguration des BACKUPbutSMART-Servers (Datenbank + Schlüssel) in ein restic-Ziel.
func selfBackup(ctx context.Context, ag *Agent, e *ResticEngine, r Run) (any, error) {
	if err := e.prepare(ctx); err != nil {
		return nil, err
	}
	if err := e.ensureRepo(ctx); err != nil {
		return nil, err
	}
	dir := filepath.Join(ag.cfg.DataDir, "server-backup")
	_ = os.RemoveAll(dir)
	defer os.RemoveAll(dir)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	data, err := ag.api.get(fmt.Sprintf("/api/agent/selfbackup/%d", r.ID))
	if err != nil {
		return nil, fmt.Errorf("Server-Konfiguration konnte nicht geladen werden: %w", err)
	}
	file := filepath.Join(dir, "backupbutsmart-server.tar.gz")
	if err := os.WriteFile(file, data, 0o600); err != nil {
		return nil, err
	}
	e.rep.Logf("Server-Konfiguration geladen (%s) – sichere nach %s …", humanBytes(float64(len(data))), e.t.Name)
	out, err := e.run(ctx, "backup", "--json", "--host", "backupbutsmart-server", "--tag", "bbs-server", "--retry-lock", "10m", dir)
	if err != nil {
		return nil, fmt.Errorf("%s", lastLines(out, 5))
	}
	stats := map[string]any{"bytes": len(data)}
	for _, l := range strings.Split(out, "\n") {
		var m map[string]any
		if json.Unmarshal([]byte(l), &m) == nil && m["message_type"] == "summary" {
			stats["snapshot"] = short(m["snapshot_id"])
		}
	}
	keep := intParam(r.Params, "keep")
	if keep <= 0 {
		keep = 30
	}
	if fo, err := e.run(ctx, "forget", "--host", "backupbutsmart-server", "--tag", "bbs-server", "--keep-last", fmt.Sprint(keep), "--retry-lock", "10m"); err != nil {
		e.rep.Logf("Hinweis: alte Server-Sicherungen nicht aufgeräumt: %s", lastLines(fo, 3))
	}
	e.rep.Stats(stats)
	e.rep.Logf("Server-Sicherung %v gespeichert (die letzten %d bleiben erhalten).", stats["snapshot"], keep)
	return stats, nil
}

// clearStaleLocks entfernt Sperren abgestürzter oder abgebrochener restic-Prozesse.
// `restic unlock` ohne --remove-all lässt Sperren laufender Prozesse unangetastet.
func (e *ResticEngine) clearStaleLocks(ctx context.Context) {
	if out, err := e.run(ctx, "unlock"); err == nil && strings.Contains(out, "removed") && !strings.Contains(out, "removed 0") {
		e.rep.Logf("Verwaiste Sperre im Repository entfernt.")
	}
}
