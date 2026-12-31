package supply

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestFind(t *testing.T) {
	for cmd, want := range map[string]string{
		"npx -y @scope/srv@1.2.3 /data":            "npm npx @scope/srv 1.2.3",
		"npx.cmd -y some-mcp":                      "npm npx some-mcp ",
		"cmd /c npx -y some-mcp@latest":            "npm npx some-mcp ",
		"npm exec --yes -- srv@^2":                 "npm npx srv ^2",
		"npx -p @a/b@2 tool --flag":                "npm npx @a/b 2",
		"pnpm dlx srv":                             "npm pnpx srv ",
		"bunx srv@1.0.0":                           "npm bunx srv 1.0.0",
		"uvx mcp-server-git --repository /x":       "pypi uvx mcp-server-git ",
		"uvx --from My_Pkg[cli]==2.1 tool":         "pypi uvx my-pkg 2.1",
		"uvx --python 3.12 srv@1.4":                "pypi uvx srv 1.4",
		"uv tool run --from=srv>=2,<3 srv":         "pypi uvx srv >=2,<3",
		`C:\Users\a\AppData\Roaming\npm\npx.cmd x`: "npm npx x ",
		"pipx run srv":                             "pypi pipx srv ",
		"node server.js":                           "",
		"uvx --from git+https://github.com/a/b x":  "",
		"npx ./local":                              "",
		"npx github:a/b":                           "",
		"npx -y https://x.example/a.tgz":           "",
		"docker run -i img":                        "",
		"npx":                                      "",
		"cmd /c":                                   "",
	} {
		got := ""
		if p, ok := Find(strings.Fields(cmd)); ok {
			got = fmt.Sprint(p.Kind, " ", p.Runner, " ", p.Name, " ", p.Want)
		}
		if got != want {
			t.Errorf("%s: want %q, got %q", cmd, want, got)
		}
	}
}

func TestWithin(t *testing.T) {
	for _, c := range []struct {
		w, v string
		ok   bool
	}{{"1", "1.9.0", true}, {"1", "10.0.0", false}, {"^1.2.3", "1.3.0", true}, {"^1.2.3", "2.0.0", false}, {"^0.2.3", "0.3.0", false}, {"^0.2.3", "0.2.9", true}, {"~1.2.0", "1.3.0", false},
		{">=1.2,<2", "1.5", true}, {">=1.2,<2", "2.0", false}, {"~=2.2", "2.9", true}, {"~=2.2.1", "2.3", false}, {"beta", "1.0", false}, {"!=1.0", "1.1", true}} {
		if within(c.w, c.v) != c.ok {
			t.Error(c)
		}
	}
}

var now = time.Date(2026, 12, 28, 15, 0, 0, 0, time.UTC)

// registry plays npm and PyPI. ages are in days before now.
func registry(t *testing.T, ages map[string]map[string]float64, bad map[string]string) *httptest.Server {
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/bulk") {
			var q map[string][]string
			_ = json.NewDecoder(r.Body).Decode(&q)
			out := map[string][]map[string]any{}
			for n, vs := range q {
				for _, v := range vs {
					switch b := bad[n+"@"+v]; b {
					case "":
					case "malware":
						out[n] = append(out[n], map[string]any{"title": "Malware in " + n, "severity": "critical", "cwe": []string{"CWE-506"}})
					default:
						out[n] = append(out[n], map[string]any{"title": "Runs commands", "severity": b, "vulnerable_versions": ">=0.0.5 <9.9.9"})
					}
				}
			}
			_ = json.NewEncoder(w).Encode(out)
			return
		}
		n := strings.TrimPrefix(r.URL.Path, "/")
		vs, ok := ages[n]
		if n == "slow" {
			w.WriteHeader(503)
			return
		}
		if !ok {
			w.WriteHeader(404)
			return
		}
		times, all, top, best := map[string]string{}, map[string]any{}, "", 1e9
		for v, d := range vs {
			times[v] = now.Add(-time.Duration(d * 24 * float64(time.Hour))).Format(time.RFC3339)
			all[v] = map[string]any{}
			if d < best {
				top, best = v, d
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"dist-tags": map[string]string{"latest": top}, "time": times, "versions": all})
	}))
	t.Cleanup(s.Close)
	return s
}

func TestLook(t *testing.T) {
	r := registry(t, map[string]map[string]float64{
		"calm":  {"1.0.0": 300, "1.1.0": 30},
		"fresh": {"1.0.0": 300, "1.1.0": 30, "1.2.0": 0.1},
		"baby":  {"0.1.0": 2},
		"holed": {"1.0.0": 300, "1.1.0": 1},
		"evil":  {"1.0.15": 40, "1.0.16": 20},
		"empty": {},
	}, map[string]string{"evil@1.0.16": "malware", "holed@1.0.0": "critical"})
	l := Looker{HTTP: r.Client(), Npm: r.URL, Home: t.TempDir(), Now: now, Days: 7}
	for cmd, want := range map[string]string{
		"npx calm":        "1.1.0 before=2026-12-21",
		"npx fresh":       "1.1.0 before=2026-12-21",
		"npx fresh@1.2.0": "1.2.0 young before=2026-12-21",
		"npx fresh@1.0.0": "1.0.0 before=2026-12-21",
		"bunx fresh":      "1.2.0 before=2026-12-21",
		"npx baby":        "0.1.0 young before=2026-12-21",
		"npx holed":       "1.1.0 before=2026-12-27", // the repair does not wait
		"npx holed@1.0.0": "1.0.0 holes=1 before=2026-12-21",
		"npx evil":        "1.0.16 harmful before=2026-12-21",
		"npx evil@1.0.15": "1.0.15 before=2026-12-21",
		"npx evil@1.0.99": "1.0.99 gone",
		"npx nobody":      "gone",
		"npx empty":       "gone",
		"npx slow":        "unknown",
	} {
		p, _ := Find(strings.Fields(cmd))
		s := l.Look(context.Background(), p)
		got := s.Version
		if s.Young {
			got += " young"
		}
		if s.Harmful != "" {
			got += " harmful"
		}
		if s.Gone {
			got += " gone"
		}
		if s.Unknown != "" {
			got += " unknown"
		}
		if len(s.Holes) > 0 {
			got += fmt.Sprint(" holes=", len(s.Holes))
		}
		if !s.Before.IsZero() {
			got += " before=" + s.Before.Format("2006-01-02")
		}
		if strings.TrimSpace(got) != want {
			t.Errorf("%s: want %q, got %q", cmd, want, got)
		}
	}
	p, _ := Find([]string{"npx", "fresh@1.2.0"})
	s := l.Look(context.Background(), p)
	s.Allow()
	if e := s.Env(nil); len(e) != 1 || e[0] <= "npm_config_before=2026-12-28T12" {
		t.Error("after a yes", e)
	}
	if e := s.Env([]string{"NPM_CONFIG_BEFORE=2020-01-01"}); e != nil {
		t.Error("the person's own setting was replaced", e)
	}
	l.Days = 0
	if s := l.Look(context.Background(), p); s.Young || !s.Before.IsZero() {
		t.Error("no waiting", s)
	}
}

// A registry of the person's own is not talked about elsewhere.
func TestPrivate(t *testing.T) {
	asked := 0
	r := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { asked++; w.WriteHeader(404) }))
	defer r.Close()
	home := t.TempDir()
	_ = os.WriteFile(filepath.Join(home, ".npmrc"), []byte("@work:registry=https://npm.work.example/\n"), 0o600)
	l := Looker{HTTP: r.Client(), Npm: r.URL, Pypi: r.URL, Home: home, Now: now, Days: 7}
	for _, c := range []struct {
		cmd, env string
		private  bool
	}{{"npx @work/srv", "", true}, {"npx @other/srv", "", false}, {"npx srv", "npm_config_registry=https://npm.work.example", true}, {"npx srv", "npm_config_registry=https://registry.npmjs.org/", false}, {"uvx srv", "UV_INDEX_URL=https://py.work.example", true}, {"uvx srv", "", false}} {
		asked = 0
		if l.Env = nil; c.env != "" {
			l.Env = []string{c.env}
		}
		p, _ := Find(strings.Fields(c.cmd))
		s := l.Look(context.Background(), p)
		if (asked == 0) != c.private || c.private == s.Gone {
			t.Error(c, asked, s)
		}
	}
}

// A harmful package may come along with an honest one.
func TestTree(t *testing.T) {
	r := registry(t, nil, map[string]string{"plain-crypto-js@4.2.1": "malware"})
	home := t.TempDir()
	put := func(dir, dep, inner string) {
		d := filepath.Join(home, ".npm", "_npx", dir)
		_ = os.MkdirAll(filepath.Join(d, "node_modules"), 0o700)
		_ = os.WriteFile(filepath.Join(d, "package.json"), []byte(`{"dependencies":{"`+dep+`":"^1.0.0"}}`), 0o600)
		_ = os.WriteFile(filepath.Join(d, "node_modules", ".package-lock.json"), []byte(`{"packages":{"node_modules/`+dep+`":{"version":"1.0.0"},"node_modules/`+dep+`/node_modules/`+inner+`":{"version":"4.2.1"}}}`), 0o600)
	}
	put("aa", "good", "crypto-js")
	put("bb", "taken", "plain-crypto-js")
	l := Looker{HTTP: r.Client(), Npm: r.URL, Home: home, Now: now, Env: []string{"npm_config_cache=" + filepath.Join(home, ".npm")}}
	for n, want := range map[string]string{"good": "", "taken": "plain-crypto-js", "other": ""} {
		if got := l.Tree(context.Background(), Package{Kind: "npm", Runner: "npx", Name: n}); got != want {
			t.Error(n, got)
		}
	}
}
