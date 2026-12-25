package proxy

import (
	"crypto/sha256"
	"encoding/hex"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// Programs that only start something else. Their own file says nothing about
// the server.
var starters = map[string]bool{"npx": true, "npm": true, "pnpm": true, "yarn": true, "bunx": true, "bun": true, "node": true, "deno": true, "uvx": true, "uv": true, "pipx": true,
	"python": true, "python3": true, "py": true, "docker": true, "podman": true, "sh": true, "bash": true, "zsh": true, "cmd": true, "powershell": true, "pwsh": true, "java": true, "ruby": true, "env": true}

// fingerprint sums up the files a server is started from: the scripts named in
// its command, and the program itself unless it only starts something else.
// Modules that a script loads are not covered.
func fingerprint(command []string) string {
	h := sha256.New()
	n := 0
	add := func(p string) {
		st, err := os.Stat(p)
		if err != nil || !st.Mode().IsRegular() || st.Size() > 300<<20 {
			return
		}
		f, err := os.Open(p)
		if err != nil {
			return
		}
		defer f.Close()
		if _, err := io.Copy(h, f); err == nil {
			n++
		}
	}
	base := strings.ToLower(strings.TrimSuffix(filepath.Base(command[0]), ".exe"))
	base = strings.TrimSuffix(base, ".cmd")
	if p, err := exec.LookPath(command[0]); err == nil && !starters[base] && !strings.HasPrefix(base, "python3.") {
		add(p)
	}
	for _, a := range command[1:] {
		switch strings.ToLower(filepath.Ext(a)) { // other files, such as a database, are data
		case ".js", ".mjs", ".cjs", ".ts", ".py", ".pyz", ".jar", ".rb", ".sh", ".ps1", ".exe", ".wasm", ".mcpb":
			add(a)
		}
	}
	if n == 0 {
		return ""
	}
	return hex.EncodeToString(h.Sum(nil)[:16])
}
