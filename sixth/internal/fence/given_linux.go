package fence

import (
	"fmt"
	"os"
	"slices"
	"strings"
)

// given lists the values of variables that this process has and its parent has
// not: those that the app's settings name for this server.
func given() (out []string) {
	b, err := os.ReadFile(fmt.Sprintf("/proc/%d/environ", os.Getppid()))
	if err != nil {
		return nil
	}
	old := strings.Split(string(b), "\x00")
	for _, x := range os.Environ() {
		k, v, _ := strings.Cut(x, "=")
		if k != "PWD" && k != "OLDPWD" && k != "_" && k != "PATH" && k != "HOME" && !slices.Contains(old, x) {
			out = append(out, v)
		}
	}
	return
}
