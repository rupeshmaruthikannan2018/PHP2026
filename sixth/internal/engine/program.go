package engine

import "time"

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
