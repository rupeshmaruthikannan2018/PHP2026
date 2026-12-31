package install

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestKeep(t *testing.T) {
	dir := t.TempDir()
	at, err := Keep(dir)
	if err != nil || !Kept(dir) {
		t.Fatal(at, err)
	}
	self, _ := os.Executable()
	if string(sum(at)) != string(sum(self)) {
		t.Fatal("the copy differs")
	}
	before, _ := os.Stat(at)
	if _, err := Keep(dir); err != nil {
		t.Fatal(err)
	}
	if now, _ := os.Stat(at); !os.SameFile(before, now) {
		t.Error("an equal copy was written again")
	}
	if err := os.WriteFile(at, []byte("an older version"), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := Keep(dir); err != nil || string(sum(at)) != string(sum(self)) {
		t.Error("an older copy was not replaced", err)
	}
	if err := os.WriteFile(filepath.Join(filepath.Dir(at), "version"), []byte("999.0"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(at, []byte("a newer version"), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := Keep(dir); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(at); string(b) != "a newer version" {
		t.Error("an old download replaced a newer copy")
	}
	if l, _ := os.ReadDir(filepath.Dir(at)); len(l) != 2 {
		t.Error("something was left behind", l)
	}
}

func TestNewer(t *testing.T) {
	for _, c := range []struct {
		a, b string
		want bool
	}{{"1.8", "", true}, {"1.10", "1.9", true}, {"1.8", "1.8", false}, {"1.8", "2.0", false}, {"1.8.1", "1.8", true}} {
		if Newer(c.a, c.b) != c.want {
			t.Error(c)
		}
	}
}

// Files offered for download carry the system in their name.
func TestDownloadedName(t *testing.T) {
	for cmd, want := range map[string]bool{`C:\Users\a\Downloads\checkpost-windows-amd64.exe`: true, "/x/checkpost-darwin-arm64": true, `D:\checkpost (1).exe`: true, "/usr/bin/checkpost": true, "/usr/bin/checkpoint": false} {
		if wrapped(entry{Command: cmd, Args: []string{"run", "--name", "a", "--", "b"}}) != want {
			t.Error(cmd)
		}
	}
}

func TestSameVersionEverywhere(t *testing.T) {
	b, err := os.ReadFile("../../android/AndroidManifest.xml")
	if os.IsNotExist(err) {
		t.Skip("run outside the source folder")
	}
	if err != nil || !strings.Contains(string(b), `versionName="`+Version+`"`) {
		t.Error("the Android app has another version than", Version, err)
	}
}
