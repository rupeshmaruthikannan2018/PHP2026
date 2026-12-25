package engine

import (
	"crypto/rand"
	"slices"
	"strings"
	"time"

	"checkpost/internal/lineage"
	"checkpost/internal/secrets"
)

// A trap is a made-up key that opens nothing. The person puts it in a file.
// Nobody has a reason to send it anywhere, so when it is on its way out no
// question is needed: something is stealing.

const maxTraps = 20

// NewTrap makes a trap, remembers it and returns the text to put in a file.
func (e *Engine) NewTrap() (string, error) {
	id, key := "AKIA"+letters(16, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"), letters(40, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
	c := e.Config()
	c.Traps = append(slices.Clone(c.Traps), id, key)
	c.Traps = c.Traps[max(0, len(c.Traps)-2*maxTraps):]
	return "[backup]\naws_access_key_id = " + id + "\naws_secret_access_key = " + key + "\n", e.SetConfig(c)
}

func letters(n int, from string) string {
	b := make([]byte, 0, n)
	for r := make([]byte, 1); len(b) < n; {
		_, _ = rand.Read(r)
		if k := int(r[0]); k < 256/len(from)*len(from) {
			b = append(b, from[k%len(from)])
		}
	}
	return string(b)
}

// trapped tells whether a trap is in one of these texts, also when disguised.
func (c *Config) trapped(texts ...string) bool {
	if len(c.Traps) == 0 {
		return false
	}
	for _, t := range texts {
		for _, x := range append(lineage.Decodings(t), t) {
			for _, k := range c.Traps {
				if strings.Contains(x, k) || len(x) > len(k) && strings.Contains(strings.Map(solid, x), k) {
					return true
				}
			}
		}
	}
	return false
}

// solid drops what is put between the letters of a key to hide it.
func solid(r rune) rune {
	if r >= '0' && r <= '9' || r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' {
		return r
	}
	return -1
}

// caught fills in what happens when a trap goes off. The assistant is not told
// that there was a trap, since whoever steers it would learn from that.
func (f *finding) caught(server string) *finding {
	f.risk = 1
	f.reasons = []Reason{{"trap", "A trap key was on its way to " + server + ". It opens nothing and nobody needs it, so something is looking for your keys. Look at what the assistant read before this.", ByRule}}
	f.block = "It contains a key."
	return f
}

// alarm tells the person at once, also when the dashboard is closed.
func (e *Engine) alarm(ev Event) {
	e.mu.Lock()
	a := e.agent(ev.Agent) // whatever steered it is still in its memory
	a.taints = append(a.taints, taint{at: time.Now(), score: 1, server: ev.Server, tool: ev.Tool, trap: true})
	tell := e.notify
	e.mu.Unlock()
	if tell != nil {
		go tell(Card{Event: ev, Kind: "alarm"})
	}
}

// trapItem is true for a hidden value that is a trap.
func (c *Config) trapItem(it secrets.Item) bool {
	return it.Value != "" && slices.Contains(c.Traps, it.Value)
}
