package server

import (
	"bytes"
	"encoding/json"
	"net/http"
	"strings"
	"time"

	"checkpost/internal/engine"
)

type ownConn struct {
	*engine.Conn
	used time.Time
}

// HookIn is what Claude Code and Cursor send to a hook, as far as it matters here.
type HookIn struct {
	Client  string          `json:"client"`
	Event   string          `json:"hook_event_name"`
	Session string          `json:"session_id"`
	Prompt  string          `json:"prompt"`
	Tool    string          `json:"tool_name"`
	ID      string          `json:"tool_use_id"`
	Input   json.RawMessage `json:"tool_input,omitempty"`
	Output  json.RawMessage `json:"tool_response,omitempty"`
	Error   string          `json:"error"`
	Dir     string          `json:"cwd"`

	Cursor string   `json:"cursor_version,omitempty"`
	Roots  []string `json:"workspace_roots,omitempty"`
	Chat   string   `json:"conversation_id,omitempty"` // Cursor's session
	Text   string   `json:"tool_output,omitempty"`     // Cursor's output, JSON in a string
}

// HookOut is what goes back.
type HookOut struct {
	Event    string          `json:"hookEventName"`
	Decision string          `json:"permissionDecision,omitempty"`
	Why      string          `json:"permissionDecisionReason,omitempty"`
	Input    json.RawMessage `json:"updatedInput,omitempty"`
	Output   json.RawMessage `json:"updatedToolOutput,omitempty"`
	Context  string          `json:"additionalContext,omitempty"`
}

// ownConn finds the connection for one session of an app. Tools of MCP servers
// that do not pass through the guard are checked here too, under their name.
func (s *Server) ownConn(v HookIn) (*engine.Conn, string) {
	server, tool := engine.OwnName(v.Client), v.Tool
	if rest, ok := strings.CutPrefix(v.Tool, "mcp__"); ok {
		if server, tool, ok = strings.Cut(rest, "__"); !ok || s.E.Speaks(server) {
			return nil, ""
		}
	}
	k := v.Client + "\x00" + v.Session + "\x00" + server
	s.mu.Lock()
	defer s.mu.Unlock()
	c := s.own[k]
	if c == nil {
		c = &ownConn{Conn: s.E.ConnectOwn(v.Session, v.Client, server)}
		s.own[k] = c
	}
	c.used = time.Now()
	return c.Conn, tool
}

func (s *Server) hook(w http.ResponseWriter, r *http.Request) {
	var v HookIn
	if !body(w, r, &v) {
		return
	}
	cursor, codex := v.Client == "Cursor", v.Client == "Codex"
	if cursor {
		v.fromCursor()
	}
	out := HookOut{Event: v.Event}
	c, tool := s.ownConn(v)
	if c == nil {
		reply(w, nil)
		return
	}
	c.Fixed = cursor || v.Event == "PostToolUseFailure" // here the assistant gets the text as it is
	warn := s.enter(c, v)
	switch v.Event {
	case "UserPromptSubmit":
		s.E.GoalOf(c, v.Prompt)
		out.Context = warn
	case "PreToolUse":
		no, input, asked := s.E.Before(r.Context(), c, v.ID, tool, v.Input)
		out.Input = input
		switch {
		case no != "":
			out.Decision, out.Why = "deny", no
		case asked:
			out.Decision, out.Why = "allow", "The user approved this in Checkpost."
		}
	case "PostToolUse":
		out.Output, out.Context = s.E.After(c, v.ID, v.Output)
		if codex && out.Output != nil { // the one way to put another text in place of the output
			t := ""
			if json.Unmarshal(out.Output, &t) != nil {
				t = string(out.Output)
			}
			reply(w, map[string]any{"decision": "block", "reason": strings.TrimSpace(t + "\n\n" + out.Context)})
			return
		}
		if out.Context == "" && bytes.Contains(out.Output, []byte("cp_secret_")) { // Claude Code compares an edit with the file before it asks the guard
			out.Context = "[Checkpost] A value starting with cp_secret_ stands for a secret that is kept hidden. It works as the real one in commands and when a whole file is written, but leave it out of old_string when you edit."
		}
	case "PostToolUseFailure": // the text cannot be replaced, but it is remembered
		b, _ := json.Marshal(v.Error)
		_, out.Context = s.E.After(c, v.ID, b)
	}
	if codex && out.Decision == "allow" && out.Input == nil {
		out.Decision, out.Why = "", "" // it knows this only together with other values
	} else if codex && out.Input != nil {
		out.Decision = "allow"
	}
	switch {
	case cursor:
		reply(w, out.forCursor())
	case out.Decision == "" && out.Input == nil && out.Output == nil && out.Context == "":
		reply(w, nil) // the app goes on as usual, with its own questions
	default:
		reply(w, map[string]any{"hookSpecificOutput": out})
	}
}

// fromCursor gives events and tools the names Claude Code uses.
func (v *HookIn) fromCursor() {
	switch v.Event {
	case "beforeSubmitPrompt":
		v.Event = "UserPromptSubmit"
	case "preToolUse", "postToolUse":
		v.Event = "P" + v.Event[1:]
	}
	if v.Chat != "" {
		v.Session = v.Chat
	}
	if v.Tool == "Shell" {
		v.Tool = "Bash"
	}
	if v.Output == nil && v.Text != "" {
		if v.Output = json.RawMessage(v.Text); !json.Valid(v.Output) {
			v.Output, _ = json.Marshal(v.Text)
		}
	}
}

// forCursor writes the answer the way Cursor reads it. Cursor cannot replace
// what its own tools returned, so there a key is only remembered, not hidden.
func (o HookOut) forCursor() map[string]any {
	switch o.Event {
	case "UserPromptSubmit":
		return map[string]any{"continue": true}
	case "PreToolUse":
		m := map[string]any{"permission": "allow"}
		if o.Decision == "deny" {
			m = map[string]any{"permission": "deny", "user_message": o.Why, "agent_message": o.Why}
		} else if o.Input != nil {
			m["updated_input"] = o.Input
		}
		return m
	}
	m := map[string]any{}
	if o.Context != "" && o.Output == nil {
		m["additional_context"] = o.Context
	}
	return m
}
