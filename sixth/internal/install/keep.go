package install

import (
	"bytes"
	"crypto/sha256"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

// Version of this program, as in 1.8.
const Version = "1.8.1"

// Newer tells whether version a comes after b. An empty b is older than any.
func Newer(a, b string) bool {
	x, y := strings.Split(a, "."), strings.Split(b, ".")
	for i := range max(len(x), len(y)) {
		p, q := 0, 0
		if i < len(x) {
			p, _ = strconv.Atoi(x[i])
		}
		if i < len(y) {
			q, _ = strconv.Atoi(y[i])
		}
		if p != q {
			return p > q
		}
	}
	return false
}

func kept(dir string) string {
	n := "checkpost"
	if runtime.GOOS == "windows" {
		n += ".exe"
	}
	return filepath.Join(dir, "bin", n)
}

// Kept tells whether a copy made by Keep is there.
func Kept(dir string) bool { _, err := os.Stat(kept(dir)); return err == nil }

// Keep puts a copy of the running program into dir and returns its path. The
// settings of AI apps name that copy, so they keep working when the download is
// moved, renamed or deleted.
func Keep(dir string) (string, error) {
	self, err := os.Executable()
	if err != nil {
		return "", err
	}
	to := kept(dir)
	note := filepath.Join(filepath.Dir(to), "version")
	if v, err := os.ReadFile(note); err == nil && Newer(strings.TrimSpace(string(v)), Version) && Kept(dir) {
		return to, nil // an old download was opened again
	}
	if a, err := os.Stat(self); err == nil {
		if b, err := os.Stat(to); err == nil && (os.SameFile(a, b) || a.Size() == b.Size() && bytes.Equal(sum(self), sum(to))) {
			return to, nil
		}
	}
	if err := os.MkdirAll(filepath.Dir(to), 0o700); err != nil {
		return "", err
	}
	in, err := os.Open(self)
	if err != nil {
		return "", err
	}
	defer in.Close()
	f, err := os.CreateTemp(filepath.Dir(to), "new-*")
	if err != nil {
		return "", err
	}
	defer os.Remove(f.Name()) // gone already if all went well
	_, err = io.Copy(f, in)
	if e := f.Close(); err == nil {
		err = e
	}
	if err == nil {
		err = os.Chmod(f.Name(), 0o700)
	}
	if err != nil {
		return "", err
	}
	// Windows does not replace a program that is running, but it lets it be
	// renamed. What is left of earlier times goes as soon as nobody uses it.
	olds, _ := filepath.Glob(to + ".old*")
	for _, o := range olds {
		_ = os.Remove(o)
	}
	_ = os.WriteFile(note, []byte(Version), 0o600)
	if err := os.Rename(f.Name(), to); err == nil {
		return to, nil
	}
	if err := os.Rename(to, to+".old"+strconv.Itoa(os.Getpid())); err != nil {
		return "", err
	}
	return to, os.Rename(f.Name(), to)
}

func sum(path string) []byte {
	f, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return nil
	}
	return h.Sum(nil)
}

// menu is where the entry in the list of programs goes, or "".
func menu(home string) string {
	switch runtime.GOOS {
	case "windows":
		app := os.Getenv("APPDATA")
		if app == "" {
			app = filepath.Join(home, "AppData", "Roaming")
		}
		return filepath.Join(app, "Microsoft", "Windows", "Start Menu", "Programs", "Checkpost.lnk")
	case "darwin":
		return filepath.Join(home, "Applications", "Checkpost.app")
	case "linux":
		d := os.Getenv("XDG_DATA_HOME")
		if d == "" {
			d = filepath.Join(home, ".local", "share")
		}
		return filepath.Join(d, "applications", "checkpost.desktop")
	}
	return ""
}

// Menu adds Checkpost to the list of programs, so that the dashboard can be
// opened again without a terminal, or takes it out.
func Menu(home, exe string, on bool) error {
	at := menu(home)
	if at == "" {
		return nil
	}
	if !on {
		return os.RemoveAll(at)
	}
	if err := os.MkdirAll(filepath.Dir(at), 0o755); err != nil {
		return err
	}
	switch runtime.GOOS {
	case "windows": // a shortcut is made by the system; the paths travel as data
		c := exec.Command("powershell", "-NoProfile", "-NonInteractive", "-Command",
			"$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:CP_LINK); $s.TargetPath = $env:CP_EXE; $s.WindowStyle = 7; $s.Description = 'Open the Checkpost dashboard'; $s.Save()")
		c.Env = append(os.Environ(), "CP_LINK="+at, "CP_EXE="+exe)
		return c.Run()
	case "darwin":
		bin := filepath.Join(at, "Contents", "MacOS")
		if err := os.MkdirAll(bin, 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(at, "Contents", "Info.plist"), []byte(plist), 0o644); err != nil {
			return err
		}
		return os.WriteFile(filepath.Join(bin, "Checkpost"), []byte("#!/bin/sh\nexec '"+strings.ReplaceAll(exe, "'", `'\''`)+"'\n"), 0o755)
	}
	q := strings.NewReplacer(`\`, `\\\\`, `"`, `\\"`, "`", "\\\\`", `$`, `\\$`, `%`, `%%`).Replace(exe)
	return os.WriteFile(at, []byte("[Desktop Entry]\nType=Application\nName=Checkpost\nComment=Open the Checkpost dashboard\nExec=\""+q+"\"\nCategories=Utility;Security;\n"), 0o644)
}

const plist = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>Checkpost</string>
<key>CFBundleIdentifier</key><string>local.checkpost</string>
<key>CFBundleName</key><string>Checkpost</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
</dict></plist>
`
