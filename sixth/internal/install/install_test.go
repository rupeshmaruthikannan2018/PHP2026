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

func TestHooks(t *testing.T) {
	for name, before := range map[string]string{
		"empty":  "",
		"plain":  "{}\n",
		"others": "{\n  // mine\n  \"model\": \"opus\",\n  \"hooks\": {\n    \"PreToolUse\": [{\"matcher\": \"Bash\", \"hooks\": [{\"type\": \"command\", \"command\": \"a && b > c\"}]}],\n    \"Stop\": [{\"hooks\": []}]\n  }\n}\n",
		"none":   "{\n  \"model\": \"opus\"\n}\n",
		"void":   "{\"hooks\": {}}",
	} {
		home := t.TempDir()
		t.Setenv("CLAUDE_CONFIG_DIR", "")
		os.Mkdir(filepath.Join(home, ".claude"), 0o700)
		at := HookTargets(home)[0]
		p := at.Path
		if name != "empty" {
			os.WriteFile(p, []byte(before), 0o600)
		}
		for range 2 { // the second time must not add a second copy
			if err := at.Set(`C:\x\checkpost.exe`, true); err != nil {
				t.Fatal(name, err)
			}
		}
		b, _ := os.ReadFile(p)
		if on, err := at.Hooked(); !on || err != nil || strings.Count(string(b), "checkpost.exe") != 4 {
			t.Errorf("%s: %v\n%s", name, err, b)
		}
		if name == "others" && (!strings.Contains(string(b), "a && b > c") || !strings.Contains(string(b), "// mine") || !strings.Contains(string(b), `"Stop": [{"hooks": []}]`)) {
			t.Errorf("other settings were lost:\n%s", b)
		}
		if err := at.Set("", false); err != nil {
			t.Fatal(name, err)
		}
		b, _ = os.ReadFile(p)
		if on, _ := at.Hooked(); on || strings.Contains(string(b), "checkpost") || name == "others" && !strings.Contains(string(b), "a && b > c") {
			t.Errorf("%s: not taken out:\n%s", name, b)
		}
	}
}

func TestCursorHooks(t *testing.T) {
	home := t.TempDir()
	os.Mkdir(filepath.Join(home, ".cursor"), 0o700)
	l := HookTargets(home)
	at := l[len(l)-1]
	for range 2 {
		if err := at.Set("/opt/my apps/checkpost", true); err != nil {
			t.Fatal(err)
		}
	}
	b, _ := os.ReadFile(at.Path)
	if on, err := at.Hooked(); !on || err != nil || strings.Count(string(b), "/checkpost' hook --client Cursor") != 3 || !strings.Contains(string(b), `"version": 1`) || !strings.Contains(string(b), `"failClosed": true`) {
		t.Errorf("%v\n%s", err, b)
	}
	if err := at.Set("", false); err != nil {
		t.Fatal(err)
	}
	if b, _ = os.ReadFile(at.Path); strings.Contains(string(b), "checkpost") {
		t.Errorf("not taken out:\n%s", b)
	}
}
