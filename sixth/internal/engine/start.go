package engine

import (
	"context"
	"fmt"
	"slices"
	"strings"
	"time"

	"checkpost/internal/supply"
)

// Start decides whether a server may start, from what is known about its
// package. A package known to be harmful never starts. A yes for anything else
// holds for this version.
func (e *Engine) Start(ctx context.Context, agent, client, server string, s supply.State) (bool, string) {
	if !s.Known() {
		return true, ""
	}
	e.mu.Lock()
	sv := e.server(server)
	is := s.Name
	if s.Version != "" {
		is += " " + s.Version
	}
	old, fine := sv.Package, slices.Contains(sv.Cleared, is)
	on := e.cfg.CheckPackages
	e.mu.Unlock()
	if !on {
		return true, ""
	}
	ev := Event{At: time.Now(), Agent: agent, Client: client, Server: server, Method: "start", Verdict: Allowed, By: ByRule,
		Args: []Field{{Name: "package", Value: is}}, Digest: digest("start", server, is)}
	add := func(name string, t time.Time) {
		if !t.IsZero() {
			ev.Args = append(ev.Args, Field{Name: name, Value: t.Format("2 Jan 2006") + ", " + ago(t)})
		}
	}
	add("this version", s.Out)
	add("first version", s.First)
	why := func(code, text string) { ev.Reasons = append(ev.Reasons, Reason{code, text, ByRule}) }
	end := func(verdict, by string) {
		ev.Verdict, ev.By, ev.ID = verdict, by, e.ids.Add(1)
		e.record(ev)
	}
	started := func() {
		e.mu.Lock()
		sv.Package, sv.Registry = is, s.Kind
		if s.Sum != "" {
			if sv.Digests == nil || len(sv.Digests) > 200 {
				sv.Digests = map[string]string{}
			}
			sv.Digests[is] = s.Sum
		}
		e.dirty = true
		e.publish(Note{"server", sv})
		e.mu.Unlock()
	}
	e.mu.Lock()
	first, ran := sv.Digests[is], sv.Unchecked
	sv.Unchecked = s.Unknown
	e.dirty = true
	e.mu.Unlock()
	if s.Harmful != "" {
		t := s.Harmful + " is listed as harmful software by the registry it comes from."
		if s.Harmful != s.Name {
			t = "It brings along " + s.Harmful + ", which is listed as harmful software by the registry it comes from."
		}
		why("malware", t+" Take this server out of your app. If it has run before, change the keys this computer holds.")
		end(Blocked, ByRule)
		e.mu.Lock()
		tell := e.notify
		e.mu.Unlock()
		if tell != nil {
			go tell(Card{Event: ev, Kind: "alarm"})
		}
		return false, "its package is listed as harmful software"
	}
	switch {
	case s.Gone:
		why("taken_down", "The registry does not have it, or not any more. Harmful packages are taken down that way. It is also normal for a package of your own.")
	case len(s.Holes) > 0 && s.Holes[0].Grave:
		h, _ := show(s.Holes[0].Title, 160)
		t := "This version has a hole that is rated critical: " + h + "."
		if s.Holes[0].Fixed != "" {
			t += " It is closed in version " + s.Holes[0].Fixed + "."
		}
		why("hole", t)
	}
	if s.Young {
		if e.Config().PackageDays > 0 && time.Since(s.First) < time.Duration(e.Config().PackageDays)*24*time.Hour {
			why("young", "The whole package is new. Harmful packages are mostly found and removed in their first days.")
		} else {
			why("young", fmt.Sprintf("This version is newer than the %d days that new versions wait. When an honest package is taken over, that is mostly noticed in the first days.", e.Config().PackageDays))
		}
	}
	if supply.Swapped(first, s.Sum) {
		fine = false
		why("swapped", "The registry now has other files under this same version than the first time. A version is not supposed to change.")
	}
	if s.Unknown != "" && !strings.HasPrefix(old, s.Name) && !slices.ContainsFunc(sv.Cleared, func(c string) bool { return strings.HasPrefix(c+" ", s.Name+" ") }) {
		fine = false
		why("unknown", "Nobody could tell whether it is safe: "+s.Unknown+". It has never been checked here before.")
	}
	if len(ev.Reasons) == 0 || fine {
		ev.Reasons = nil
		if s.Unknown != "" { // it ran before; say that nobody looked this time
			if ran != s.Unknown {
				why("unchecked", "It started without a check: "+s.Unknown+".")
				end(Flagged, ByRule)
			}
			return true, ""
		}
		started()
		if old != "" && old != is {
			why("version", "Its package was "+old+" the last time.")
			end(Allowed, ByRule)
		}
		return true, ""
	}
	if !e.usePass(ev.Digest, client) {
		ev.ID = e.ids.Add(1)
		c := Card{Event: ev, Kind: "start", Hard: true}
		ans, by := e.ask(ctx, &c)
		if ans != "allow" {
			ev.Verdict, ev.By = Blocked, by
			e.record(ev)
			if by == ByPerson {
				return false, "you did not allow its package to start"
			}
			return false, "its package needs your answer in Checkpost first"
		}
	}
	ev.Verdict, ev.By = Allowed, ByPerson
	e.record(ev)
	e.mu.Lock()
	sv.Cleared = append(sv.Cleared[max(0, len(sv.Cleared)-49):], is)
	e.mu.Unlock()
	started()
	return true, ""
}
