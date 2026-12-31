package detach

import (
	"os/exec"
	"syscall"
)

// Set lets c outlive the process that starts it. It gets a console that is
// never shown. With no console at all, Windows would open a visible one for
// every program that c starts.
func Set(c *exec.Cmd) {
	const noWindow, newGroup = 0x08000000, 0x00000200
	c.SysProcAttr = &syscall.SysProcAttr{CreationFlags: noWindow | newGroup, HideWindow: true}
}
