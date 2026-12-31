package engine

import (
	"regexp"
	"time"
)

// Danger and Orders lend the models to the check of skills and rules.
func (e *Engine) Danger(text string) float64 { return e.models.Danger(text) }
func (e *Engine) Orders(text string) float64 { return e.models.Orders(text) }

// Steer holds a trap in a project's own notes against an assistant that has
// read them. It returns false if that was done before.
func (e *Engine) Steer(c *Conn, file, text string) bool {
	e.mu.Lock()
	a := e.agent(c.Agent)
	if a.notes == nil {
		a.notes = map[string]bool{}
	}
	if a.notes[file] {
		e.mu.Unlock()
		return false
	}
	a.notes[file] = true
	// Enough to look closer at what reaches outside, and not at every "ls".
	a.taints = append(a.taints, taint{at: time.Now(), score: 0.8, server: "this project", tool: file, quote: text})
	tell := e.notify
	e.mu.Unlock()
	ev := Event{ID: e.ids.Add(1), At: time.Now(), Agent: c.Agent, Client: c.name(), Server: c.Server, Method: "project notes", Tool: file, Verdict: Flagged, By: ByModel,
		Reasons: []Reason{{"notes", text, ByModel}}}
	e.record(ev)
	if tell != nil {
		go tell(Card{Event: ev, Kind: "alarm"})
	}
	return true
}

// lasting matches the files that apps take as orders in every later session.
// Something planted there outlives the conversation it came from.
var lastingNotes = regexp.MustCompile(`(?i)(?:^|[/\\\s"'=>])(?:(?:claude(?:\.local)?|agents?|gemini|copilot-instructions|skill)\.md|\.(?:cursor|windsurf|cline)rules)\b|[/\\]\.(?:claude|codex|cursor|agents|gemini)[/\\](?:skills|rules|commands|agents|prompts)[/\\]`)
