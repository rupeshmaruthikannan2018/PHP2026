// Package supply looks at the package a server is started from, before it
// starts: is it known to be harmful, was it taken down, does this version have
// known holes, and how long has it been out. Harmful versions of honest
// packages are usually found within hours or days, so new versions wait.
package supply

import (
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
)

// Package is what a launcher such as npx or uvx is told to fetch and run.
type Package struct {
	Kind     string `json:"kind"` // npm or pypi
	Runner   string `json:"runner"`
	Name     string `json:"name"`
	Want     string `json:"want,omitempty"` // version, range or tag as written; empty means the newest
	Registry string `json:"-"`
}

// Hole is a published security problem of one version.
type Hole struct {
	Title string `json:"title"`
	Grave bool   `json:"grave"` // rated critical
	Fixed string `json:"fixed,omitempty"`
}

// State is what is known about a package now.
type State struct {
	Package
	Version string    `json:"version,omitempty"` // the version that will run
	Out     time.Time `json:"out,omitzero"`      // when that version was published
	First   time.Time `json:"first,omitzero"`    // when the package first appeared
	Harmful string    `json:"harmful,omitempty"` // name of the harmful package, this one or one it brings along
	Gone    bool      `json:"gone,omitempty"`    // not in the public registry, or not any more
	Holes   []Hole    `json:"holes,omitempty"`
	Unknown string    `json:"unknown,omitempty"` // why it could not be looked up
	Before  time.Time `json:"before,omitzero"`   // the launcher must take nothing newer
	Sum     string    `json:"sum,omitempty"`     // checksums the registry gives for this version
	Young   bool      `json:"young,omitempty"`   // a fixed version, or a whole package, that is newer than the wait
}

// Swapped is true if a checksum that was seen before is now another one, or
// gone. New files next to the old ones are normal.
func Swapped(old, now string) bool {
	if old == "" || now == "" {
		return false
	}
	have := strings.Split(now, "\n")
	for _, x := range strings.Split(old, "\n") {
		if !slices.Contains(have, x) {
			return true
		}
	}
	return false
}

// Known is true if there is a package to look at.
func (s State) Known() bool { return s.Name != "" }

var (
	exact   = regexp.MustCompile(`^v?\d+(?:\.\d+)+(?:[-+.]?[0-9A-Za-z][0-9A-Za-z.+-]*)?$`)
	npmName = regexp.MustCompile(`^(?:@[a-z0-9~][\w.~-]*/)?[a-zA-Z0-9~][\w.~-]*$`)
	pyName  = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$`)
	valued  = map[string]bool{"--python": true, "-c": true, "--call": true, "--registry": true, "--index-url": true, "--with": true, "-w": true, "--workspace": true, "--index": true, "--default-index": true, "--cache": true, "--directory": true, "--project": true}
)

func base(s string) string {
	s = strings.ToLower(path.Base(strings.ReplaceAll(s, `\`, "/")))
	for _, x := range []string{".exe", ".cmd", ".ps1"} {
		s = strings.TrimSuffix(s, x)
	}
	return s
}

// Launcher tells which launcher a command uses, and returns its arguments.
// Forms such as "cmd /c npx", "npm exec" and "uv tool run" are understood.
func Launcher(cmd []string) (string, []string) {
	for len(cmd) > 2 && (base(cmd[0]) == "cmd" && strings.EqualFold(cmd[1], "/c")) {
		cmd = cmd[2:]
	}
	if len(cmd) == 0 {
		return "", nil
	}
	b, args := base(cmd[0]), cmd[1:]
	first := func(n int) string {
		if n < len(args) {
			return args[n]
		}
		return ""
	}
	switch {
	case b == "npx" || b == "bunx" || b == "uvx" || b == "pnpx":
		return b, args
	case b == "npm" && (first(0) == "exec" || first(0) == "x"):
		return "npx", args[1:]
	case b == "uv" && first(0) == "tool" && first(1) == "run":
		return "uvx", args[2:]
	case b == "pnpm" && (first(0) == "dlx"):
		return "pnpx", args[1:]
	case b == "yarn" && first(0) == "dlx":
		return "yarn", args[1:]
	case b == "bun" && first(0) == "x":
		return "bunx", args[1:]
	case b == "pipx" && first(0) == "run":
		return "pipx", args[1:]
	}
	return "", nil
}

// Spec finds the package among the arguments of a launcher.
func Spec(args []string) string {
	for i := 0; i < len(args); i++ {
		a := args[i]
		switch {
		case a == "-p" || a == "--package" || a == "--from" || a == "--spec":
			if i+1 < len(args) {
				return args[i+1]
			}
		case strings.HasPrefix(a, "--package=") || strings.HasPrefix(a, "--from=") || strings.HasPrefix(a, "--spec="):
			return a[strings.IndexByte(a, '=')+1:]
		case valued[a]:
			i++
		case !strings.HasPrefix(a, "-"):
			return a
		}
	}
	return ""
}

// Find reads the package out of a command. ok is false if the command starts
// something else: a file, a folder, an address, a container.
func Find(cmd []string) (p Package, ok bool) {
	run, args := Launcher(cmd)
	s := Spec(args)
	if run == "" || s == "" || strings.Contains(s, "://") || strings.HasPrefix(s, ".") || filepath.IsAbs(s) || strings.Contains(s, "git+") {
		return
	}
	p.Runner = run
	if run == "uvx" || run == "pipx" {
		p.Kind = "pypi"
		n, extra := s, ""
		if i := strings.IndexAny(s, "=<>!~@ ;"); i > 0 {
			n, extra = s[:i], strings.TrimSpace(s[i:])
		}
		n, _, _ = strings.Cut(n, "[")
		p.Name = strings.ToLower(regexp.MustCompile(`[-_.]+`).ReplaceAllString(n, "-"))
		p.Want = strings.TrimPrefix(strings.TrimPrefix(extra, "=="), "@")
		if p.Want == "latest" {
			p.Want = ""
		}
		return p, pyName.MatchString(p.Name)
	}
	p.Kind = "npm"
	p.Name = s
	if i := strings.LastIndexByte(s, '@'); i > 0 {
		p.Name, p.Want = s[:i], s[i+1:]
	}
	if p.Want == "latest" {
		p.Want = ""
	}
	return p, npmName.MatchString(p.Name) && !strings.Contains(p.Want, "/")
}

// Exact is true if the command names one version.
func (p Package) Exact() bool { return exact.MatchString(p.Want) }

// Waits is true if the launcher can be told to take nothing newer than a date.
func (p Package) Waits() bool { return p.Runner == "npx" || p.Runner == "uvx" || p.Runner == "pnpx" }

// Env returns the settings that hold new versions back, for the package and
// for everything it brings along. What the person has set themselves stays.
func (s State) Env(environ []string) []string {
	if s.Before.IsZero() || !s.Waits() {
		return nil
	}
	has := func(names ...string) bool {
		return slices.ContainsFunc(environ, func(e string) bool {
			k, _, _ := strings.Cut(e, "=")
			return slices.ContainsFunc(names, func(n string) bool { return strings.EqualFold(k, n) })
		})
	}
	at := s.Before.UTC().Format(time.RFC3339)
	switch s.Runner {
	case "npx":
		if has("npm_config_before", "npm_config_min_release_age") {
			return nil
		}
		return []string{"npm_config_before=" + at}
	case "uvx":
		if has("UV_EXCLUDE_NEWER") {
			return nil
		}
		return []string{"UV_EXCLUDE_NEWER=" + at}
	case "pnpx":
		if has("npm_config_minimum_release_age", "pnpm_config_minimum_release_age") {
			return nil
		}
		m := itoa(int(time.Since(s.Before).Minutes()))
		return []string{"npm_config_minimum_release_age=" + m, "pnpm_config_minimum_release_age=" + m}
	}
	return nil
}
