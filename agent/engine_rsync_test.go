package main

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

// checkVersions sichert, durchsucht und stellt mit dem rsync und find des jeweiligen Systems wieder her.
func checkVersions(t *testing.T) {
	t.Helper()
	if _, err := exec.LookPath("rsync"); err != nil {
		t.Skip("rsync fehlt")
	}
	tmp, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	src := filepath.Join(tmp, "Quelle mit 'Zeichen'")
	must := func(err error) {
		t.Helper()
		if err != nil && !errors.Is(err, errWarning) {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(filepath.Join(src, "ordner", "tief"), 0o755))
	must(os.WriteFile(filepath.Join(src, "grüße [1].txt"), []byte("hallo"), 0o644))
	must(os.WriteFile(filepath.Join(src, "ordner", "leer"), nil, 0o644))
	must(os.WriteFile(filepath.Join(src, "ordner", "groß"), make([]byte, 1234567), 0o644))
	must(os.Symlink("ordner", filepath.Join(src, "link")))

	rep := &Reporter{}
	e := &RsyncEngine{ag: &Agent{cfg: &Config{DataDir: tmp}}, t: &Target{Path: filepath.Join(tmp, "ziel")}, rep: rep}
	r := Run{AgentName: "a", Job: &Job{ID: 1, Name: "j", Paths: []string{src}, Retention: map[string]int{"last": 3}}}
	ctx := context.Background()
	res, err := e.Backup(ctx, r)
	if err != nil {
		t.Fatalf("Backup: %v\n%s", err, rep.buf.String())
	}
	t.Logf("rsync-Ausgabe:\n%s", rep.buf.String())
	stats := res.(map[string]any)
	snap := stats["snapshot_id"].(string)
	// rsync zählt je nach Version auch die Länge symbolischer Links mit
	for _, k := range []string{"total_bytes_processed", "data_added"} {
		if n := toF(stats[k]); n < 1234572 || n > 1234600 {
			t.Errorf("%s = %v", k, stats[k])
		}
	}

	r.Params = map[string]any{"snapshot": snap, "path": src}
	res, err = e.Ls(ctx, r)
	must(err)
	m := res.(map[string]any)
	got := map[string]fsEntry{}
	for _, en := range m["entries"].([]fsEntry) {
		got[en.Name] = en
	}
	if len(got) != 3 || got["ordner"].Type != "dir" || got["link"].Type != "symlink" || got["grüße [1].txt"].Type != "file" {
		t.Fatalf("falsche Einträge: %+v", got)
	}
	f := got["grüße [1].txt"]
	if f.Size != 5 || f.Path != filepath.Join(src, f.Name) || f.MTime < "2020" {
		t.Errorf("Größe, Pfad oder Zeit falsch: %+v", f)
	}
	if kids := m["children"].(map[string][]fsEntry)[filepath.Join(src, "ordner")]; len(kids) != 3 {
		t.Errorf("Unterordner: %+v", kids)
	}
	r.Params["path"] = "/"
	res, err = e.Ls(ctx, r)
	must(err)
	if n := len(res.(map[string]any)["entries"].([]fsEntry)); n != 1 {
		t.Errorf("Wurzel: %d Einträge statt 1", n)
	}

	// zweite Version: Unverändertes verlinkt, Ausschlüsse beachtet, Gelöschtes nur in der alten Version
	time.Sleep(1100 * time.Millisecond)
	must(os.WriteFile(filepath.Join(src, "weg.tmp"), []byte("x"), 0o644))
	must(os.Remove(filepath.Join(src, "ordner", "leer")))
	r.Job.Excludes = []string{"*.tmp"}
	res, err = e.Backup(ctx, r)
	if err != nil {
		t.Fatalf("2. Backup: %v\n%s", err, rep.buf.String())
	}
	snap2 := res.(map[string]any)["snapshot_id"].(string)
	old, cur := filepath.Join(e.base(r), snap)+src, filepath.Join(e.base(r), snap2)+src
	i1, err := os.Stat(filepath.Join(old, "ordner", "groß"))
	must(err)
	i2, err := os.Stat(filepath.Join(cur, "ordner", "groß"))
	must(err)
	if !os.SameFile(i1, i2) {
		t.Error("unveränderte Datei nicht verlinkt")
	}
	exists := func(p string) bool { _, err := os.Lstat(p); return err == nil }
	if exists(filepath.Join(cur, "weg.tmp")) || exists(filepath.Join(cur, "ordner", "leer")) || !exists(filepath.Join(old, "ordner", "leer")) {
		t.Error("Ausschluss oder gelöschte Datei falsch behandelt")
	}

	// Wiederherstellen: einzelne Datei, dann alles
	restore := func(name string, paths ...any) string {
		out := filepath.Join(tmp, name)
		r.Params = map[string]any{"snapshot": snap, "paths": paths, "snap_paths": []any{src}, "target_dir": out}
		if _, err := e.Restore(ctx, r); err != nil {
			t.Fatalf("Restore: %v\n%s", err, rep.buf.String())
		}
		if b, _ := os.ReadFile(filepath.Join(out, f.Path)); string(b) != "hallo" {
			t.Errorf("%s: wiederhergestellt: %q", name, b)
		}
		return filepath.Join(out, src)
	}
	if exists(filepath.Join(restore("eine datei", f.Path), "ordner")) {
		t.Error("mehr als die gewählte Datei wiederhergestellt")
	}
	for name, p := range map[string]string{"alles": restore("alles"), "wurzel": restore("wurzel", "/")} {
		if l, _ := os.Readlink(filepath.Join(p, "link")); l != "ordner" || !exists(filepath.Join(p, "ordner", "leer")) {
			t.Errorf("%s: unvollständig wiederhergestellt", name)
		}
	}
}

func TestRsyncVersions(t *testing.T) { checkVersions(t) }

// BusyBox (viele NAS) kennt kein find -printf.
func TestRsyncVersionsBusybox(t *testing.T) {
	bb, err := exec.LookPath("busybox")
	if err != nil {
		t.Skip("busybox fehlt")
	}
	bin := t.TempDir()
	for _, n := range []string{"find", "stat"} {
		// Debians BusyBox kann -printf womöglich, das eines NAS nicht: hier immer ablehnen
		s := "#!/bin/sh\nfor a; do [ \"$a\" = -printf ] && exit 1; done\nexec " + bb + " " + n + " \"$@\"\n"
		if err := os.WriteFile(filepath.Join(bin, n), []byte(s), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	checkVersions(t)
}
