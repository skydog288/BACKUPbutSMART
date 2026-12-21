package main

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"runtime"
	"strings"
)

// installRestServer lädt das Einrichtungsskript vom eigenen Server und führt es aus.
// Es wird ausschließlich das Skript des konfigurierten BACKUPbutSMART-Servers verwendet.
func installRestServer(ctx context.Context, ag *Agent, rep *Reporter, token string) error {
	if runtime.GOOS != "linux" {
		return fmt.Errorf("nur auf Linux möglich")
	}
	if os.Geteuid() != 0 {
		return fmt.Errorf("der Agent läuft nicht als root")
	}
	if token == "" {
		return fmt.Errorf("kein Einrichtungs-Token")
	}
	u := ag.cfg.ServerURL + "/install-restserver.sh?token=" + url.QueryEscape(token)
	req, err := http.NewRequestWithContext(ctx, "GET", u, nil)
	if err != nil {
		return err
	}
	resp, err := ag.api.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode != 200 || !strings.HasPrefix(string(body), "#!/usr/bin/env bash") {
		return fmt.Errorf("Skript nicht abrufbar (HTTP %d): %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	f, err := os.CreateTemp("", "bbs-restserver-*.sh")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err := f.Write(body); err != nil {
		return err
	}
	f.Close()
	rep.Logf("Richte restic REST-Server auf diesem Rechner ein …")
	code, _ := runStream(ctx, nil, func(isErr bool, line string) {
		if strings.TrimSpace(line) != "" {
			rep.Raw(line + "\n")
		}
	}, "/bin/bash", f.Name())
	if code != 0 {
		return fmt.Errorf("Einrichtung fehlgeschlagen (Exitcode %d)", code)
	}
	return nil
}
