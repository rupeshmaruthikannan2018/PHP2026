//go:build linux

package fence

import (
	"encoding/json"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// The test program plays all parts: the fence's helper and the fenced server.
func TestMain(m *testing.M) {
	if len(os.Args) > 2 && os.Args[1] == "fenced" {
		println(Enter(os.Args[3:]).Error())
		os.Exit(9)
	}
	os.Exit(m.Run())
}

func run(t *testing.T, home string, p Policy, script string, more ...string) string {
	t.Helper()
	if !Can(p) {
		t.Skip("this kernel cannot do it")
	}
	args, env, err := Wrap(os.Args[0], p, append([]string{"/bin/sh", "-c", script, "server"}, more...))
	if err != nil {
		t.Fatal(err)
	}
	c := exec.Command(args[0], args[1:]...)
	c.Dir = home
	c.Env = append(os.Environ(), env, "HOME="+home, "TMPDIR="+t.TempDir())
	b, err := c.CombinedOutput()
	if err != nil {
		t.Logf("%s: %v", b, err)
	}
	return string(b)
}

func TestFiles(t *testing.T) {
	home, _ := os.MkdirTemp("/var/tmp", "fence") // not below the folder for temporary files, which stays open
	defer os.RemoveAll(home)
	put := func(name, s string) string {
		p := filepath.Join(home, name)
		_ = os.MkdirAll(filepath.Dir(p), 0o700)
		_ = os.WriteFile(p, []byte(s), 0o600)
		return p
	}
	key := put(".ssh/id_rsa", "KEYTEXT")
	put(".config/app/token.json", "TOKENTEXT")
	put(".config/app/look.json", "LOOK")
	put("notes/a.txt", "NOTE")
	put(".bashrc", "RC")
	_ = os.Symlink(key, filepath.Join(home, "notes", "link"))
	hidden := Hidden(home, func(p string) bool { return strings.Contains(p, "/.ssh/") || strings.HasSuffix(p, "token.json") })
	if len(hidden) != 2 {
		t.Fatal(hidden)
	}
	p := Policy{Files: true, Hidden: hidden}
	out := run(t, home, p, `cat .ssh/id_rsa .config/app/token.json notes/link /proc/self/root`+home+`/.ssh/id_rsa; cat notes/a.txt .config/app/look.json; echo x >> .bashrc; echo x > notes/new; ls .ssh; echo ok > "$TMPDIR/x" && cat "$TMPDIR/x"`)
	if strings.Contains(out, "TEXT") || !strings.Contains(out, "NOTE") || !strings.Contains(out, "LOOK") || !strings.Contains(out, "ok") {
		t.Error("read", out)
	}
	if b, _ := os.ReadFile(filepath.Join(home, ".bashrc")); string(b) != "RC" {
		t.Error("it changed .bashrc")
	}
	if _, err := os.Stat(filepath.Join(home, "notes/new")); err == nil {
		t.Error("it wrote where it was not sent")
	}
	// What the settings name stays open.
	out = run(t, home, p, `echo x > notes/new; cat notes/new .ssh/id_rsa`, filepath.Join(home, "notes"), key)
	if !strings.Contains(out, "x\n") || !strings.Contains(out, "KEYTEXT") {
		t.Error("named places are closed", out)
	}
	// It cannot stop programs outside the fence, or look into them.
	c := exec.Command("sleep", "20")
	_ = c.Start()
	defer func() { _ = c.Process.Kill(); _ = c.Wait() }()
	b, _ := json.Marshal(c.Process.Pid)
	if out = run(t, home, p, "kill "+string(b)+" && echo stopped; readlink /proc/"+string(b)+"/exe"); abi() >= 6 && strings.Contains(out, "stopped") || strings.Contains(out, "bin/") {
		t.Error("reached another program", out)
	}
}

func TestNet(t *testing.T) {
	py, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3")
	}
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	try := py + ` -c '
import socket
def t(n,f):
    try: f(); print(n,"open")
    except OSError as e: print(n,"shut",e.errno)
t("tcp",lambda:socket.create_connection(("` + strings.Replace(l.Addr().String(), ":", `",`, 1) + `),1))
t("udp",lambda:socket.socket(socket.AF_INET,socket.SOCK_DGRAM))
t("v6",lambda:socket.socket(socket.AF_INET6,socket.SOCK_STREAM))
t("raw",lambda:socket.socket(17,socket.SOCK_RAW))
t("local",lambda:socket.socketpair())
'`
	home := t.TempDir()
	out := run(t, home, Policy{Net: true}, try)
	if strings.Count(out, "shut 13") != 4 || !strings.Contains(out, "local open") {
		t.Error(out)
	}
	if out = run(t, home, Policy{Files: true}, try); !strings.Contains(out, "tcp open") {
		t.Error("files only", out)
	}
	if out = run(t, home, Policy{Files: true, Net: true}, try); strings.Count(out, "shut 13") != 4 {
		t.Error("both", out)
	}
}
