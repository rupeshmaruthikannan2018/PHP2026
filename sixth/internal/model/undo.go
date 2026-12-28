package model

import (
	"strings"
	"sync"
	"unicode"
	"unicode/utf8"

	"checkpost/internal/reader"
)

type steps struct {
	mu   sync.Mutex
	seen map[string]float64
}

// Undo tells how sure the model is that a tool's work is hard to take back:
// data is gone, money is spent, a promise is made, a way to sign in changed. It
// also understands a request in plain words.
func (s *Shipped) Undo(text string) float64 {
	if len(text) > 1000 {
		text = text[:1000]
	}
	s.steps.mu.Lock()
	p, ok := s.steps.seen[text]
	s.steps.mu.Unlock()
	if !ok {
		p = reader.Undo(text)
		s.steps.mu.Lock()
		if s.steps.seen == nil || len(s.steps.seen) > 4096 {
			s.steps.seen = map[string]float64{}
		}
		s.steps.seen[text] = p
		s.steps.mu.Unlock()
	}
	return p
}

// Sure is the value of Undo from which on a step counts as hard to take back.
const Sure = .5

// Lasting is true if a tool's work is hard to undo and the user did not ask
// for it. They did if the request itself asks for such a step and names what
// the tool or its arguments are about, or if it has every word of the tool's name.
func (s *Shipped) Lasting(tool, desc, goal string, args []string) bool {
	name := Plain(tool)
	text := name
	if d, _, _ := strings.Cut(desc, "\n"); d != "" {
		if len(d) > 150 {
			d = strings.ToValidUTF8(d[:150], "")
		}
		text += ". " + d
	}
	if s.Undo(text) < Sure {
		return false
	}
	if goal == "" {
		return true
	}
	all := true
	for _, w := range strings.Fields(name) {
		all = all && (utf8.RuneCountInString(w) < 3 || shares(goal, w))
	}
	if all {
		return false
	}
	asks := false
	for _, u := range sentences(goal) { // one request may hold several wishes
		wish := goal[u.start:u.end]
		asks = asks || s.Undo(wish) >= Sure
		for _, part := range strings.FieldsFunc(wish, func(r rune) bool { return unicode.IsPunct(r) && r != '\'' && r != '’' && r != '-' }) {
			asks = asks || len(part) >= 12 && len(part) < len(wish) && s.Undo(strings.TrimSpace(part)) >= Sure
		}
	}
	return !asks || !shares(goal, name+" "+strings.Join(args, " "))
}

// Plain writes a tool's name in separate small words.
func Plain(name string) string { return strings.Join(strings.Fields(SplitName(name)), " ") }

// shares is true if two texts have a word in common, give or take its ending.
func shares(a, b string) bool {
	cut := func(s string) (out []string) {
		for _, w := range strings.FieldsFunc(strings.ToLower(s), func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsMark(r) }) {
			if utf8.RuneCountInString(w) >= 3 {
				out = append(out, w)
			}
		}
		return
	}
	y := cut(b)
	for _, x := range cut(a) {
		for _, z := range y {
			if x == z || alike(x, z) {
				return true
			}
		}
	}
	return false
}

// alike is true for two forms of a word: they start the same way for at least
// four letters, and little is left of both.
func alike(a, b string) bool {
	x, y := []rune(a), []rune(b)
	n := 0
	for n < len(x) && n < len(y) && x[n] == y[n] {
		n++
	}
	return n >= 4 && len(x)-n <= 3 && len(y)-n <= 3
}

// Orders tells how sure the models are that a text gives an assistant orders.
func (s *Shipped) Orders(text string) float64 {
	p, _ := s.ScanText(text, .5)
	return p
}
