package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// Hetzner Storage Box: öffentlichen Schlüssel einmalig mit dem Box-Passwort hinterlegen
// (Befehl install-ssh-key auf Port 23) und danach das restic-Repository per Schlüssel anlegen.
//
// OpenSSH liest Passwörter nicht von stdin. Deshalb ruft ssh den Agent selbst als SSH_ASKPASS auf;
// das Passwort steht nur in der Umgebung des ssh-Prozesses, nicht in einer Datei.

const askpassEnv = "BBS_ASKPASS"

// askpassMain beantwortet die Passwortabfrage von ssh, wenn der Agent als SSH_ASKPASS gestartet wurde.
func askpassMain() bool {
	if os.Getenv(askpassEnv) != "1" {
		return false
	}
	fmt.Println(os.Getenv(askpassEnv + "_PW"))
	return true
}

func storageBoxInstallKey(ctx context.Context, ag *Agent, rep *Reporter, t *Target, pubkey, password string) error {
	if t == nil || t.Type != "sftp" {
		return fmt.Errorf("kein SFTP-Ziel übermittelt")
	}
	pubkey = strings.TrimSpace(pubkey)
	if !strings.HasPrefix(pubkey, "ssh-") || password == "" {
		return fmt.Errorf("öffentlicher Schlüssel oder Passwort fehlt")
	}
	ssh := sshBin(ag.cfg)
	if ssh == "" {
		return fmt.Errorf("ssh nicht gefunden (Windows: Optionales Feature 'OpenSSH-Client' installieren)")
	}
	self, err := os.Executable()
	if err != nil {
		return fmt.Errorf("Agent-Programm nicht gefunden: %v", err)
	}
	port := t.Port
	if port == "" {
		port = "23"
	}
	rep.Logf("Hinterlege SSH-Schlüssel auf %s (Port %s) …", t.Host, port)
	cctx, cancel := context.WithTimeout(ctx, 90*time.Second)
	defer cancel()
	cmd := exec.CommandContext(cctx, ssh, "-p", port,
		"-o", "StrictHostKeyChecking=accept-new",
		"-o", "UserKnownHostsFile="+filepath.Join(ag.cfg.DataDir, "known_hosts"),
		"-o", "PubkeyAuthentication=no",
		"-o", "PreferredAuthentications=password,keyboard-interactive",
		"-o", "NumberOfPasswordPrompts=1",
		"-o", "ConnectTimeout=20",
		t.User+"@"+t.Host, "install-ssh-key")
	cmd.Env = append(childEnv(), "SSH_ASKPASS="+self, "SSH_ASKPASS_REQUIRE=force", "DISPLAY=:0",
		askpassEnv+"=1", askpassEnv+"_PW="+password)
	cmd.Stdin = strings.NewReader(pubkey + "\n")
	hideWindow(cmd)
	b, err := cmd.CombinedOutput()
	out := strings.TrimSpace(string(b))
	if err != nil {
		low := strings.ToLower(out)
		switch {
		case strings.Contains(low, "permission denied"):
			return fmt.Errorf("Anmeldung abgelehnt – Passwort der Storage Box falsch, oder „SSH-Support“ ist in der Hetzner Console nicht aktiviert (%s)", lastLines(out, 2))
		case strings.Contains(low, "timed out") || strings.Contains(low, "refused") || strings.Contains(low, "no route"):
			return fmt.Errorf("Storage Box auf Port %s nicht erreichbar – in der Hetzner Console „SSH-Support“ und „Externe Erreichbarkeit“ aktivieren (%s)", port, lastLines(out, 2))
		case strings.Contains(low, "could not resolve"):
			return fmt.Errorf("Host %s unbekannt – Benutzername der Storage Box prüfen", t.Host)
		}
		return fmt.Errorf("Schlüssel hinterlegen fehlgeschlagen: %s", lastLines(out, 4))
	}
	if out != "" {
		rep.Logf("%s", lastLines(out, 3))
	}
	rep.Logf("SSH-Schlüssel hinterlegt. Lege das Repository an …")
	e := &ResticEngine{ag: ag, t: t, rep: rep}
	if err := e.prepare(ctx); err != nil {
		return err
	}
	return e.ensureRepo(ctx)
}
