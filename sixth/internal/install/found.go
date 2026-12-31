package install

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"time"
	"unicode"
)

// Found looks for AI apps that Targets does not know. It goes by the shape of
// their settings and not by names: a JSON file with an object in which every
// entry starts a program or names a web address, as MCP servers are listed. It
// reads only the folders where programs keep settings.
func Found(home string, known []Target) (out []Target) {
	type place struct {
		dir  string
		deep int
	}
	var todo, next []place
	roots := []string{filepath.Join(home, ".config")}
	switch runtime.GOOS {
	case "windows":
		roots = nil
		for _, k := range []string{"APPDATA", "LOCALAPPDATA"} {
			if d := os.Getenv(k); d != "" {
				roots = append(roots, d)
			}
		}
	case "darwin":
		roots = append(roots, filepath.Join(home, "Library", "Application Support"))
	}
	l, _ := os.ReadDir(home)
	for _, x := range l {
		if p := filepath.Join(home, x.Name()); x.IsDir() && strings.HasPrefix(x.Name(), ".") && !store(x.Name()) && !slices.Contains(roots, p) {
			todo = append(todo, place{p, 3})
		}
	}
	for _, r := range roots {
		todo = append(todo, place{r, 6}) // extensions of an editor sit this deep
	}
	// Level by level, many folders at a time: a virus scanner may look at every
	// file that is opened.
	newest := map[string]time.Time{}
	for left := 40000; len(todo) > 0 && left > 0; todo, next = next, nil {
		var mu sync.Mutex
		var wg sync.WaitGroup
		slots := make(chan struct{}, 16)
		for _, d := range todo {
			wg.Add(1)
			slots <- struct{}{}
			go func() {
				defer func() { <-slots; wg.Done() }()
				l, _ := os.ReadDir(d.dir)
				mu.Lock()
				left -= len(l)
				mu.Unlock()
				for _, x := range l {
					p := filepath.Join(d.dir, x.Name())
					if x.IsDir() {
						if d.deep > 1 && !store(x.Name()) {
							mu.Lock()
							next = append(next, place{p, d.deep - 1})
							mu.Unlock()
						}
						continue
					}
					if e := strings.ToLower(filepath.Ext(p)); e != ".json" && e != ".jsonc" || !x.Type().IsRegular() || slices.ContainsFunc(known, func(t Target) bool { return t.Path == p }) {
						continue
					}
					st, err := x.Info()
					if err != nil || st.Size() > 1<<20 {
						continue
					}
					b, err := os.ReadFile(p)
					if err != nil || !bytes.Contains(b, []byte(`"command"`)) && !bytes.Contains(b, []byte(`rl"`)) {
						continue
					}
					for _, k := range lists(b) {
						t := Target{Client: called(home, p), Path: p, Key: k}
						mu.Lock()
						if names := plugin(p, b, k); names == "" {
							out = append(out, t)
						} else {
							// An app keeps old versions of its plugins. The newest counts.
							t.Client += ", plugin with " + names
							i := slices.IndexFunc(out, func(o Target) bool { return o.Client == t.Client })
							if i < 0 {
								out = append(out, t)
							} else if st.ModTime().After(newest[t.Client]) {
								out[i] = t
							}
							if st.ModTime().After(newest[t.Client]) {
								newest[t.Client] = st.ModTime()
							}
						}
						mu.Unlock()
					}
				}
			}()
		}
		wg.Wait()
		slices.SortFunc(next, func(a, b place) int { return strings.Compare(a.dir, b.dir) })
	}
	slices.SortFunc(out, func(a, b Target) int { return strings.Compare(a.Client+a.Path, b.Client+b.Path) })
	return out
}

// plugin names the servers in the file of an app's plugin, or nothing if the
// file belongs to no plugin.
func plugin(path string, b []byte, key string) string {
	if !strings.Contains(strings.ToLower(filepath.ToSlash(filepath.Dir(path))), "plugin") {
		return ""
	}
	b = blank(b)
	top, _ := members(b, 0)
	var names []string
	for _, m := range top {
		if m.key == key {
			ms, _ := members(b, m.start)
			for _, s := range ms {
				names = append(names, s.key)
			}
		}
	}
	slices.Sort(names)
	if len(names) > 3 {
		names = append(names[:3], "more")
	}
	return strings.Join(names, ", ")
}

// store is true for folders that hold downloads and copies, not settings.
func store(name string) bool {
	n := strings.ToLower(name)
	for _, w := range []string{"cache", "node_modules", "backup", "history", "logs", "trash", "temp", "checkpost", "workspacestorage", "indexeddb", "crash"} {
		if strings.Contains(n, w) {
			return true
		}
	}
	return n == ".git" || n == "tmp"
}

// lists names the members of a settings file that have the shape of a server list.
func lists(b []byte) (out []string) {
	b = blank(b)
	top, err := members(b, 0)
	if err != nil {
		return nil
	}
	for _, m := range top {
		ms, err := members(b, m.start)
		if err != nil || len(ms) == 0 {
			continue
		}
		ok := true
		for _, s := range ms {
			var e entry
			if json.Unmarshal(b[s.start:s.end], &e) != nil || e.Command == "" && !web(e.URL) && !web(e.SURL) && !web(e.HURL) {
				ok = false
				break
			}
		}
		// Editors list tasks and tools in the same shape. Those of MCP say so.
		if k := strings.ToLower(m.key); ok && (strings.Contains(k, "mcp") || strings.Contains(k, "server")) {
			out = append(out, m.key)
		}
	}
	return
}

func web(s string) bool { return strings.HasPrefix(s, "https://") || strings.HasPrefix(s, "http://") }

// called makes a name for the app from where its settings are.
func called(home, path string) string {
	r, err := filepath.Rel(home, path)
	if err != nil {
		r = filepath.Base(filepath.Dir(path))
	}
	parts := strings.Split(filepath.ToSlash(r), "/")
	skip := []string{".config", "library", "application support", "appdata", "roaming", "local", ".local", "share"}
	for len(parts) > 2 && slices.Contains(skip, strings.ToLower(parts[0])) {
		parts = parts[1:]
	}
	n := parts[0]
	for i, p := range parts {
		if p == "globalStorage" && i+2 < len(parts) { // an extension: publisher.name
			n = parts[i+1][strings.LastIndexByte(parts[i+1], '.')+1:]
		}
	}
	w := strings.FieldsFunc(strings.TrimSuffix(n, filepath.Ext(path)), func(r rune) bool { return r == '.' || r == '-' || r == '_' || r == ' ' })
	for i := range w {
		x := []rune(w[i])
		x[0] = unicode.ToUpper(x[0])
		w[i] = string(x)
	}
	if len(w) == 0 {
		return "AI app"
	}
	return strings.Join(w, " ")
}
