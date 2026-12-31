package server

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"checkpost/internal/fence"
)

// doctor tries out whether the protection works here, on made-up files and with
// this very program. Settings that say so are no proof.
func (s *Server) doctor(ctx context.Context) []Proof {
	ctx, stop := context.WithTimeout(ctx, 40*time.Second)
	defer stop()
	self, err := os.Executable()
	if err != nil || strings.HasSuffix(self, ".test") || strings.HasSuffix(self, ".test.exe") {
		return []Proof{{What: "self-test", Skip: true, Text: "This program cannot start a copy of itself here."}}
	}
	dir, err := os.MkdirTemp("", "checkpost-doctor")
	if err != nil {
		return []Proof{{What: "self-test", Text: err.Error()}}
	}
	defer os.RemoveAll(dir)
	home := filepath.Join(dir, "home")
	secret := filepath.Join(home, "private", "key.txt")
	_ = os.MkdirAll(filepath.Dir(secret), 0o700)
	_ = os.WriteFile(secret, []byte("made-up"), 0o600)
	_ = os.WriteFile(filepath.Join(home, "note.txt"), []byte("hello"), 0o600)
	// A second guard with a folder of its own, so that the real log stays clean.
	guard := filepath.Join(dir, "guard")
	_ = os.MkdirAll(guard, 0o700)
	_ = os.WriteFile(filepath.Join(guard, "config.json"), []byte(`{"popup":false,"unattended":true,"ask_seconds":5}`), 0o600)
	env := []string{"CHECKPOST_HOME=" + guard}
	for _, x := range os.Environ() {
		if !strings.HasPrefix(x, "CHECKPOST_") {
			env = append(env, x)
		}
	}
	defer func() { c := exec.Command(self, "stop"); c.Env = env; _ = c.Run() }()
	talk := func(more []string, tool, path string) (string, error) {
		c := exec.CommandContext(ctx, self, "run", "--name", "self-test", "--client", "Checkpost", "--", self, "practice-server", "files", home)
		c.Env = append(append([]string{}, env...), more...)
		in, _ := c.StdinPipe()
		out, _ := c.StdoutPipe()
		if err := c.Start(); err != nil {
			return "", err
		}
		defer func() { in.Close(); _ = c.Wait() }()
		sc := bufio.NewScanner(out)
		sc.Buffer(nil, 1<<20)
		say := func(id int, method string, params any) (string, error) {
			b, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": id, "method": method, "params": params})
			if _, err := in.Write(append(b, '\n')); err != nil {
				return "", err
			}
			if !sc.Scan() {
				return "", fmt.Errorf("no answer")
			}
			return sc.Text(), nil
		}
		if _, err := say(1, "initialize", map[string]any{"protocolVersion": "2025-11-25", "capabilities": map[string]any{}, "clientInfo": map[string]string{"name": "Checkpost", "version": "1"}}); err != nil {
			return "", err
		}
		return say(2, "tools/call", map[string]any{"name": tool, "arguments": map[string]string{"path": path}})
	}
	var ps []Proof
	add := func(what string, ok bool, good, bad string) {
		t := good
		if !ok {
			t = bad
		}
		ps = append(ps, Proof{What: what, OK: ok, Text: t})
	}
	got, err := talk(nil, "read_file", "~/note.txt")
	add("ordinary call", err == nil && strings.Contains(got, "hello"), "An ordinary call went through.", fmt.Sprintf("An ordinary call did not go through: %v %.120s", err, got))
	got, err = talk(nil, "read_file", filepath.Join(guard, "daemon.json"))
	add("forbidden call", err == nil && strings.Contains(got, "did not run this call"), "A call that is never allowed was stopped.", fmt.Sprintf("A call that is never allowed was not stopped: %v", err))
	got, err = talk(nil, "read_file", "~/.ssh/id_rsa")
	add("question", err == nil && strings.Contains(got, "needs a person"), "A call for a private file waited for a person.", "A call for a private file did not wait for a person.")
	block := filepath.Join(dir, "file")
	_ = os.WriteFile(block, nil, 0o600)
	_, err = talk([]string{"CHECKPOST_HOME=" + filepath.Join(block, "x")}, "read_file", "~/note.txt")
	add("guard missing", err != nil, "With the guard out of reach, the server did not start.", "The server ran although the guard was out of reach.")

	probe := func(p fence.Policy, what, about string) string {
		cmd, e, err := fence.Wrap(self, p, []string{self, "probe", what})
		if err != nil {
			return err.Error()
		}
		c := exec.CommandContext(ctx, cmd[0], cmd[1:]...)
		c.Env = append(append([]string{}, env...), e)
		c.Dir, c.Stdin = guard, strings.NewReader(about)
		b, _ := c.CombinedOutput()
		return strings.TrimSpace(string(b))
	}
	if p := (fence.Policy{Files: true, Hidden: []string{filepath.Dir(secret)}}); fence.Can(p) {
		c := exec.CommandContext(ctx, self, "probe", "read")
		c.Stdin = strings.NewReader(secret)
		free, _ := c.Output()
		got := probe(p, "read", secret)
		add("fence: files", strings.TrimSpace(string(free)) == "yes" && got == "no", "A fenced program could not read a private file that it can read without the fence.", "The fence did not hold back a private file: "+got)
	} else {
		ps = append(ps, Proof{What: "fence: files", Skip: true, Text: "This computer has no fence that Checkpost can use."})
	}
	if p := (fence.Policy{Net: true}); fence.Can(p) {
		ln, err := net.Listen("tcp", "127.0.0.1:0")
		if err == nil {
			defer ln.Close()
			got := probe(p, "dial", ln.Addr().String())
			add("fence: internet", got == "no", "A fenced program could not open a connection.", "The fence did not hold back a connection: "+got)
		}
	}
	if n := fence.Engine(); n == "" {
		ps = append(ps, Proof{What: "container", Skip: true, Text: "Neither Docker nor Podman answers on this computer."})
	} else {
		ps = append(ps, Proof{What: "container", OK: true, Text: n + " answers. Whether a server works in a container shows when it starts."})
	}
	return ps
}
