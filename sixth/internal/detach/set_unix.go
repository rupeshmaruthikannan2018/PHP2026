//go:build !windows

// Package detach starts programs that outlive this one.
package detach

import (
	"os/exec"
	"syscall"
)

// Set lets c outlive the process that starts it.
func Set(c *exec.Cmd) { c.SysProcAttr = &syscall.SysProcAttr{Setsid: true} }
