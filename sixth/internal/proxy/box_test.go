package proxy

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"checkpost/internal/fence"
)

func TestBox(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	work := filepath.Join(home, "work")
	_ = os.MkdirAll(filepath.Join(work, ".ssh"), 0o700)
	b, err := box("docker", fence.Policy{Box: true, Net: true, Hidden: []string{filepath.Join(work, ".ssh")}}, []string{"npx", "-y", "some-mcp", work}, map[string]string{"API_KEY_X": "hidden-value"}, nil)
	line := strings.Join(b.cmd, " ")
	if err != nil || !strings.Contains(line, "source="+work+",target=") || !strings.Contains(line, "--network none") || !strings.Contains(line, ".ssh:ro") || strings.Contains(line, "hidden-value") || !slices.Contains(b.cmd, "API_KEY_X") {
		t.Errorf("%v %s", err, line)
	}
	for _, bad := range [][]string{{"npx", "x", home}, {"npx", "x", "~/"}, {"npx", "x", filepath.Dir(home)}, {"/usr/bin/some-server"}} {
		if _, err := box("docker", fence.Policy{Box: true}, bad, nil, nil); err == nil {
			t.Errorf("%v went into a container", bad)
		}
	}
	if inside(`C:\Users\a\x.txt`) != "/mnt/c/Users/a/x.txt" {
		t.Error(inside(`C:\Users\a\x.txt`))
	}
}
