package install

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const codexFile = `# my settings
model = "gpt-6"
notify = ["python3", '/home/a/notify.py'] # a list
started = 2026-12-26T10:00:00Z
long = """
[mcp_servers.fake]
command = "not a server"
"""

[mcp_servers.files] # reads my files
command = "npx"
args = [
  "-y", # yes
  '@scope/server-files',
  "C:\\Users\\A Person\\notes",
]
startup_timeout_sec = 20

[mcp_servers.files.env]
LEVEL = "1"

[mcp_servers."no args"]
command = 'C:\tools\mine.exe'

[mcp_servers.docs]
url = "https://docs.example/mcp"
bearer_token_env_var = "DOCS_TOKEN"

[mcp_servers.signin]
url = "https://signin.example/mcp"

[mcp_servers.files.tools.read]
approval_mode = "approve"

[[things]]
command = "x"

[projects."/home/a/b"]
trust_level = "trusted"
`

func TestCodex(t *testing.T) {
	f := filepath.Join(t.TempDir(), "config.toml")
	if err := os.WriteFile(f, []byte(codexFile), 0o600); err != nil {
		t.Fatal(err)
	}
	read := func() map[string]entry {
		b, _ := os.ReadFile(f)
		l, err := tomlServers(b, "mcp_servers")
		if err != nil {
			t.Fatal(err)
		}
		m := map[string]entry{}
		for _, s := range l {
			m[s.name] = s.e
		}
		return m
	}
	was := read()
	if len(was) != 4 || !reflect.DeepEqual(was["files"].Args, []string{"-y", "@scope/server-files", `C:\Users\A Person\notes`}) || was["no args"].Command != `C:\tools\mine.exe` || was["files"].Env["LEVEL"] != "1" {
		t.Fatalf("%+v", was)
	}
	at := Target{"Codex", f, "mcp_servers"}
	ups := map[string]string{}
	cs, err := Add(at, `C:\Users\A Person\.checkpost\bin\checkpost.exe`, 7717, false, false, func(n, a string) error { ups[n] = a; return nil })
	if err != nil || len(cs) != 4 || cs[3].Done {
		t.Fatal(cs, err)
	}
	now := read()
	if e := now["no args"]; !wrapped(e) || e.Args[len(e.Args)-1] != `C:\tools\mine.exe` {
		t.Errorf("%+v", e)
	}
	if e := now["files"]; !wrapped(e) || !reflect.DeepEqual(e.Args[5:], append([]string{"--", "npx"}, was["files"].Args...)[0:]) {
		t.Errorf("%+v", e)
	}
	if now["docs"].URL != "http://127.0.0.1:7717/mcp/docs" || ups["docs"] != "https://docs.example/mcp" {
		t.Error(now["docs"], ups)
	}
	b, _ := os.ReadFile(f)
	for _, s := range []string{"# my settings", "# reads my files", "startup_timeout_sec = 20", "bearer_token_env_var", "[[things]]", "not a server"} {
		if !strings.Contains(string(b), s) {
			t.Error("lost:", s)
		}
	}
	if cs, _ = Add(at, "checkpost", 7717, false, true, nil); cs[0].Note != Already {
		t.Error("guarded twice", cs)
	}
	if _, err = Remove(at, false, ups); err != nil {
		t.Fatal(err)
	}
	back := read()
	back["no args"] = entry{Command: back["no args"].Command}
	if !reflect.DeepEqual(back, was) {
		t.Errorf("not as before: %+v", back)
	}
	for _, bad := range []string{"a = ", "[x", "a = \"b", "a = 1 b = 2", "[mcp_servers.x]\ncommand = 3", "a = [1, 2"} {
		if _, err := tomlServers([]byte(bad), "mcp_servers"); err == nil {
			t.Error("taken for valid:", bad)
		}
	}
	if l, err := tomlServers([]byte("mcp_servers.a = { command = \"x\" }\n[mcp_servers]\nb = { command = \"y\" }"), "mcp_servers"); err != nil || len(l) != 2 || l[0].note == "" || l[1].note == "" {
		t.Error(l, err)
	}
}

func FuzzToml(f *testing.F) {
	f.Add([]byte(codexFile))
	f.Fuzz(func(_ *testing.T, b []byte) { _, _ = tomlServers(b, "mcp_servers") })
}
