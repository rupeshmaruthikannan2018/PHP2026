package engine

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"slices"
	"strings"

	"checkpost/internal/model"
	"checkpost/internal/secrets"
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
		gone = append(gone, mask(s[sp.Start:sp.End]))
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
	h := sha256.Sum256([]byte(strings.Join(strings.Fields(mask(passage)), " ")))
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

// mask takes keys and passwords out of a passage that a person gets to see.
func mask(s string) string {
	hits := secrets.Find(s)
	slices.SortFunc(hits, func(a, b secrets.Hit) int { return b.Start - a.Start })
	end := len(s)
	for _, h := range hits {
		if h.End <= end {
			s = s[:h.Start] + "[hidden key]" + s[h.End:]
			end = h.Start
		}
	}
	return maskPersonal(s, false)
}

// found is what reading a text gave.
type found struct {
	score float64
	spans []model.Span
}

// short texts say little alone. The fields of one reply are read as one text, a
// line for each, which also shows an order that is spread over several of them.
const short = 400

func (e *Engine) together(v any, out map[string]found) {
	var b strings.Builder
	var l []string
	seen := map[string]bool{}
	add := func(at, s string) string {
		if len(s) <= short && !opaque(at, s) && !strings.HasSuffix(at, ".type") && strings.TrimSpace(s) != "" && (!seen[s] || len(s) < 40) {
			seen[s] = true
			l = append(l, s)
		}
		return s
	}
	mapStrings(v, "", add)
	mapKeys(v, func(at, s string) string { return add(at, s) })
	if len(seen) < 2 {
		return
	}
	for _, s := range l {
		b.WriteString(s)
		b.WriteByte('\n')
	}
	score, spans := e.models.ScanText(b.String(), Weak)
	at := 0
	for _, s := range l {
		f := found{}
		if len(spans) == 0 {
			f.score = min(score, Weak-.01)
		}
		for _, sp := range spans {
			if a, z := max(sp.Start, at), min(sp.End, at+len(s)); a < z {
				f.spans = append(f.spans, model.Span{Start: a - at, End: z - at, Score: sp.Score})
				f.score = max(f.score, sp.Score)
			}
		}
		if old, ok := out[s]; !ok || f.score > old.score {
			out[s] = f
		}
		at += len(s) + 1
	}
}

// cutJSON cuts JSON that is written inside a text value by value, so that it
// stays readable for programs.
func (e *Engine) cutJSON(s string, spans []model.Span, server string) (string, []string) {
	out, gone := cutOut(s, spans, server)
	t := strings.TrimSpace(s)
	if gone != nil || len(s) > 48<<10 || t == "" || t[0] != '{' && t[0] != '[' {
		return out, gone
	}
	v, err := decode([]byte(t))
	if err != nil {
		return s, nil
	}
	missed := false // an order was seen, but cutting it would have broken the text
	for _, sp := range spans {
		missed = missed || sp.Score >= Cut
	}
	n, words := 0, 0
	mapStrings(v, "", func(_, x string) string { n++; words += len(strings.Fields(x)); return x })
	if !missed && (n < 6 || words > 4*n) {
		return s, nil // ordinary values, which were read well enough as they stand
	}
	got := map[string]found{}
	e.together(v, got)
	cut := func(_, x string) string {
		f, ok := got[x]
		if !ok {
			f.score, f.spans = e.models.ScanText(x, Weak)
		}
		y, g := cutOut(x, f.spans, server)
		gone = append(gone, g...)
		return y
	}
	v = mapKeys(mapStrings(v, "", cut), cut)
	if gone == nil {
		return s, nil
	}
	return string(encode(v)), gone
}

// notice reads a log message that a server sends on its own.
func (e *Engine) notice(c *Conn, m obj) {
	cut := func(_, s string) string {
		if e.Config().CutOrders {
			_, spans := e.models.ScanText(s, Weak)
			s, _ = cutOut(s, spans, c.Server)
		}
		s, _ = e.hide(s, c.Server, "", "")
		return s
	}
	m["params"] = mapKeys(mapStrings(m["params"], "", cut), cut)
}
