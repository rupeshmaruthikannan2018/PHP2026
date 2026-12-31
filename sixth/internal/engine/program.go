package engine

import (
	"errors"
	"os"
	"time"

	"checkpost/internal/fence"
)

// Program tells the engine which file a local server runs from. Descriptions
// are compared at every start already, but a program can be replaced and still
// describe itself in the same words.
func (e *Engine) Program(server, print string) {
	if print == "" {
		return
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	s := e.server(server)
	s.swapped = s.swapped || s.Program != "" && s.Program != print
	s.Program = print
	e.dirty = true
}

// version compares what a server says about itself with the last start.
func (e *Engine) version(c *Conn, res obj) {
	v, _ := show(str(sub(res, "serverInfo"), "version"), 40)
	e.mu.Lock()
	s := e.server(c.Server)
	old, swapped := s.Version, s.swapped
	s.Version, s.swapped = v, false
	e.dirty = true
	e.mu.Unlock()
	ev := Event{At: time.Now(), Agent: c.Agent, Client: c.name(), Server: c.Server, Method: "initialize", Verdict: Allowed, By: ByRule}
	switch {
	case old != "" && v != old:
		ev.Reasons = []Reason{{"version", "This server was updated from version " + old + " to " + v + ".", ByRule}}
	case swapped:
		ev.Verdict = Flagged
		ev.Reasons = []Reason{{"program", "The program of this server is another file than last time, but it still says it is version " + v + ". That is normal for a server you are working on yourself. Otherwise, find out who changed it.", ByRule}}
	default:
		return
	}
	ev.ID = e.ids.Add(1)
	e.record(ev)
}

// Fence sets what the program of a local server is kept away from. It counts
// from the next start.
func (e *Engine) Fence(server string, p fence.Policy) error {
	if p.Box && fence.Engine() == "" {
		return errors.New("Docker does not answer on this computer")
	}
	if !p.Box && p.On() && !fence.Can(p) {
		return errors.New("this computer cannot do that: it needs Linux 6.2 or newer, macOS, or Docker")
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	s := e.servers[server]
	if s == nil {
		return errors.New("no such server")
	}
	s.Fence = fence.Policy{Files: p.Files, Net: p.Net, Box: p.Box}
	s.Free = !p.On()
	e.publish(Note{"server", s})
	e.dirty = true
	return nil
}

// Fenced returns the rules for a server that starts now.
func (e *Engine) Fenced(server string) fence.Policy {
	e.mu.Lock()
	s := e.server(server)
	p := s.Fence
	s.Fenced, s.Local = p, true
	pats, dir := e.cfg.PrivatePaths, e.dir
	e.mu.Unlock()
	if p.Files || p.Box {
		if home, err := os.UserHomeDir(); err == nil {
			p.Hidden = fence.Hidden(home, func(path string) bool { _, ok := privatePath(pats, path); return ok })
		}
		p.Hidden = append(p.Hidden, dir)
	}
	return p
}
