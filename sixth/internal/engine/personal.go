package engine

import (
	"slices"
	"strings"

	"checkpost/internal/lineage"
	"checkpost/internal/secrets"
)

// Card, account and identity numbers are often needed: to pay, or to fill in a
// form. So they stay readable unless the person wants them hidden, and only a
// number on its way from one place to another is a question.

type seenNumbers struct {
	from map[string]source
	line []string
}

func (n *seenNumbers) add(text string, s source) {
	for _, h := range secrets.Personal(text) {
		k := secrets.Plain(text[h.Start:h.End])
		if _, ok := n.from[k]; ok {
			continue
		}
		if n.from == nil {
			n.from = map[string]source{}
		}
		n.from[k] = s
		if n.line = append(n.line, k); len(n.line) > 5000 {
			delete(n.from, n.line[0])
			n.line = n.line[1:]
		}
	}
}

// moving lists the personal numbers in a call that came from another server or
// a private place, or that go to an address nobody mentioned.
func (n *seenNumbers) moving(values []string, server, goal string, strange bool) (out []string, from source) {
	goal = secrets.Plain(goal)
	for _, v := range values {
		for _, t := range append(lineage.Decodings(v), v) {
			for _, h := range secrets.Personal(t) {
				p := secrets.Plain(t[h.Start:h.End])
				s, read := n.from[p]
				if goal != "" && strings.Contains(goal, p) || !strange && (!read || s.server == server && !s.private) {
					continue
				}
				if name := secrets.Tail(h.Kind, p); !slices.Contains(out, name) {
					out = append(out, name)
				}
				if read {
					from = s
				}
			}
		}
	}
	return
}

// maskPersonal leaves the last four letters, which is enough to recognise it.
func maskPersonal(s string, bank bool) string {
	hits := secrets.Personal(s)
	slices.SortFunc(hits, func(a, b secrets.Hit) int { return b.Start - a.Start })
	for _, h := range hits {
		if bank || h.Kind != "bank account number" {
			s = s[:h.Start] + "[" + secrets.Tail(h.Kind, s[h.Start:h.End]) + "]" + s[h.End:]
		}
	}
	return s
}
