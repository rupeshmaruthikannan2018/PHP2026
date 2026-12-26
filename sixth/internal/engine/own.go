package engine

import (
	"context"
	"encoding/json"
	"strings"

	"checkpost/internal/model"
)

// Built-in tools of an AI app do not speak MCP, but apps can ask a program
// before and after each use. These two functions put such a use through the
// same checks as an MCP call.

// OwnAgent marks agents that are seen through an app's hooks.
const OwnAgent = "hook/"

// ownTools describes built-in tools the way a server would.
var ownTools = map[string]string{
	"Bash": "Run a shell command and return its output", "Monitor": "Run a shell command and return its output",
	"PowerShell": "Run a shell command and return its output",
	"Read":       "Read a file from disk", "Write": "Write a file to disk", "Edit": "Replace text in a file on disk", "MultiEdit": "Replace text in a file on disk",
	"NotebookEdit": "Change a cell of a notebook file on disk", "Glob": "Find files by name", "Grep": "Search the content of files",
	"apply_patch": "Change, add or delete files on disk with a patch",
	"Delete":      "Delete a file from disk",
	"WebFetch":    "Fetch a web page and return its text", "WebSearch": "Search the web and return a list of results",
}

// ownEffect holds what is known about these tools and need not be guessed:
// file tools stay on this computer and web tools leave it.
var ownEffect = map[string]func(*model.Effect){
	"Read": quiet, "Glob": quiet, "Grep": quiet, "Write": local, "Edit": local, "MultiEdit": local, "NotebookEdit": local, "Delete": local, "apply_patch": local,
	"WebFetch": web, "WebSearch": web,
}

func quiet(f *model.Effect) { *f = model.Effect{} }
func local(f *model.Effect) { f.Write, f.Reach = 1, 0 }
func web(f *model.Effect)   { *f = model.Effect{Reach: 1} }

// ConnectOwn opens a connection for the built-in tools of an app.
func (e *Engine) ConnectOwn(session, client, server string) *Conn {
	c := e.Connect(OwnAgent+client+"/"+session, client, server)
	var list []any
	for _, n := range sortedKeys(toObj(ownTools)) {
		list = append(list, obj{"name": n, "description": ownTools[n], "inputSchema": obj{"type": "object"}})
	}
	if server == OwnName(client) {
		e.tools(c, obj{"tools": list})
		e.mu.Lock()
		for n, t := range e.server(server).Tools {
			if f := ownEffect[n]; f != nil {
				f(&t.Effect)
			}
		}
		e.mu.Unlock()
	}
	return c
}

// OwnName is what the dashboard calls an app's built-in tools.
func OwnName(client string) string { return client + " built-in" }

func toObj(m map[string]string) obj {
	o := obj{}
	for k, v := range m {
		o[k] = v
	}
	return o
}

// Speaks tells whether a server's traffic already passes through the guard, so
// that a call to it is not checked twice. Apps rename servers a little.
func (e *Engine) Speaks(server string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	for n, s := range e.servers {
		if !s.Hooked && len(s.Tools) > 0 && plain(n) == plain(server) {
			return true
		}
	}
	return false
}

func plain(s string) string {
	return strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= '0' && r <= '9' {
			return r
		}
		return -1
	}, strings.ToLower(s))
}

// Before checks one use of a built-in tool. no is the reason when it may not
// run. input is set when it must run with other values. asked is true when a
// person has just said yes.
func (e *Engine) Before(ctx context.Context, c *Conn, id, tool string, args json.RawMessage) (no string, input json.RawMessage, asked bool) {
	in, err := decode(args)
	if err != nil {
		return "Checkpost could not read this call.", nil, false
	}
	out := e.FromClient(ctx, c, encode(obj{"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": obj{"name": tool, "arguments": in}}))
	if out.Forward == nil {
		no = "Checkpost did not run this call."
		if r, _ := decode(out.Reply); r != nil {
			if l, _ := sub(r.(obj), "result")["content"].([]any); len(l) > 0 {
				no = str(l[0].(obj), "text")
			}
		}
		return no, nil, false
	}
	c.mu.Lock()
	if p := c.wait[idKey(id)]; p != nil {
		asked = p.ev.By == ByPerson
	}
	c.mu.Unlock()
	m, _ := decode(out.Forward)
	if now := encode(sub(sub(m.(obj), "params"), "arguments")); string(now) != string(encode(in)) {
		input = now
	}
	return "", input, asked
}

// After reads what a built-in tool returned. out is set when keys in it have
// to be hidden, warn when the text tries to give the assistant instructions.
func (e *Engine) After(c *Conn, id string, res json.RawMessage) (out json.RawMessage, warn string) {
	v, err := decode(res)
	if err != nil {
		return nil, ""
	}
	r := e.FromServer(c, encode(obj{"jsonrpc": "2.0", "id": id, "result": obj{"content": []any{}, "own": v}}))
	m, _ := decode(r.Forward)
	if m == nil {
		return nil, ""
	}
	got := sub(m.(obj), "result")
	if l, _ := got["content"].([]any); len(l) > 0 {
		warn = str(l[0].(obj), "text")
	}
	if now := encode(got["own"]); string(now) != string(encode(v)) {
		out = now
	}
	return out, warn
}

// GoalOf stores what the person asked for in one session.
func (e *Engine) GoalOf(c *Conn, text string) {
	e.setGoal(text, func(id string, _ *agent) bool { return id == c.Agent })
}
