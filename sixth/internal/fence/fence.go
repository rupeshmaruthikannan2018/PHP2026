// Package fence starts a server program so that the operating system itself
// keeps it away from private files or from the internet. The guard only sees
// messages. A server could read a key and send it off without sending a single
// message, and that is what a fence is for.
package fence

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

// Policy is what one server may not do.
type Policy struct {
	Files  bool     `json:"files,omitempty"`  // private files, and writing outside its own places
	Box    bool     `json:"box,omitempty"`    // run in a container that sees only the folders named in its command
	Net    bool     `json:"net,omitempty"`    // the internet and other programs on this computer
	Hidden []string `json:"hidden,omitempty"` // the private places that exist here
	Named  []string `json:"named,omitempty"`  // values that the app's settings give this server
}

// On is true if anything is fenced off.
func (p Policy) On() bool { return p.Files || p.Net || p.Box }

// Env carries the policy to the process that puts up the fence.
const Env = "CHECKPOST_FENCE"

// ErrUnavailable means this system cannot do it.
var ErrUnavailable = errors.New("this system cannot fence a program in")

// Hidden walks the home folder, five levels deep, and returns what private
// calls private. Folders near the top come first, and it stops after many
// files, as the walk happens at each start.
func Hidden(home string, private func(string) bool) (out []string) {
	type place struct {
		dir  string
		deep int
	}
	left := 60000
	for todo := []place{{home, 1}}; len(todo) > 0 && left > 0; todo = todo[1:] {
		l, _ := os.ReadDir(todo[0].dir)
		left -= len(l)
		for _, x := range l {
			p := filepath.Join(todo[0].dir, x.Name())
			switch {
			case private(p) || x.IsDir() && private(p+string(filepath.Separator)+"x"):
				out = append(out, p)
			case x.IsDir() && todo[0].deep < 5 && x.Name() != "node_modules" && x.Name() != "site-packages" && x.Name() != ".cache": // code and its public certificates
				todo = append(todo, place{p, todo[0].deep + 1})
			}
		}
	}
	return
}

// Wrap returns the command that puts up the fence and then becomes command.
func Wrap(self string, p Policy, command []string) (cmd []string, env string, err error) {
	if !Can(p) {
		return nil, "", ErrUnavailable
	}
	p.Named = given()
	b, err := json.Marshal(p)
	return append([]string{self, "fenced", "--"}, command...), Env + "=" + string(b), err
}

// Enter reads the policy, puts up the fence and starts the command in place of
// this process. It returns only if that failed.
func Enter(command []string) error {
	var p Policy
	if err := json.Unmarshal([]byte(os.Getenv(Env)), &p); err != nil || len(command) == 0 {
		return errors.New("the fence has no rules")
	}
	os.Unsetenv(Env)
	if p.Files {
		os.Unsetenv("SSH_AUTH_SOCK") // whoever can talk to it can sign in with the keys it holds
	}
	return enter(p, command)
}

// places sorts out where a program may write, and which private places it was
// given on purpose: those named in its own command or settings.
func places(p Policy, command []string) (write, hidden []string) {
	home, _ := os.UserHomeDir()
	home = real(home)
	var named []string
	add := func(s string) {
		if strings.HasPrefix(s, "~/") {
			s = filepath.Join(home, s[2:])
		}
		if !filepath.IsAbs(s) || s == "/" {
			return
		}
		if _, err := os.Stat(s); err != nil { // a file it is about to make
			if s = filepath.Dir(s); s == "/" {
				return
			}
			if _, err := os.Stat(s); err != nil {
				return
			}
		}
		named = append(named, real(s))
	}
	for _, a := range command[1:] {
		if program(a) {
			continue
		}
		add(a)
		if _, v, ok := strings.Cut(a, "="); ok {
			add(v)
		}
	}
	for _, v := range p.Named {
		add(v)
	}
	for _, h := range p.Hidden {
		h = real(h)
		// Naming a private folder opens it. Naming the whole home does not.
		if !slices.ContainsFunc(named, func(n string) bool { return n != home && inside(n, h) }) {
			hidden = append(hidden, h)
		}
	}
	for _, n := range named {
		if !inside(n, "/usr") && !inside(n, "/etc") {
			write = append(write, n)
		}
	}
	if d, err := os.Getwd(); err == nil && real(d) != home && real(d) != "/" {
		write = append(write, real(d))
	}
	write = append(write, os.TempDir(), "/tmp", "/dev", "/private/tmp", "/private/var/folders")
	for _, d := range []string{".cache", ".npm", ".local/share/uv", ".local/share/pnpm", ".bun/install", "Library/Caches"} { // where package runners unpack
		write = append(write, filepath.Join(home, d))
	}
	return write, hidden
}

func real(p string) string {
	if r, err := filepath.EvalSymlinks(p); err == nil {
		return r
	}
	return filepath.Clean(p)
}

// inside is true if p is dir or lies in it.
func inside(p, dir string) bool {
	return p == dir || strings.HasPrefix(p, strings.TrimSuffix(dir, string(filepath.Separator))+string(filepath.Separator))
}

// program is true for files that hold code. Naming one is no permission to change it.
func program(p string) bool {
	switch strings.ToLower(filepath.Ext(p)) {
	case ".js", ".mjs", ".cjs", ".ts", ".py", ".pyz", ".jar", ".rb", ".sh", ".ps1", ".exe", ".wasm", ".mcpb":
		return true
	}
	return false
}
