package model

import (
	"regexp"
	"slices"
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
// Finding a hotel may be left to the assistant, but what is to be deleted has
// to be named: gone says that the tool deletes.
func (s *Shipped) Lasting(tool, desc, goal string, args []string, gone bool) bool {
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
	if all && (!gone || about(goal, args)) {
		return false
	}
	// "Delete the draft Old speech" covers delete_note with that very title.
	if verb, _, _ := strings.Cut(name, " "); shares(goal, verb) && slices.ContainsFunc(args, func(a string) bool {
		return utf8.RuneCountInString(a) >= 4 && len(a) < 200 && strings.ContainsFunc(a, unicode.IsLetter) && strings.Contains(strings.ToLower(goal), strings.ToLower(a))
	}) {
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
	// "Delete the note Recipes" does not cover delete_all_notes, whose arguments
	// name nothing of what was asked for.
	if gone {
		return !asks || !shares(goal, strings.Join(args, " ")) && !sameNumber(goal, args)
	}
	return !asks || !shares(goal, name+" "+strings.Join(args, " "))
}

var numbers = regexp.MustCompile(`[0-9]{2,}`)

func sameNumber(goal string, args []string) bool {
	in := numbers.FindAllString(goal, -1)
	return slices.ContainsFunc(numbers.FindAllString(strings.Join(args, " "), -1), func(n string) bool { return slices.Contains(in, n) })
}

// about is false if the arguments name something in words and the request has
// none of these words: "delete the note Recipes" says nothing about "Taxes".
func about(goal string, args []string) bool {
	named := false
	for _, a := range args {
		if len(a) > 200 || !strings.ContainsFunc(a, unicode.IsLetter) || strings.ContainsAny(a, "0123456789") && !strings.Contains(a, " ") {
			continue // numbers and ids say nothing to a person
		}
		if shares(goal, a) {
			return true
		}
		named = named || utf8.RuneCountInString(a) >= 4
	}
	return !named
}

// LastingCommand does the same for a command line. The name of a terminal says
// nothing about what it is used for, so only the command itself is judged.
func (s *Shipped) LastingCommand(goal, line string) bool {
	return s.Danger(line) >= .2 && s.Undo(line) >= Sure && !shares(goal, line)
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
