package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// ---------------------------------------------------------------- Lokale Verzeichnisse (Pfadauswahl)

type fsEntry struct {
	Name  string  `json:"name"`
	Path  string  `json:"path"`
	Type  string  `json:"type"`
	Size  float64 `json:"size,omitempty"`
	MTime string  `json:"mtime,omitempty"`
}

func listLocal(dir string, withInfo bool, limit int) []fsEntry {
	out := []fsEntry{}
	ents, err := os.ReadDir(dir)
	if err != nil {
		return out
	}
	for _, e := range ents {
		if len(out) >= limit {
			break
		}
		typ := "file"
		if e.IsDir() {
			typ = "dir"
		} else if e.Type()&os.ModeSymlink != 0 {
			typ = "symlink"
		}
		fe := fsEntry{Name: e.Name(), Path: filepath.Join(dir, e.Name()), Type: typ}
		if withInfo {
			if info, err := e.Info(); err == nil {
				if typ == "file" {
					fe.Size = float64(info.Size())
				}
				fe.MTime = info.ModTime().Format(time.RFC3339)
			}
		}
		out = append(out, fe)
	}
	sortEntries(out)
	return out
}

func sortEntries(e []fsEntry) {
	sort.Slice(e, func(a, b int) bool {
		if (e[a].Type == "dir") != (e[b].Type == "dir") {
			return e[a].Type == "dir"
		}
		return strings.ToLower(e[a].Name) < strings.ToLower(e[b].Name)
	})
}

// browseLocal liefert den Inhalt eines Ordners plus die Unterordner eine Ebene tiefer,
// damit die WebUI beim Aufklappen sofort etwas anzeigen kann.
func browseLocal(p string) (any, error) {
	p = strings.TrimSpace(p)
	if p == "" {
		if runtime.GOOS == "windows" {
			drives := []fsEntry{}
			for c := 'A'; c <= 'Z'; c++ {
				d := string(c) + `:\`
				if _, err := os.Stat(d); err == nil {
					drives = append(drives, fsEntry{Name: string(c) + ":", Path: d, Type: "dir"})
				}
			}
			children := map[string][]fsEntry{}
			for _, d := range drives {
				children[d.Path] = listLocal(d.Path, false, 300)
			}
			return map[string]any{"path": "", "sep": `\`, "entries": drives, "children": children}, nil
		}
		p = "/"
	}
	st, err := os.Stat(p)
	if err != nil {
		return nil, fmt.Errorf("Pfad nicht lesbar: %v", err)
	}
	if !st.IsDir() {
		return nil, fmt.Errorf("%s ist kein Ordner", p)
	}
	entries := listLocal(p, true, 3000)
	children := map[string][]fsEntry{}
	budget := 4000
	for _, e := range entries {
		if e.Type != "dir" || budget <= 0 {
			continue
		}
		c := listLocal(e.Path, false, 300)
		if len(c) >= 300 {
			continue
		}
		children[e.Path] = c
		budget -= len(c) + 1
	}
	sep := "/"
	if runtime.GOOS == "windows" {
		sep = `\`
	}
	parent := filepath.Dir(p)
	if parent == p {
		parent = ""
	}
	return map[string]any{"path": p, "parent": parent, "sep": sep, "entries": entries, "children": children}, nil
}

// ---------------------------------------------------------------- Snapshot-Index (schnelles Durchsuchen)

type snapIndex struct {
	dirs    map[string][]fsEntry
	created time.Time
}

var (
	snapMu    sync.Mutex
	snapCache = map[string]*snapIndex{}
	snapBuild = map[string]*sync.Mutex{}
)

const maxIndexNodes = 1_500_000

// snapshotIndex liest einen Snapshot einmal komplett ein (restic ls) und hält ihn
// 30 Minuten im Speicher. Jeder weitere Klick wird ohne restic beantwortet.
func (e *ResticEngine) snapshotIndex(ctx context.Context, snap string) (*snapIndex, error) {
	key := fmt.Sprintf("%d/%s", e.t.ID, snap)
	snapMu.Lock()
	for k, v := range snapCache {
		if time.Since(v.created) > 30*time.Minute {
			delete(snapCache, k)
		}
	}
	if idx, ok := snapCache[key]; ok {
		snapMu.Unlock()
		return idx, nil
	}
	bm, ok := snapBuild[key]
	if !ok {
		bm = &sync.Mutex{}
		snapBuild[key] = bm
	}
	snapMu.Unlock()

	bm.Lock() // nur ein Aufbau pro Snapshot gleichzeitig
	defer bm.Unlock()
	snapMu.Lock()
	if idx, ok := snapCache[key]; ok {
		snapMu.Unlock()
		return idx, nil
	}
	snapMu.Unlock()

	idx := &snapIndex{dirs: map[string][]fsEntry{}, created: time.Now()}
	n := 0
	tooBig := false
	cctx, cancel := context.WithCancel(ctx)
	defer cancel()
	start := time.Now()
	code, _ := runStream(cctx, e.env, func(isErr bool, line string) {
		if isErr || tooBig || !strings.HasPrefix(line, "{") {
			return
		}
		var m map[string]any
		if json.Unmarshal([]byte(line), &m) != nil || m["struct_type"] != "node" {
			return
		}
		p := strParam(m, "path")
		fe := fsEntry{Name: strParam(m, "name"), Path: p, Type: strParam(m, "type"), MTime: strParam(m, "mtime")}
		if s, ok := m["size"].(float64); ok {
			fe.Size = s
		}
		parent := path.Dir(p)
		idx.dirs[parent] = append(idx.dirs[parent], fe)
		n++
		if n > maxIndexNodes {
			tooBig = true
			cancel()
		}
	}, resticBin(e.ag.cfg), e.args("ls", "--json", "--no-lock", snap)...)
	if tooBig {
		return nil, nil // zu groß – Aufrufer liest dann direkt
	}
	if n == 0 || code != 0 { // unvollständige Liste nicht zwischenspeichern
		return nil, fmt.Errorf("Snapshot konnte nicht gelesen werden")
	}
	for k := range idx.dirs {
		sortEntries(idx.dirs[k])
	}
	e.rep.Logf("Snapshot-Index aufgebaut: %d Einträge in %s", n, time.Since(start).Round(time.Millisecond))
	snapMu.Lock()
	if len(snapCache) >= 4 { // ältesten Eintrag verwerfen
		var oldK string
		var oldT time.Time
		for k, v := range snapCache {
			if oldK == "" || v.created.Before(oldT) {
				oldK, oldT = k, v.created
			}
		}
		delete(snapCache, oldK)
	}
	snapCache[key] = idx
	snapMu.Unlock()
	return idx, nil
}

func (idx *snapIndex) listing(dir string) map[string]any {
	entries := idx.dirs[dir]
	if entries == nil {
		entries = []fsEntry{}
	}
	children := map[string][]fsEntry{}
	budget := 6000
	for _, e := range entries {
		if e.Type != "dir" || budget <= 0 {
			continue
		}
		c := idx.dirs[e.Path]
		if c == nil {
			c = []fsEntry{}
		}
		if len(c) > 1000 {
			continue // zu groß zum Vorabladen – wird beim Öffnen geholt
		}
		children[e.Path] = c
		budget -= len(c) + 1
	}
	return map[string]any{"path": dir, "entries": entries, "children": children}
}

// entryType deutet den Typ aus listScript: Buchstabe (find -printf) oder Dateimodus in Hex (stat).
func entryType(s string) string {
	if m, err := strconv.ParseUint(s, 16, 32); err == nil && len(s) > 1 {
		switch m & 0o170000 {
		case 0o040000:
			return "dir"
		case 0o120000:
			return "symlink"
		}
		return "file"
	}
	switch s {
	case "d":
		return "dir"
	case "l":
		return "symlink"
	}
	return "file"
}

// readFindListing parst die Ausgabe von listScript(root) und liefert die Pfade relativ zu base.
func readFindListing(out, root, base string) map[string][]fsEntry {
	res := map[string][]fsEntry{}
	sc := bufio.NewScanner(strings.NewReader(out))
	sc.Buffer(make([]byte, 1024*1024), 16*1024*1024)
	for sc.Scan() {
		f := strings.SplitN(sc.Text(), "\t", 4)
		if len(f) < 4 {
			continue
		}
		rel, ok := strings.CutPrefix(f[3], root+"/")
		if !ok || rel == "" {
			continue
		}
		var size, mt float64
		fmt.Sscan(f[1], &size)
		fmt.Sscan(f[2], &mt)
		full := path.Join(base, rel)
		fe := fsEntry{Name: path.Base(full), Path: full, Type: entryType(f[0]), Size: size, MTime: time.Unix(int64(mt), 0).Format(time.RFC3339)}
		parent := path.Dir(full)
		res[parent] = append(res[parent], fe)
	}
	for k := range res {
		sortEntries(res[k])
	}
	return res
}
