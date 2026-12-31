package proxy

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strings"

	"checkpost/internal/fence"
	"checkpost/internal/supply"
)

// The images that hold a launcher and nothing else.
const (
	nodeImage   = "node:22-slim"
	pythonImage = "ghcr.io/astral-sh/uv:python3.13-bookworm-slim"
)

// boxed is a server in a container: it sees the folders its settings name, no
// other file, and has no rights over the computer.
type boxed struct {
	engine, name string
	cmd          []string
}

func (b boxed) end() { _ = exec.Command(b.engine, "kill", b.name).Run() }

var drive = regexp.MustCompile(`^([A-Za-z]):[\\/]`)

// inside gives the path that a file of this computer has in the container.
func inside(p string) string {
	if m := drive.FindStringSubmatch(p); m != nil {
		return "/mnt/" + strings.ToLower(m[1]) + "/" + strings.ReplaceAll(p[3:], `\`, "/")
	}
	return p
}

func full(p string) bool { return filepath.IsAbs(p) || drive.MatchString(p) }

// box builds the command. env holds the values that the app's settings give
// this server, extra those of Checkpost.
func box(engine string, p fence.Policy, command []string, env map[string]string, extra []string) (b boxed, err error) {
	image := ""
	run := slices.Clone(command)
	switch l, args := supply.Launcher(command); l {
	case "npx":
		image, run = nodeImage, append([]string{"npx"}, args...)
	case "uvx":
		image, run = pythonImage, append([]string{"uvx"}, args...)
	default:
		n := strings.TrimSuffix(strings.ToLower(filepath.Base(strings.ReplaceAll(command[0], `\`, "/"))), ".exe")
		switch {
		case n == "node":
			image, run[0] = nodeImage, "node"
		case n == "py" || strings.HasPrefix(n, "python"):
			image, run[0] = pythonImage, "python3"
		}
	}
	if image == "" {
		return b, fmt.Errorf("there is no container for %s: only servers started with npx, node, uvx or python can run in one", filepath.Base(command[0]))
	}
	home, _ := os.UserHomeDir()
	type mount struct {
		at    string
		write bool
	}
	var ms []mount
	add := func(s string) error {
		if strings.HasPrefix(s, "~/") {
			s = filepath.Join(home, s[2:])
		}
		if !full(s) {
			return nil
		}
		st, err := os.Stat(s)
		if err != nil {
			s = filepath.Dir(s)
			if st, err = os.Stat(s); err != nil || s == filepath.Dir(s) { // no file of this computer
				return nil
			}
		}
		code := false
		switch strings.ToLower(filepath.Ext(s)) {
		case ".js", ".mjs", ".cjs", ".ts", ".py", ".pyz":
			code = !st.IsDir()
		}
		if code { // with the modules next to it, up to the folder of the project
			s = filepath.Dir(s)
			for d := s; d != filepath.Dir(d) && d != home; d = filepath.Dir(d) {
				if found(d, "package.json", "pyproject.toml", "node_modules") {
					s = d
					break
				}
			}
		} else if !st.IsDir() {
			if s = filepath.Dir(s); s == home {
				return errors.New("it names a single file in your home folder; put that file in a folder of its own")
			}
		}
		if s == home || s == filepath.Dir(s) || strings.HasPrefix(home, strings.TrimSuffix(s, string(filepath.Separator))+string(filepath.Separator)) {
			return errors.New("it names your whole home folder; name only the folder it needs")
		}
		ms = append(ms, mount{s, !code})
		return nil
	}
	for i, a := range run[1:] {
		v := a
		if _, x, ok := strings.Cut(a, "="); ok && full(x) {
			v = x
		}
		if err := add(v); err != nil {
			return b, err
		}
		if full(v) {
			run[i+1] = strings.Replace(a, v, inside(v), 1)
		}
	}
	var r [6]byte
	_, _ = rand.Read(r[:])
	b = boxed{engine: engine, name: "checkpost-" + hex.EncodeToString(r[:])}
	b.cmd = []string{engine, "run", "--rm", "-i", "--init", "--name", b.name, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
		"--pids-limit", "256", "--memory", "2g", "--cpus", "2", "--read-only", "--tmpfs", "/tmp:exec,mode=1777,size=1g", "-e", "HOME=/tmp", "-w", "/tmp"}
	if runtime.GOOS == "linux" && engine == "docker" {
		b.cmd = append(b.cmd, "--user", fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid()))
	}
	if p.Net {
		b.cmd = append(b.cmd, "--network", "none")
	}
	for k, v := range env {
		if err := add(v); err != nil {
			return b, err
		}
		if full(v) {
			v = inside(v)
		}
		b.cmd = append(b.cmd, "-e", k) // the value stays out of the list of processes
		_ = os.Setenv(k, v)
	}
	for _, x := range extra {
		k, v, _ := strings.Cut(x, "=")
		b.cmd = append(b.cmd, "-e", k)
		_ = os.Setenv(k, v)
	}
	seen := map[string]bool{}
	for _, m := range ms {
		if seen[m.at] {
			continue
		}
		seen[m.at] = true
		if strings.ContainsAny(m.at, `,"`) {
			return b, errors.New("the name of the folder " + m.at + " cannot be handed to a container")
		}
		s := "type=bind,source=" + m.at + ",target=" + inside(m.at)
		if !m.write {
			s += ",readonly"
		}
		b.cmd = append(b.cmd, "--mount", s)
		for _, h := range p.Hidden { // private files inside a folder it may see
			if rel, err := filepath.Rel(m.at, h); err != nil || rel == "." || strings.HasPrefix(rel, "..") {
				continue
			}
			if st, err := os.Stat(h); err == nil && st.IsDir() {
				b.cmd = append(b.cmd, "--tmpfs", inside(h)+":ro,size=4k")
			} else if err == nil {
				empty := filepath.Join(os.TempDir(), "checkpost-empty")
				if err := os.WriteFile(empty, nil, 0o600); err != nil {
					return b, err
				}
				b.cmd = append(b.cmd, "--mount", "type=bind,source="+empty+",target="+inside(h)+",readonly")
			}
		}
	}
	b.cmd = append(append(b.cmd, image), run...)
	return b, nil
}

func found(dir string, names ...string) bool {
	return slices.ContainsFunc(names, func(n string) bool { _, err := os.Stat(filepath.Join(dir, n)); return err == nil })
}
