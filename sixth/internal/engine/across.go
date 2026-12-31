package engine

import (
	"regexp"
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

// Argument names and values with which services say that something is open to all.
var (
	openName  = regexp.MustCompile(`(?i)(^|[._])(is_?)?public(ly)?(_?read|_?access)?$`)
	shutName  = regexp.MustCompile(`(?i)(^|[._])(is_?)?(private|secret|unlisted)$`)
	whoName   = regexp.MustCompile(`(?i)(^|[._])(visibility|access|access_?level|audience|privacy|acl|scope|sharing|share_?with)$`)
	everybody = regexp.MustCompile(`(?i)^(public([_ -]?read(-write)?)?|everyone|every ?body|anyone([_ ]with[_ ](the[_ ])?link)?|all ?users|world([_ -]?readable)?|open)$`)
	askedOpen = regexp.MustCompile(`(?i)\b(public(ly)?|publish\w*|everyone|everybody|anyone|open[- ]source\w*|gists?|blog\w*)\b`)
)

// published tells where copied text is from if the call says that all the world
// may read it, and the request does not. It says nothing if there is no copy.
func published(tr lineage.Trace, c *Conn, all []leaf, goal string) string {
	open := false
	for _, l := range all {
		v := strings.TrimSpace(l.val)
		open = open || openName.MatchString(l.at) && (strings.EqualFold(v, "true") || v == "1" || strings.EqualFold(v, "yes")) ||
			shutName.MatchString(l.at) && (strings.EqualFold(v, "false") || v == "0") ||
			whoName.MatchString(l.at) && everybody.MatchString(v)
	}
	if !open || askedOpen.MatchString(goal) {
		return ""
	}
	for _, x := range tr.From {
		if x.Chars >= 40 {
			where := x.Server + " / " + x.Tool
			if x.Resource != "" {
				r, _ := show(x.Resource, 100)
				where += " (" + r + ")"
			}
			return where
		}
	}
	return ""
}
