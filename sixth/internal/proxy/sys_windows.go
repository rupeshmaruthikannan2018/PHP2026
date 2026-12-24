package proxy

import (
	"os"
	"os/exec"
	"syscall"
)

var stopSignals = []os.Signal{os.Interrupt}

// Detach lets a process outlive the one that started it, without a console.
func Detach(c *exec.Cmd) {
	const detached, newGroup = 0x00000008, 0x00000200
	c.SysProcAttr = &syscall.SysProcAttr{CreationFlags: detached | newGroup, HideWindow: true}
}
