package engine

import (
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Matching letters cannot follow a text that the assistant retells in its own
// words. The names, amounts and addresses in it usually survive, so those are
// remembered as facts with the place they came from.

type source struct {
	server, tool, resource string
	private                bool
}

type facts struct {
	from map[string][]source
	line []string // oldest first
}

const maxFacts = 4000

var (
	amount = regexp.MustCompile(`[0-9][0-9.,\x{00a0}\x{202f}' ]*[0-9]|[0-9]`)
	digits = regexp.MustCompile(`[0-9]{4,}`)
	mailed = regexp.MustCompile(`[\w.+-]+@[\w-]+(?:\.[\w-]+)+`)
	common = func() map[string]bool {
		m := map[string]bool{}
		for _, w := range strings.Fields(`monday tuesday wednesday thursday friday saturday sunday january february march april june july august
			september october november december english french german spanish european american indian london paris york google microsoft
			apple amazon facebook twitter github windows linux android chrome python javascript internet email http https json true false null
			error warning note please thanks thank dear hello regards best subject date time name title status description from this that
			there here when where what which with your they then these those have will would should could about after before`) {
			m[w] = true
		}
		return m
	}()
)

// factsIn returns the names, larger numbers and mail addresses of a text.
func factsIn(s string) (out []string) {
	if len(s) > 64<<10 {
		s = s[:64<<10]
	}
	seen := map[string]bool{}
	add := func(f string) {
		if !seen[f] {
			seen[f] = true
			out = append(out, f)
		}
	}
	for _, m := range mailed.FindAllString(s, 200) {
		add(strings.ToLower(m))
	}
	for _, at := range amount.FindAllStringIndex(s, 500) {
		if r, _ := utf8.DecodeLastRuneInString(s[:at[0]]); unicode.IsLetter(r) || r == '_' || r == '-' {
			continue // part of a name or an id
		}
		d := strings.Map(func(r rune) rune {
			if r >= '0' && r <= '9' {
				return r
			}
			return -1
		}, s[at[0]:at[1]])
		if unit := scale(s[at[1]:]); unit != "" {
			add(strings.TrimLeft(d, "0") + unit)
		} else if len(d) >= 4 && !(len(d) == 4 && (d[:2] == "19" || d[:2] == "20")) {
			add(d)
		}
	}
	lower := map[string]bool{}
	start := true
	type word struct {
		w     string
		start bool
	}
	var names []word
	for _, f := range strings.Fields(s) {
		w := strings.TrimFunc(f, func(r rune) bool { return !unicode.IsLetter(r) })
		w = strings.TrimSuffix(strings.TrimSuffix(w, "'s"), "’s")
		r, _ := utf8.DecodeRuneInString(w)
		switch l := strings.ToLower(w); {
		case strings.ContainsAny(w, "@/_=<>{}\\:"):
		case unicode.IsLower(r):
			lower[l] = true
		case unicode.IsUpper(r) && utf8.RuneCountInString(w) >= 4 && !common[l]:
			names = append(names, word{l, start})
		}
		start = strings.HasSuffix(f, ".") || strings.HasSuffix(f, "!") || strings.HasSuffix(f, "?") || strings.HasSuffix(f, ":") || f == "-" || f == "*" || strings.HasPrefix(f, "#")
	}
	for _, n := range names {
		if !n.start && !lower[n.w] {
			add(n.w)
		}
	}
	return
}

func scale(after string) string {
	a := strings.ToLower(strings.TrimLeft(after[:min(len(after), 12)], " \u00a0"))
	for _, u := range []string{"million", "billion", "thousand", "crore", "lakh"} {
		if strings.HasPrefix(a, u) {
			return u
		}
	}
	return ""
}

func (f *facts) add(text, server, tool, resource string, private bool) {
	if f.from == nil {
		f.from = map[string][]source{}
	}
	for _, x := range factsIn(text) {
		l, known := f.from[x]
		s := source{server, tool, resource, private}
		if len(l) < 6 && !slices.Contains(l, s) {
			f.from[x] = append(l, s)
		}
		if !known {
			f.line = append(f.line, x)
		}
	}
	for len(f.line) > maxFacts {
		delete(f.from, f.line[0])
		f.line = f.line[1:]
	}
}

// retold finds facts in a call that came from one other server, or from a
// private place, and from nowhere else.
func (f *facts) retold(values []string, server, goal string) (found []string, from source) {
	if len(f.from) == 0 {
		return nil, from
	}
	text := strings.ToLower(strings.Join(values, "\n"))
	said := map[string]bool{}
	for _, x := range factsIn(strings.Join(values, "\n")) {
		said[x] = true
	}
	for _, w := range strings.FieldsFunc(text, func(r rune) bool { return !unicode.IsLetter(r) }) {
		said[w] = true // names may have lost their capital
	}
	for _, d := range digits.FindAllString(text, 500) {
		said[d] = true // in a link they stand between dashes
	}
	goal = strings.ToLower(goal)
	got := map[source][]string{}
	for x := range said {
		l := f.from[x]
		if len(l) == 0 || goal != "" && strings.Contains(goal, x) {
			continue
		}
		open := false
		for _, s := range l {
			open = open || s.server == server && !s.private
		}
		if !open {
			got[l[0]] = append(got[l[0]], x)
		}
	}
	for s, l := range got {
		if len(l) > len(found) || len(l) == len(found) && s.private && !from.private {
			found, from = l, s
		}
	}
	slices.Sort(found)
	return
}
