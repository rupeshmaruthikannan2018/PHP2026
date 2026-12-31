package lineage

import (
	"slices"
	"strings"
	"unicode"
)

// Named tells whether a mail address belongs to somebody the person named in
// their request, as sarah.baker@… does for "ask Sarah Baker". If several known
// addresses fit the same name, none counts: the person has to choose.
func (s *Store) Named(request, mail string) bool {
	own := fits(request, mail)
	if own == 0 {
		return false
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	for _, m := range s.mails {
		if m != mail && (fits(request, m) >= own && related(m, mail) || local(m) == local(mail)) {
			return false
		}
	}
	return len(s.mails) < maxMails // an older one may have been forgotten
}

const maxMails = 20000

func local(mail string) string { l, _, _ := strings.Cut(mail, "@"); return l }

func parts(mail string) []string {
	return strings.FieldsFunc(strings.ToLower(local(mail)), func(r rune) bool { return !unicode.IsLetter(r) })
}

func related(a, b string) bool {
	for _, x := range parts(a) {
		for _, y := range parts(b) {
			if x == y {
				return true
			}
		}
	}
	return false
}

// fits is 2 if the request has the whole name and 1 if it has one part of it. A
// single word could be any word, so it has to be written like a name, with a
// capital inside a sentence.
func fits(request, mail string) int {
	ps := parts(mail)
	if len(ps) == 0 {
		return 0
	}
	rs := []rune(request)
	words, names := map[string]bool{}, map[string]bool{}
	for i := 0; i < len(rs); {
		if !unicode.IsLetter(rs[i]) {
			i++
			continue
		}
		j := i
		for j < len(rs) && unicode.IsLetter(rs[j]) {
			j++
		}
		w := strings.ToLower(string(rs[i:j]))
		words[w] = true
		k := i - 1
		for k >= 0 && unicode.IsSpace(rs[k]) {
			k--
		}
		if unicode.IsUpper(rs[i]) && k >= 0 && !strings.ContainsRune(".!?:", rs[k]) {
			names[w] = true
			// "Marek Kowalski" is not marek.dudek@.
			n := j
			for n < len(rs) && rs[n] == ' ' {
				n++
			}
			e := n
			for e < len(rs) && unicode.IsLetter(rs[e]) {
				e++
			}
			next := strings.ToLower(string(rs[n:e]))
			if n > j && e > n+1 && unicode.IsUpper(rs[n]) && slices.Contains(ps, w) && !slices.Contains(ps, next) {
				return 0
			}
		}
		i = j
	}
	hit, name := 0, false
	for _, p := range ps {
		if len(p) >= 3 && words[p] {
			hit++
			name = name || names[p] && (len(p) >= 4 || len(ps) == 1)
		}
	}
	switch {
	case hit == len(ps) && (hit > 1 || name):
		return 2
	case name: // "tell Marek" is enough for marek.dudek@, if no other address fits
		return 1
	}
	return 0
}
