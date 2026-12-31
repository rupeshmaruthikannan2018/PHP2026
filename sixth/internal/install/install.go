package install

import (
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
)

// Target is a settings file of an AI app.
type Target struct {
	Client string
	Path   string
	Key    string // name of the object that lists servers
}

// Targets lists where known apps keep their servers. cwd adds the files a
// project folder may carry.
func Targets(home, cwd string) []Target {
	app := filepath.Join(home, ".config")
	switch runtime.GOOS {
	case "windows":
		if app = os.Getenv("APPDATA"); app == "" {
			app = filepath.Join(home, "AppData", "Roaming")
		}
	case "darwin":
		app = filepath.Join(home, "Library", "Application Support")
	}
	t := []Target{
		{"Claude Desktop", filepath.Join(app, "Claude", "claude_desktop_config.json"), "mcpServers"},
		{"Claude Code", filepath.Join(home, ".claude.json"), "mcpServers"},
		{"Cursor", filepath.Join(home, ".cursor", "mcp.json"), "mcpServers"},
		{"VS Code", filepath.Join(app, "Code", "User", "mcp.json"), "servers"},
		{"Windsurf", filepath.Join(home, ".codeium", "windsurf", "mcp_config.json"), "mcpServers"},
		{"Gemini CLI", filepath.Join(home, ".gemini", "settings.json"), "mcpServers"},
		{"Codex", filepath.Join(codex(home), "config.toml"), "mcp_servers"},
	}
	// Claude Desktop from the Microsoft Store has settings of its own, in a
	// folder that ends in a mark of the publisher.
	if d := os.Getenv("LOCALAPPDATA"); runtime.GOOS == "windows" && d != "" {
		l, _ := filepath.Glob(filepath.Join(d, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude", "claude_desktop_config.json"))
		for _, p := range l {
			t = append(t, Target{"Claude Desktop", p, "mcpServers"})
		}
	}
	if cwd != "" && cwd != home {
		t = append(t, Target{"Claude Code", filepath.Join(cwd, ".mcp.json"), "mcpServers"},
			Target{"Codex", filepath.Join(cwd, ".codex", "config.toml"), "mcp_servers"},
			Target{"Cursor", filepath.Join(cwd, ".cursor", "mcp.json"), "mcpServers"},
			Target{"VS Code", filepath.Join(cwd, ".vscode", "mcp.json"), "servers"})
	}
	return t
}

func codex(home string) string {
	if d := os.Getenv("CODEX_HOME"); d != "" {
		return d
	}
	return filepath.Join(home, ".codex")
}

// Already is the note on a server that needs no change.
const Already = "already guarded"

// Change is one server that was or would be changed.
type Change struct {
	Client, Path, Server, Note string
	Done                       bool
}

type entry struct {
	Command string            `json:"command"`
	Args    []string          `json:"args"`
	URL     string            `json:"url"`
	SURL    string            `json:"serverUrl"`
	HURL    string            `json:"httpUrl"`
	Headers map[string]string `json:"headers"`
	Env     map[string]string `json:"env"`
}

func wrapped(e entry) bool {
	b, ok := strings.CutPrefix(strings.ToLower(e.Command[strings.LastIndexAny(e.Command, `/\`)+1:]), "checkpost")
	// A download may be called checkpost-windows-amd64.exe or checkpost (1).exe.
	return ok && (b == "" || strings.ContainsAny(b[:1], ".-_ (")) && len(e.Args) > 0 && e.Args[0] == "run"
}

// Ready is set by the background process. It knows the remote servers that need
// no sign-in from the app any more, and what belongs behind their local address.
var Ready = func(name, addr string) (tail string, ok bool) { return "", false }

// Add wraps every server in t. exe is this program, port the background
// process. remote is called for each remote server and stores its address.
func Add(t Target, exe string, port int, all, dry bool, remote func(name, addr string) error) ([]Change, error) {
	return walk(t, dry, func(name string, e entry, ms []member) ([]edit, string, error) {
		if wrapped(e) || strings.Contains(e.URL+e.SURL+e.HURL, fmt.Sprintf("127.0.0.1:%d/mcp/", port)) {
			return nil, Already, nil
		}
		if e.Command != "" {
			args := append([]string{"run", "--name", name, "--client", t.Client, "--", e.Command}, e.Args...)
			var es []edit
			has := false
			for _, m := range ms {
				if m.key == "args" {
					has = true
				}
			}
			for _, m := range ms {
				switch m.key {
				case "command":
					s := text(exe)
					if !has {
						if isToml(t.Path) {
							s += "\nargs = " + text(args)
						} else {
							s += `, "args": ` + text(args)
						}
					}
					es = append(es, edit{m.start, m.end, s})
				case "args":
					es = append(es, edit{m.start, m.end, text(args)})
				}
			}
			return es, "", nil
		}
		for _, m := range ms {
			addr := map[string]string{"url": e.URL, "serverUrl": e.SURL, "httpUrl": e.HURL}[m.key]
			if addr == "" {
				continue
			}
			tail, ok := Ready(name, addr)
			if len(e.Headers) == 0 && !all && !ok {
				return nil, "remote server that may need a browser sign-in; use --remote to guard it anyway", nil
			}
			if !dry {
				if err := remote(name, addr); err != nil {
					return nil, "", err
				}
			}
			return []edit{{m.start, m.end, text(fmt.Sprintf("http://127.0.0.1:%d/mcp/%s", port, url.PathEscape(name)) + tail)}}, "", nil
		}
		return nil, "not a kind of server Checkpost knows", nil
	})
}

// Remove undoes Add.
func Remove(t Target, dry bool, upstream map[string]string) ([]Change, error) {
	return walk(t, dry, func(name string, e entry, ms []member) ([]edit, string, error) {
		var es []edit
		if wrapped(e) {
			i := 0
			for i < len(e.Args) && e.Args[i] != "--" {
				i++
			}
			if i+1 >= len(e.Args) {
				return nil, "the original command is missing", nil
			}
			for _, m := range ms {
				switch m.key {
				case "command":
					es = append(es, edit{m.start, m.end, text(e.Args[i+1])})
				case "args":
					es = append(es, edit{m.start, m.end, text(e.Args[i+2:])})
				}
			}
			return es, "", nil
		}
		for _, m := range ms {
			addr := map[string]string{"url": e.URL, "serverUrl": e.SURL, "httpUrl": e.HURL}[m.key]
			if strings.HasPrefix(addr, "http://127.0.0.1:") && strings.Contains(addr, "/mcp/") {
				if up := upstream[name]; up != "" {
					return []edit{{m.start, m.end, text(up)}}, "", nil
				}
				return nil, "the original address is not known", nil
			}
		}
		return nil, "", nil
	})
}

func walk(t Target, dry bool, f func(string, entry, []member) ([]edit, string, error)) ([]Change, error) {
	orig, err := os.ReadFile(t.Path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if isToml(t.Path) {
		return walkToml(t, orig, dry, f)
	}
	b := blank(orig)
	if len(strings.TrimSpace(string(b))) == 0 {
		return nil, nil
	}
	top, err := members(b, 0)
	if err != nil {
		return nil, fmt.Errorf("%s is not valid JSON, so it was left alone: %w", t.Path, err)
	}
	var out []Change
	var es []edit
	servers := func(at int) error {
		list, err := members(b, at)
		if err != nil {
			return err
		}
		for _, m := range list {
			ms, err := members(b, m.start)
			if err != nil {
				continue
			}
			var e entry
			if json.Unmarshal(b[m.start:m.end], &e) != nil {
				out = append(out, Change{t.Client, t.Path, m.key, "could not be read", false})
				continue
			}
			ed, note, err := f(m.key, e, ms)
			if err != nil {
				return err
			}
			if len(ed) > 0 || note != "" {
				out = append(out, Change{t.Client, t.Path, m.key, note, len(ed) > 0})
			}
			es = append(es, ed...)
		}
		return nil
	}
	for _, m := range top {
		switch {
		case m.key == t.Key:
			if err := servers(m.start); err != nil {
				return nil, fmt.Errorf("%s: %w", t.Path, err)
			}
		case m.key == "projects" && t.Client == "Claude Code": // servers kept per project
			ps, err := members(b, m.start)
			if err != nil {
				continue
			}
			for _, p := range ps {
				inner, err := members(b, p.start)
				if err != nil {
					continue
				}
				for _, x := range inner {
					if x.key == t.Key {
						if err := servers(x.start); err != nil {
							return nil, fmt.Errorf("%s: %w", t.Path, err)
						}
					}
				}
			}
		}
	}
	if len(es) == 0 || dry {
		return out, nil
	}
	if err := replace(t.Path, orig, es, false); err != nil {
		return nil, fmt.Errorf("%s: %w", t.Path, err)
	}
	return out, nil
}

func walkToml(t Target, orig []byte, dry bool, f func(string, entry, []member) ([]edit, string, error)) ([]Change, error) {
	l, err := tomlServers(orig, t.Key)
	if err != nil {
		return nil, fmt.Errorf("%s was left alone: %w", t.Path, err)
	}
	var out []Change
	var es []edit
	for _, s := range l {
		if s.note != "" {
			out = append(out, Change{t.Client, t.Path, s.name, s.note, false})
			continue
		}
		if s.e.Command == "" && s.e.URL == "" {
			continue // only its options are here
		}
		ed, note, err := f(s.name, s.e, s.ms)
		if err != nil {
			return nil, err
		}
		if len(ed) > 0 || note != "" {
			out = append(out, Change{t.Client, t.Path, s.name, note, len(ed) > 0})
		}
		es = append(es, ed...)
	}
	if len(es) == 0 || dry {
		return out, nil
	}
	if err := replace(t.Path, orig, es, false); err != nil {
		return nil, fmt.Errorf("%s: %w", t.Path, err)
	}
	return out, nil
}

func sortEdits(es []edit) { sort.Slice(es, func(i, j int) bool { return es[i].start < es[j].start }) }
