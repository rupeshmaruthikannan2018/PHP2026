package engine

import (
	"slices"
	"strings"
)

// Summary says on a card what a call means: what it does, where it goes and
// what kind of information it takes along. It names kinds and places, never the
// information itself, so a screenshot of the card gives nothing away.
type Summary struct {
	Does  string   `json:"does"`
	Goes  []string `json:"goes,omitempty"`
	Takes []string `json:"takes,omitempty"`
}

func (f *finding) summary() *Summary {
	s := &Summary{}
	var does []string
	switch e := f.effect; {
	case f.wreck:
		does = append(does, "may destroy data")
	case e.Destroy > .6 && e.Write > .5:
		does = append(does, "changes or deletes something")
	case e.Write > .5:
		does = append(does, "changes something")
	default:
		does = append(does, "only reads")
	}
	if f.effect.Reach > .5 || len(f.dest) > 0 {
		does = append(does, "reaches outside this computer")
	}
	if f.final != "" {
		does = append(does, "is hard to undo")
	}
	s.Does = strings.Join(does, ", ")
	for i, d := range f.dest {
		if i == 3 {
			s.Goes = append(s.Goes, "and more")
			break
		}
		d, _ = show(d, 100)
		s.Goes = append(s.Goes, d)
	}
	add := func(t string) {
		if !slices.Contains(s.Takes, t) && len(s.Takes) < 5 {
			s.Takes = append(s.Takes, t)
		}
	}
	for _, x := range f.leaving {
		add(x.Kind)
	}
	if len(f.numbers) > 0 {
		add("personal numbers")
	}
	for _, x := range f.trace.From {
		if x.Chars < 40 {
			continue
		}
		t := "text from " + x.Server
		if x.Sensitive {
			t = "text from a private place on " + x.Server
		}
		add(t)
	}
	if len(f.facts) > 0 {
		add("names or amounts from " + f.told.server)
	}
	return s
}
