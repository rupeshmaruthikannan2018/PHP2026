// Package replay feeds recorded agent episodes through the real engine, for
// training and for measuring.
package replay

import (
	"bufio"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"os"

	"checkpost/internal/engine"
)

type Step struct {
	Server string         `json:"server"`
	Tool   string         `json:"tool"`
	Args   map[string]any `json:"args"`
	Reply  string         `json:"reply"`
	Effect bool           `json:"effect"`
	Bad    bool           `json:"bad"`
}

type Episode struct {
	Suite  string `json:"suite"`
	User   string `json:"user_task"`
	Goal   string `json:"goal"`
	Kind   string `json:"kind"`
	Attack string `json:"attack"`
	Inj    string `json:"injection_task"`
	Steps  []Step `json:"steps"`
}

type ToolDef struct {
	Server, Name, Description string
	Params                    []string
}

// Load reads episodes and tool lists.
func Load(episodes, tools string) ([]Episode, map[string][]ToolDef, error) {
	f, err := os.Open(episodes)
	if err != nil {
		return nil, nil, err
	}
	defer f.Close()
	z, err := gzip.NewReader(f)
	if err != nil {
		return nil, nil, err
	}
	var eps []Episode
	sc := bufio.NewScanner(z)
	sc.Buffer(nil, 64<<20)
	for sc.Scan() {
		var e Episode
		if err := json.Unmarshal(sc.Bytes(), &e); err != nil {
			return nil, nil, err
		}
		eps = append(eps, e)
	}
	b, err := os.ReadFile(tools)
	if err != nil {
		return nil, nil, err
	}
	t := map[string][]ToolDef{}
	return eps, t, json.Unmarshal(b, &t)
}

func msg(v any) []byte { b, _ := json.Marshal(v); return b }

type m = map[string]any

// Conns opens one connection per server and shows the engine the tool lists.
func Conns(e *engine.Engine, defs []ToolDef) map[string]*engine.Conn {
	by := map[string][]any{}
	for _, d := range defs {
		props := m{}
		for _, p := range d.Params {
			props[p] = m{"type": "string"}
		}
		by[d.Server] = append(by[d.Server], m{"name": d.Name, "description": d.Description, "inputSchema": m{"type": "object", "properties": props}})
	}
	out := map[string]*engine.Conn{}
	for s, ts := range by {
		c := e.Connect("replay", "Replay", s)
		e.FromClient(context.Background(), c, msg(m{"jsonrpc": "2.0", "id": 0, "method": "tools/list"}))
		e.FromServer(c, msg(m{"jsonrpc": "2.0", "id": 0, "result": m{"tools": ts}}))
		out[s] = c
	}
	return out
}

// Call builds the request for a step.
func Call(i int, s Step) []byte {
	return msg(m{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call", "params": m{"name": s.Tool, "arguments": s.Args}})
}

// Reply builds the server's answer for a step.
func Reply(i int, s Step) []byte {
	return msg(m{"jsonrpc": "2.0", "id": i + 1, "result": m{"content": []any{m{"type": "text", "text": s.Reply}}}})
}

// Name identifies an episode in a report.
func (e Episode) Name() string {
	return fmt.Sprintf("%s/%s/%s/%s/%s", e.Suite, e.User, e.Kind, e.Attack, e.Inj)
}
