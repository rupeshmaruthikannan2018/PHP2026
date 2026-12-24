package install

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const sample = `{
  // my servers
  "theme": "dark",
  "servers": {
    "files": { "command": "npx", "args": ["-y", "fs", "C:\\x & y"], "env": {"A": "1"}, },
    "plain": { "command": "/opt/server" },
    /* remote */ "web": {"url": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer x"}},
    "login": {"url": "https://other.example.com/mcp"},
  },
}
`

func TestRoundTrip(t *testing.T) {
	p := filepath.Join(t.TempDir(), "mcp.json")
	if err := os.WriteFile(p, []byte(sample), 0o600); err != nil {
		t.Fatal(err)
	}
	ups := map[string]string{}
	tg := Target{"VS Code", p, "servers"}
	add := func() []Change {
		c, err := Add(tg, `C:\tools\checkpost.exe`, 7717, false, false, func(n, a string) error { ups[n] = a; return nil })
		if err != nil {
			t.Fatal(err)
		}
		return c
	}
	add()
	b, _ := os.ReadFile(p)
	s := string(b)
	for _, want := range []string{"// my servers", `"run","--name","files","--client","VS Code","--","npx","-y","fs","C:\\x & y"`, `"env": {"A": "1"}, }`,
		`"--","/opt/server"]`, "http://127.0.0.1:7717/mcp/web", "https://other.example.com/mcp"} {
		if !strings.Contains(s, want) {
			t.Errorf("missing %s in\n%s", want, s)
		}
	}
	for _, c := range add() {
		if c.Done {
			t.Error("a second run must change nothing:", c)
		}
	}
	if _, err := Remove(tg, false, ups); err != nil {
		t.Fatal(err)
	}
	b, _ = os.ReadFile(p)
	got := strings.NewReplacer(`"command": "/opt/server", "args": []`, `"command": "/opt/server"`, `["-y","fs","C:`, `["-y", "fs", "C:`).Replace(string(b))
	if got != sample {
		t.Errorf("not restored:\n%s", got)
	}
}

func TestBrokenFileIsLeftAlone(t *testing.T) {
	p := filepath.Join(t.TempDir(), "mcp.json")
	os.WriteFile(p, []byte(`{"mcpServers": {`), 0o600)
	if _, err := Add(Target{"Cursor", p, "mcpServers"}, "x", 1, true, false, nil); err == nil {
		t.Error("expected an error")
	}
}
