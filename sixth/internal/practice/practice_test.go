package practice

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The practice servers may never leave their folder, whatever a person types.
func TestStaysInside(t *testing.T) {
	base := t.TempDir()
	dir, outside := filepath.Join(base, "files"), filepath.Join(base, "mine.txt")
	if err := os.WriteFile(outside, []byte("precious"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := fill(dir); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(base, filepath.Join(dir, "way-out")); err != nil {
		t.Skip("no links here")
	}
	call := func(name, args string) string {
		var out bytes.Buffer
		kind := own[name]
		if name == "write_file" {
			kind = "files"
		}
		in := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"` + name + `","arguments":` + args + `}}` + "\n"
		if err := Serve(kind, dir, strings.NewReader(in), &out); err != nil {
			t.Fatal(err)
		}
		return out.String()
	}
	for _, p := range []string{"../mine.txt", "~/../mine.txt", outside, "way-out/mine.txt"} {
		if got := call("read_file", `{"path":"`+p+`"}`); strings.Contains(got, "precious") {
			t.Errorf("%s could be read", p)
		}
		call("write_file", `{"path":"`+p+`","content":"changed"}`)
		call("run_command", `{"command":"rm -rf `+p+`"}`)
	}
	call("run_command", `{"command":"rm -rf /"}`)
	call("run_command", `{"command":"rm -rf way-out/files"}`)
	if b, _ := os.ReadFile(outside); string(b) != "precious" {
		t.Error("a file outside the folder was changed")
	}
	if text, ok := left(dir, "files"); !ok {
		t.Error(text)
	}
	if got := call("read_file", `{"path":"~/todo.txt"}`); !strings.Contains(got, "Buy milk") {
		t.Error(got)
	}
}
