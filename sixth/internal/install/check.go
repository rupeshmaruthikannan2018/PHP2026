package install

import (
	"net"
	"net/url"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"checkpost/internal/secrets"
	"checkpost/internal/supply"
)

// Finding is a weak spot in how a server is set up.
type Finding struct {
	Client string `json:"client"`
	Server string `json:"server"`
	Grave  bool   `json:"grave"`
	Text   string `json:"text"`
	Fix    string `json:"fix"`
}

// Check reads the settings of one app. It starts nothing and changes nothing.
func Check(t Target, port int) ([]Finding, error) {
	var out []Finding
	_, err := walk(t, true, func(name string, e entry, _ []member) ([]edit, string, error) {
		out = append(out, look(t.Client, name, e, port)...)
		return nil, "", nil
	})
	return out, err
}

var (
	pinnedNpm = regexp.MustCompile(`^(?:@[^/@]+/)?[^@/]+@v?\d+\.\d+\.\d+`)
	pinnedPy  = regexp.MustCompile(`==\d|@v?\d+(?:\.\d+)+`)
	pinnedGit = regexp.MustCompile(`@[0-9a-f]{40}$|#[0-9a-f]{40}$`)
	pipeShell = regexp.MustCompile(`(?i)\b(?:curl|wget|iwr|invoke-webrequest)\b[^|]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|\biex\b`)
	flagValue = map[string]bool{"-p": true, "--package": true, "--from": true, "--with": true, "--python": true, "-c": true, "--call": true, "--registry": true, "--index-url": true}
)

// NotGuarded is what the check says about a server without the guard.
const NotGuarded = "It is not guarded."

// Started is a server that an app starts as a program.
type Started struct {
	Client, Server string
	Command        []string // its own command, without the guard
	Env            map[string]string
}

// Commands lists the servers of one app that are started as programs.
func Commands(t Target) (out []Started) {
	_, _ = walk(t, true, func(name string, e entry, _ []member) ([]edit, string, error) {
		if cmd := ownCommand(e); e.Command != "" && len(cmd) > 0 {
			out = append(out, Started{t.Client, name, cmd, e.Env})
		}
		return nil, "", nil
	})
	return
}

// Kinds returns the addresses of those servers that have one.
func Kinds(t Target) map[string]string {
	out := map[string]string{}
	_, _ = walk(t, true, func(name string, e entry, _ []member) ([]edit, string, error) {
		if a := e.URL + e.SURL + e.HURL; a != "" && e.Command == "" {
			out[name] = a
		}
		return nil, "", nil
	})
	return out
}

func ownCommand(e entry) []string {
	cmd := append([]string{e.Command}, e.Args...)
	if wrapped(e) {
		i := 0
		for i < len(cmd) && cmd[i] != "--" {
			i++
		}
		cmd = cmd[min(i+1, len(cmd)):]
	}
	return cmd
}

func look(client, name string, e entry, port int) (out []Finding) {
	add := func(grave bool, text, fix string) { out = append(out, Finding{client, name, grave, text, fix}) }
	cmd := ownCommand(e)
	guarded := wrapped(e)
	addr := e.URL + e.SURL + e.HURL
	if u, err := url.Parse(addr); addr != "" && err == nil {
		ip := net.ParseIP(u.Hostname())
		home := u.Hostname() == "localhost" || ip != nil && ip.IsLoopback()
		guarded = home && u.Port() == strconv.Itoa(port) && strings.HasPrefix(u.Path, "/mcp/")
		if u.Scheme == "http" && !home {
			add(true, "It is reached without encryption, so anyone on the way can read and change what it says.", "Use its https:// address.")
		}
	}
	if !guarded {
		add(false, NotGuarded, "Choose Guard for "+client+", or add its address under Remote servers.")
	}
	var plain []string
	for k, v := range e.Env {
		if len(secrets.Find(k+"="+v)) > 0 && !strings.Contains(v, "${") {
			plain = append(plain, k)
		}
	}
	for _, v := range e.Headers {
		if len(secrets.Find("token="+strings.TrimPrefix(v, "Bearer "))) > 0 && !strings.Contains(v, "${") {
			plain = append(plain, "a header")
		}
	}
	if len(secrets.Find(strings.Join(cmd, " "))) > 0 {
		plain = append(plain, "its command")
	}
	slices.Sort(plain)
	if len(plain) > 0 {
		add(false, "A key is written openly in the settings file, in "+list(plain)+". Every program that runs as you can read it.", "Give it a key with few rights, and do not share the file.")
	}
	if len(cmd) == 0 || cmd[0] == "" {
		return
	}
	line := strings.Join(cmd, " ")
	if pipeShell.MatchString(line) {
		add(true, "Each start downloads a script from the internet and runs it.", "Install the server once and start that copy.")
	}
	base := strings.ToLower(filepath.Base(strings.ReplaceAll(cmd[0], `\`, "/")))
	base = strings.TrimSuffix(strings.TrimSuffix(base, ".exe"), ".cmd")
	args := cmd[1:]
	if base == "cmd" && len(args) > 1 && strings.EqualFold(args[0], "/c") {
		base, args = strings.TrimSuffix(strings.ToLower(args[1]), ".cmd"), args[2:]
	}
	if base == "uv" && len(args) > 1 && args[0] == "tool" && args[1] == "run" {
		base, args = "uvx", args[2:]
	}
	if (base == "pnpm" || base == "yarn") && len(args) > 0 && args[0] == "dlx" {
		base, args = "npx", args[1:]
	}
	switch base {
	case "npx", "bunx", "uvx", "pipx":
		if base == "pipx" && len(args) > 0 && args[0] == "run" {
			args = args[1:]
		}
		if p := pack(args); p != "" {
			ok := pinnedNpm.MatchString(p) || pinnedGit.MatchString(p)
			name := strings.TrimSuffix(p, "@latest")
			example := name + "@1.2.3"
			if base == "uvx" || base == "pipx" {
				ok = pinnedPy.MatchString(p) || pinnedGit.MatchString(p)
				example = name + "==1.2.3"
			}
			q, known := supply.Find(cmd)
			if waits := guarded && known && q.Waits(); !ok && !waits && !strings.HasPrefix(p, ".") && !strings.HasPrefix(p, "/") {
				add(false, "It can load a new version from the internet at a start, and nobody has read that version.", "Guard it: then a new version waits some days. Or name the version you use, for example "+example+".")
			}
		}
	case "docker", "podman":
		for i, a := range args {
			v := a
			if (a == "-v" || a == "--volume" || a == "--mount") && i+1 < len(args) {
				v = args[i+1]
			}
			v = strings.TrimPrefix(strings.TrimPrefix(v, "--volume="), "--mount=")
			switch {
			case a == "--privileged" || strings.Contains(v, "docker.sock"):
				add(true, "Its container may control the whole computer.", "Remove --privileged and the docker.sock folder from its command.")
			case v != a && strings.HasPrefix(v, "/:"):
				add(true, "Its container can see the whole disk.", "Give it only the folder it needs.")
			}
		}
	}
	if strings.Contains(line, "server-filesystem") || strings.Contains(line, "filesystem") {
		for _, a := range args {
			if c := strings.TrimRight(strings.ReplaceAll(a, `\`, "/"), "/"); a == "/" || c == "~" || c == "$HOME" || c == "${HOME}" || homeDir.MatchString(c) {
				add(true, "It can open every file in "+a+", also keys and private files.", "Give it only the folder you work in.")
			}
		}
	}
	return
}

var homeDir = regexp.MustCompile(`(?i)^(?:/home/[^/]+|/users/[^/]+|/root|[a-z]:|[a-z]:/users/[^/]+)$`)

// pack finds the name of the package among the arguments of npx or uvx.
func pack(args []string) string {
	for i := 0; i < len(args); i++ {
		a := args[i]
		switch {
		case a == "-p" || a == "--package" || a == "--from":
			if i+1 < len(args) {
				return args[i+1]
			}
		case strings.HasPrefix(a, "--package=") || strings.HasPrefix(a, "--from="):
			return a[strings.IndexByte(a, '=')+1:]
		case flagValue[a]:
			i++
		case !strings.HasPrefix(a, "-"):
			return a
		}
	}
	return ""
}

func list(s []string) string {
	if len(s) < 2 {
		return strings.Join(s, "")
	}
	return strings.Join(s[:len(s)-1], ", ") + " and " + s[len(s)-1]
}
