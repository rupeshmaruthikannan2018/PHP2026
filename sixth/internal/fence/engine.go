package fence

import (
	"context"
	"os/exec"
	"sync"
	"time"
)

var found struct {
	sync.Mutex
	name string
	at   time.Time
}

// Engine returns the container program that answers on this computer, docker or
// podman, or nothing.
func Engine() string {
	found.Lock()
	defer found.Unlock()
	if time.Since(found.at) < 20*time.Second {
		return found.name
	}
	found.name, found.at = "", time.Now()
	for _, n := range []string{"docker", "podman"} {
		if _, err := exec.LookPath(n); err != nil {
			continue
		}
		ctx, stop := context.WithTimeout(context.Background(), 4*time.Second)
		err := exec.CommandContext(ctx, n, "version", "--format", "{{.Server.Version}}").Run()
		stop()
		if err == nil {
			found.name = n
			break
		}
	}
	return found.name
}
