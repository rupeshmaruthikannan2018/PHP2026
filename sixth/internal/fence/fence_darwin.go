package fence

import (
	"os"
	"strconv"
	"strings"
	"syscall"
)

const tool = "/usr/bin/sandbox-exec"

// Can tells whether this system can keep to a policy.
func Can(Policy) bool { _, err := os.Stat(tool); return err == nil }

func enter(p Policy, command []string) error {
	return syscall.Exec(tool, append([]string{tool, "-p", profile(p, command), "--"}, command...), os.Environ())
}

// profile writes the rules in the language of macOS. The last rule that fits counts.
func profile(p Policy, command []string) string {
	var b strings.Builder
	b.WriteString("(version 1)(allow default)")
	if p.Files {
		write, hidden := places(p, command)
		b.WriteString("(deny file-write*)")
		for _, w := range write {
			b.WriteString("(allow file-write* (subpath " + strconv.Quote(real(w)) + "))")
		}
		for _, h := range hidden {
			b.WriteString("(deny file-read* file-write* (subpath " + strconv.Quote(h) + "))")
		}
	}
	if p.Net {
		b.WriteString("(deny network*)")
	}
	return b.String()
}
