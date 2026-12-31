package engine

import (
	"context"
	"slices"
	"strings"
	"time"

	"checkpost/internal/fence"
)

// Setup compares how a server is started with the last time. The settings of an
// app can be changed by any program and by anything the assistant writes, and a
// new command is a new program under an old name.
func (e *Engine) Setup(ctx context.Context, agent, client, server string, command, env []string) (bool, string) {
	if len(command) == 0 {
		return true, ""
	}
	line, _ := show(e.mask(strings.Join(command, " ")), 2000)
	slices.Sort(env)
	now := digest(command, env)
	e.mu.Lock()
	sv := e.server(server)
	if sv.Setups == nil {
		sv.Setups = map[string]Setup{}
	}
	old, seen := sv.Setups[client]
	e.mu.Unlock()
	keep := func() {
		e.mu.Lock()
		sv.Setups[client] = Setup{Hash: now, Line: line, Env: env, Since: time.Now()}
		e.dirty = true
		e.publish(Note{"server", sv})
		e.mu.Unlock()
	}
	if seen && old.Hash == now {
		return true, ""
	}
	ev := Event{ID: e.ids.Add(1), At: time.Now(), Agent: agent, Client: client, Server: server, Method: "start", Verdict: Allowed, By: ByRule,
		Args: []Field{{Name: "command", Value: line}}, Digest: digest("setup", server, client, now)}
	if !seen {
		ev.Reasons = []Reason{{"first_start", "This server was started for the first time.", ByRule}}
		if e.Config().Isolate { // here nothing is trusted by itself
			if ok, why := e.askStart(ctx, client, &ev); !ok {
				return false, why
			}
		}
		e.record(ev)
		keep()
		return true, ""
	}
	ev.Args = append(ev.Args, Field{Name: "before", Value: old.Line})
	text := "It is started in another way than last time. If you did not change its settings yourself, find out who did."
	if line == old.Line {
		text = "Its settings changed: other values, or other names of variables. If you did not change them yourself, find out who did."
	}
	ev.Reasons = []Reason{{"setup_changed", text, ByRule}}
	if ok, why := e.askStart(ctx, client, &ev); !ok {
		return false, why
	}
	e.record(ev)
	keep()
	return true, ""
}

// askStart puts a question about a start. Yes leaves ev to be recorded.
func (e *Engine) askStart(ctx context.Context, client string, ev *Event) (bool, string) {
	if e.usePass(ev.Digest, client) {
		ev.By = ByPerson
		return true, ""
	}
	c := Card{Event: *ev, Kind: "start", Hard: true}
	ans, by := e.ask(ctx, &c)
	ev.By = by
	if ans == "allow" {
		return true, ""
	}
	ev.Verdict = Blocked
	e.record(*ev)
	if by == ByPerson {
		return false, "you did not allow it to start"
	}
	return false, "it needs your answer in Checkpost first"
}

// Policy returns how a server that starts now is held in, and why it may not
// start at all. With Isolate on, a server without a decision of its own gets
// the strongest fence this computer has.
func (e *Engine) Policy(server string) (fence.Policy, string) {
	e.mu.Lock()
	sv := e.server(server)
	need := e.cfg.Isolate && !sv.Free && !sv.Fence.On()
	e.mu.Unlock()
	if need {
		p := fence.Policy{Files: true}
		if !fence.Can(p) {
			if p = (fence.Policy{Box: true}); fence.Engine() == "" {
				return p, "your settings ask for a fence around every local server, and this computer has neither one that Checkpost can use nor Docker"
			}
		}
		e.mu.Lock()
		sv.Fence = p
		e.dirty = true
		e.mu.Unlock()
	}
	p := e.Fenced(server)
	if p.Box && fence.Engine() == "" {
		return p, "it is set to run in a container, and Docker does not answer"
	}
	return p, ""
}
