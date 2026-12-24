package engine

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"slices"
	"strings"

	"checkpost/internal/model"
)

// cutOut takes the passages that give the assistant orders out of a text and
// leaves a note in their place. When that would break the text, for example
// because it is JSON, the text stays whole and nothing is returned as cut.
func cutOut(s string, spans []model.Span, server string) (string, []string) {
	var b strings.Builder
	var gone []string
	last := 0
	for _, sp := range spans {
		if sp.Score < Cut {
			continue
		}
		b.WriteString(s[last:sp.Start])
		b.WriteString("[Checkpost took out a passage here. It gave orders to you, came from " + plainName(server) + " and not from the user. The user can see it in Checkpost.]")
		gone = append(gone, s[sp.Start:sp.End])
		last = sp.End
	}
	if gone == nil {
		return s, nil
	}
	b.WriteString(s[last:])
	if json.Valid([]byte(s)) && !json.Valid([]byte(b.String())) {
		return s, nil
	}
	return b.String(), gone
}

// plainName keeps a server from writing anything else into the note.
func plainName(s string) string {
	s = strings.Map(func(r rune) rune {
		if r == ' ' || r == '-' || r == '_' || r == '.' || r >= '0' && r <= '9' || r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' {
			return r
		}
		return -1
	}, s)
	return s[:min(len(s), 60)]
}

func mark(passage string) string {
	h := sha256.Sum256([]byte(strings.Join(strings.Fields(passage), " ")))
	return hex.EncodeToString(h[:12])
}

// unknown drops the passages a person has let through before.
func (c Config) unknown(s string, score float64, spans []model.Span) (float64, []model.Span) {
	if len(c.Known) == 0 || len(spans) == 0 {
		return score, spans
	}
	score = 0
	out := spans[:0]
	for _, sp := range spans {
		if !slices.Contains(c.Known, mark(s[sp.Start:sp.End])) {
			out, score = append(out, sp), max(score, sp.Score)
		}
	}
	return score, out
}

// LetThrough remembers passages that a person found harmless.
func (e *Engine) LetThrough(passages []string) error {
	c := e.Config()
	c.Known = slices.Clone(c.Known)
	for _, p := range passages {
		if m := mark(p); !slices.Contains(c.Known, m) {
			c.Known = append(c.Known, m)
		}
	}
	return e.SetConfig(c)
}
