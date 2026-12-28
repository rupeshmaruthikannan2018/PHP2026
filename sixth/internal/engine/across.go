package engine

import (
	"strings"

	"checkpost/internal/lineage"
	"checkpost/internal/model"
)

// places keeps the short arguments of a call: they say where its answer is from.
func places(args []Field) map[string]string {
	m := map[string]string{}
	for _, a := range args {
		if a.Value != "" && len(a.Value) <= 120 && !strings.Contains(a.Value, "\n") {
			m[a.Name] = a.Value
		}
	}
	return m
}

// across finds a copy from one place to another on the same server, such as
// from a private repository to a public one. Both calls name their place in the
// same argument. It is expected if the user's request mentions the first place.
func across(tr lineage.Trace, c *Conn, all []leaf, goal string) (from, to string) {
	for _, x := range tr.From {
		if x.Server != c.Server || x.Chars < 40 || x.Session != c.Agent {
			continue
		}
		for _, l := range all {
			old := x.Args[l.at]
			if old == "" || strings.EqualFold(old, l.val) || len(l.val) > 120 || mentions(goal, old, l.val) {
				continue
			}
			a, _ := show(old, 80)
			b, _ := show(l.val, 80)
			return a, b
		}
	}
	return "", ""
}

// mentions is true if the request has every word that tells place from other.
func mentions(goal, place, other string) bool {
	has := map[string]bool{}
	for _, w := range strings.Fields(model.Plain(other)) {
		has[w] = true
	}
	g, any := " "+model.Plain(goal)+" ", false
	for _, w := range strings.Fields(model.Plain(place)) {
		if has[w] {
			continue
		}
		if !strings.Contains(g, " "+w) {
			return false
		}
		any = true
	}
	return any
}
