package proxy

import (
	"os"
	"os/exec"
	"strconv"
)

var stopSignals = []os.Signal{os.Interrupt}

func group(*exec.Cmd) {}

// end stops a launcher and the server that it started.
func end(c *exec.Cmd) {
	_ = exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(c.Process.Pid)).Run()
	_ = c.Process.Kill()
}
