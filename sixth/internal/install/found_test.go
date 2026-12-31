package install

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func TestFound(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("the folders are those of Linux")
	}
	home := t.TempDir()
	server := `{"command":"npx","args":["x"]}`
	for p, s := range map[string]string{
		".lmstudio/mcp.json":        `{"mcpServers":{"a":` + server + `}}`,
		".config/zed/settings.json": "{ // my settings\n \"theme\":\"One\", \"context_servers\":{\"b\":" + server + "},}",
		".config/Code/User/globalStorage/acme.rover-ai/settings/rover_mcp.json": `{"mcpServers":{"c":{"url":"https://x.example/mcp"}}}`,
		".cursor/mcp.json":                        `{"mcpServers":{"known":` + server + `}}`,
		".config/Code/User/tasks.json":            `{"tasks":{"build":{"command":"make"}}}`,
		".config/Code/agentPlugins/x/1/.mcp.json": `{"mcpServers":{"pad":` + server + `}}`,
		".config/Code/agentPlugins/x/2/.mcp.json": `{"mcpServers":{"pad":` + server + `}}`,
		".config/other/a.json":                    `{"servers":{"db":{"host":"x"}}}`,
		".config/other/Cache/b.json":              `{"mcpServers":{"old":` + server + `}}`,
		".checkpost/mcp.json":                     `{"mcpServers":{"own":` + server + `}}`,
		".config/broken/c.json":                   `{"mcpServers":{"command`,
		"work/project/mcp.json":                   `{"mcpServers":{"project":` + server + `}}`,
	} {
		f := filepath.Join(home, p)
		_ = os.MkdirAll(filepath.Dir(f), 0o700)
		_ = os.WriteFile(f, []byte(s), 0o600)
	}
	want := map[string]string{"Lmstudio": "mcpServers", "Zed": "context_servers", "Rover Ai": "mcpServers", "Code, plugin with pad": "mcpServers"}
	got := Found(home, Targets(home, ""))
	for _, x := range got {
		if want[x.Client] != x.Key {
			t.Error("took", x)
		}
		delete(want, x.Client)
		cs, err := Add(x, "/bin/checkpost", 7816, true, false, func(string, string) error { return nil })
		if err != nil || len(cs) != 1 || !cs[0].Done {
			t.Error(x, cs, err)
		}
		if cs, err = Remove(x, false, map[string]string{"c": "https://x.example/mcp"}); err != nil || len(cs) != 1 || !cs[0].Done {
			t.Error("back", x, cs, err)
		}
	}
	if len(want) > 0 {
		t.Error("missed", want)
	}
}
