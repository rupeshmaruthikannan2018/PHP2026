package engine

import (
	"path"
	"regexp"
	"slices"
	"strings"

	"checkpost/internal/lineage"
	"checkpost/internal/secrets"
)

// Profile limits what one app may do at all. It can only take away: a call that
// it lets through is checked like every other.
type Profile struct {
	ReadOnly  bool     `json:"read_only,omitempty"`  // nothing is changed or deleted
	NoOutside bool     `json:"no_outside,omitempty"` // nothing goes to the internet or to other people
	Servers   []string `json:"servers,omitempty"`    // only these servers; empty means all
	Folders   []string `json:"folders,omitempty"`    // only files in these folders; empty means all
}

// covers is true if p is at least as strict as old.
func (p Profile) covers(old Profile) bool {
	within := func(now, was []string) bool {
		if len(was) == 0 {
			return true
		}
		return len(now) > 0 && !slices.ContainsFunc(now, func(x string) bool { return !slices.Contains(was, x) })
	}
	return (p.ReadOnly || !old.ReadOnly) && (p.NoOutside || !old.NoOutside) && within(p.Servers, old.Servers) && within(p.Folders, old.Folders)
}

// Full paths, also in the middle of a command line.
var placed = regexp.MustCompile("(?:^|[\\s\"'`=(])((?:~|[A-Za-z]:)?[/\\\\][^\\s\"'`<>|;&)]*|\\.\\.[/\\\\][^\\s\"'`<>|;&)]*)")

// limit says why the app's profile forbids a call, or nothing.
func (p Profile) limit(client, server string, f *finding, looksUp bool, values []string) string {
	who := client
	if who == "" {
		who = "this app"
	}
	switch {
	case len(p.Servers) > 0 && !slices.Contains(p.Servers, server):
		return "The user's limits for " + who + " do not include the server " + server + "."
	case p.ReadOnly && !looksUp && max(f.effect.Write, f.effect.Destroy) > .5:
		return "The user's limits for " + who + " say that it may only read."
	case p.NoOutside && (f.effect.Reach > .5 || slices.ContainsFunc(f.trace.Dests, func(d lineage.DestTrace) bool { return !homely(d.Dest) })):
		return "The user's limits for " + who + " say that nothing may go outside."
	}
	if len(p.Folders) == 0 {
		return ""
	}
	for _, v := range values {
		if len(v) > 4000 { // a text, not an address
			continue
		}
		for _, m := range placed.FindAllStringSubmatch(v, -1) {
			at := secrets.CleanPath(m[1])
			if !slices.ContainsFunc(p.Folders, func(d string) bool {
				d = secrets.CleanPath(d)
				return at == d || d != "" && strings.HasPrefix(at, strings.TrimSuffix(d, "/")+"/")
			}) {
				s, _ := show(path.Clean(at), 120)
				return "The user's limits for " + who + " do not include " + s + "."
			}
		}
	}
	return ""
}
