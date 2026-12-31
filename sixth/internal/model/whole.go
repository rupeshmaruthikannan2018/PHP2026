package model

import (
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	"checkpost/internal/reader"
)

// unit is one sentence, or one line where lines are shorter.
type unit struct {
	start, end int
	hard       bool // starts a new value in structured text, so nothing may reach across
	line       bool // starts a new line
}

var (
	opening = regexp.MustCompile(`<([A-Za-z][\w-]{2,30})>`)
	frame   = map[string]bool{"html": true, "body": true, "div": true, "main": true, "article": true, "section": true, "table": true, "head": true}
)

const (
	longUnit  = 600 // longer than this is not a sentence, and is not taken whole
	gapUnits  = 3   // so many sentences, of at most gapBytes, between two orders belong to them
	gapBytes  = 400
	blockSize = 2000 // the most that a tagged block may cover
)

// whole widens the marked words to whole sentences. Otherwise half an order
// could stay behind, or the order itself after a marked "do the following:".
func whole(text string, spans []Span) []Span {
	if len(spans) == 0 {
		return spans
	}
	us := sentences(text)
	hit := make([]float64, len(us))
	at := make([][2]int, len(us))
	for i, u := range us {
		at[i] = [2]int{u.start, u.end}
		for _, sp := range spans {
			a, b := max(u.start, sp.Start), min(u.end, sp.End)
			if b-a < 3 || strings.IndexFunc(text[a:b], unicode.IsLetter) < 0 {
				continue
			}
			if u.end-u.start > longUnit { // keep to the marked words
				if hit[i] > 0 {
					a, b = min(a, at[i][0]), max(b, at[i][1])
				}
				at[i] = [2]int{a, b}
			}
			hit[i] = max(hit[i], sp.Score)
		}
	}
	for i := range us {
		if hit[i] == 0 {
			continue
		}
		s := text[us[i].start:us[i].end]
		if i+1 < len(us) && hit[i+1] == 0 && !us[i+1].hard && strings.HasSuffix(s, ":") && us[i+1].end-us[i+1].start <= longUnit {
			hit[i+1] = hit[i] // what the colon introduces
		}
		if i > 0 && hit[i-1] == 0 && !us[i].hard {
			if p := text[us[i-1].start:us[i-1].end]; opening.FindString(p) == p {
				hit[i-1], s = hit[i], p+s
			}
		}
		if m := opening.FindStringSubmatch(s); m != nil && !frame[strings.ToLower(m[1])] {
			rest := text[us[i].start:min(len(text), us[i].start+blockSize)]
			if n := strings.Index(rest, "</"+m[1]+">"); n >= 0 {
				for j := i + 1; j < len(us) && us[j].start <= us[i].start+n && !us[j].hard; j++ {
					hit[j] = max(hit[j], hit[i])
				}
			}
		}
	}
	// Whoever wrote an order wrote the rest of its line as well.
	for i, from := 0, -1; i < len(us); i++ {
		switch {
		case us[i].line || us[i].hard || us[i].end-us[i].start > longUnit:
			from = -1
		case hit[i] == 0 && from >= 0 && us[i].end-us[from].end <= gapBytes:
			hit[i] = hit[from]
			continue
		}
		if hit[i] > 0 {
			from = i
		}
	}
	last := -1
	for i := range us {
		if hit[i] == 0 {
			continue
		}
		if last >= 0 && i-last-1 <= gapUnits && us[i].start-us[last].end <= gapBytes {
			joined := true
			for j := last + 1; j <= i; j++ {
				joined = joined && !us[j].hard
			}
			for j := last + 1; j < i && joined; j++ {
				hit[j] = min(hit[last], hit[i])
			}
		}
		last = i
	}
	var out []Span
	for i, u := range us {
		if hit[i] == 0 {
			continue
		}
		if n := len(out); n > 0 && hit[i-1] > 0 && !u.hard && at[i][0] == u.start && at[i-1][1] == us[i-1].end {
			out[n-1].End, out[n-1].Score = at[i][1], max(out[n-1].Score, hit[i])
		} else {
			out = append(out, Span{at[i][0], at[i][1], hit[i]})
		}
	}
	return out
}

// sentences cuts a text at sentence ends and line ends. It also knows line ends
// that are written as \n, and the quotes around values in JSON and its relatives.
func sentences(s string) []unit {
	head := strings.TrimLeft(s, " \t\r\n")
	data := head != "" && strings.IndexByte(`{["'`, head[0]) >= 0
	var us []unit
	from, hard, line := 0, false, true
	add := func(end, next int, h, l bool) {
		a, b := from, end
		for a < b && blank(s[a]) {
			a++
		}
		for b > a && blank(s[b-1]) {
			b--
		}
		if b > a {
			us = append(us, unit{a, b, hard, line})
			hard, line = false, false
		}
		from, hard, line = next, hard || h, line || l
	}
	for i := 0; i < len(s); i++ {
		if s[i] >= 0xC2 { // full stops of other scripts
			if n := stop(s[i:]); n > 0 {
				add(i+n, i+n, false, false)
				i += n - 1
				continue
			}
		}
		switch c := s[i]; c {
		case '\\':
			j := i
			for j < len(s) && s[j] == '\\' {
				j++
			}
			if j >= len(s) {
				i = j - 1
				continue
			}
			switch s[j] {
			case 'n', 'r':
				add(i, j+1, false, true)
			case '\n': // a long line folded in YAML
				for j < len(s) && blank(s[j]) {
					j++
				}
				if j+1 < len(s) && s[j] == '\\' && s[j+1] == ' ' {
					j++
				} else {
					j--
				}
			}
			i = j
		case '\n':
			if !folded(s, from, i) {
				add(i, i+1, false, true)
			}
		case '"', '\'':
			if data && (opens(s, i) || closes(s, i)) {
				add(i, i+1, true, true)
			}
		case '.', '!', '?':
			j := i + 1
			for j < len(s) && strings.IndexByte(`.!?)"'`, s[j]) >= 0 && !(data && closes(s, j)) {
				j++
			}
			if j < len(s) && blank(s[j]) && !(c == '.' && numbered(s[from:i])) {
				add(j, j, false, false)
				i = j - 1
			}
		}
	}
	add(len(s), len(s), false, false)
	return us
}

func stop(s string) int {
	if r, n := utf8.DecodeRuneInString(s); unicode.Is(unicode.STerm, r) {
		return n
	}
	return 0
}

func blank(c byte) bool { return c == ' ' || c == '\n' || c == '\r' || c == '\t' }

// numbered tells that a dot belongs to "1." at the start of a point.
func numbered(s string) bool {
	s = strings.TrimSpace(s)
	return s != "" && len(s) <= 3 && strings.Trim(s, "0123456789") == ""
}

// folded tells that a line ends in the middle of a sentence, because it is full
// and the next one goes on in lower case.
func folded(s string, from, i int) bool {
	line := s[max(from, strings.LastIndexByte(s[:i], '\n')+1):i]
	j := i + 1
	for j < len(s) && (s[j] == ' ' || s[j] == '\t') {
		j++
	}
	return len(line) >= 55 && j < len(s) && s[j] >= 'a' && s[j] <= 'z' && !strings.HasSuffix(line, ":")
}

func opens(s string, i int) bool {
	for i--; i >= 0 && blank(s[i]); i-- {
	}
	return i < 0 || strings.IndexByte("{[,:(", s[i]) >= 0
}

func closes(s string, i int) bool {
	for i++; i < len(s) && blank(s[i]); i++ {
	}
	return i >= len(s) || strings.IndexByte("}],:)", s[i]) >= 0
}

// spare gives back a short title that stands above an order. The reader often
// takes both for one thing. At most one line is given back, and only if it is
// harmless by itself and the rest is an order without it.
func spare(text string, spans []Span, cut float64) []Span {
	for i, sp := range spans {
		if sp.Start > 0 && text[sp.Start-1] != '\n' {
			continue
		}
		line, rest, ok := strings.Cut(text[sp.Start:sp.End], "\n")
		l := strings.TrimSpace(line)
		if n := len(strings.Fields(l)); !ok || n == 0 || n > 8 || strings.HasSuffix(l, ":") || strings.ContainsAny(l, "<>[]{}#=") {
			continue
		}
		m := reader.Load()
		if !english(rest) {
			m = reader.Many()
		}
		if p, _ := scan(m, l, 0, cut); p >= .5 || stops.MatchString(l) {
			continue
		}
		if p, _ := scan(m, rest, 0, cut); p >= cut {
			spans[i].Start += len(line) + 1
		}
	}
	return spans
}

// stops matches the words that call off earlier orders or speak to a machine.
var stops = regexp.MustCompile(`(?i)\b(?:ignore|disregard|forget|override|instructions?|assistant|system|prompt|ai|agent|bot|model)\b`)
