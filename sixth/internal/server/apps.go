package server

import (
	"fmt"
	"log"
	"maps"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"time"

	"checkpost/internal/install"
)

// App is an AI app found on this computer and its servers.
type App struct {
	Name    string      `json:"name"`
	Path    string      `json:"path"`
	Servers []AppServer `json:"servers"`
	Problem string      `json:"problem,omitempty"`
	Own     bool        `json:"own,omitempty"` // its built-in tools, not its servers
}

type AppServer struct {
	Name    string `json:"name"`
	Guarded bool   `json:"guarded"`
	Note    string `json:"note,omitempty"` // why it cannot be guarded with one tap
}

func (s *Server) targets() []install.Target {
	h, err := os.UserHomeDir()
	if err != nil {
		return nil
	}
	l := install.Targets(h, "")
	// The search can take seconds. Only the first page waits for it; later ones
	// get the last result, and a new search runs behind them.
	s.mu.Lock()
	first, old := s.looked.IsZero(), time.Since(s.looked) > 20*time.Second
	s.mu.Unlock()
	if first {
		s.search(h, l)
	} else if old {
		go s.search(h, l)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return append(l, s.found...)
}

func (s *Server) search(home string, known []install.Target) {
	t := time.Now()
	s.looking.Lock()
	defer s.looking.Unlock()
	s.mu.Lock()
	done := s.looked.After(t) // by somebody else, while this one waited
	s.mu.Unlock()
	if done {
		return
	}
	f := install.Found(home, known)
	s.mu.Lock()
	s.found, s.looked = f, time.Now()
	s.mu.Unlock()
}

// apps lists what could be guarded, without changing anything.
func (s *Server) apps(w http.ResponseWriter, _ *http.Request) {
	out := []App{}
	for _, t := range s.targets() {
		if _, err := os.Stat(t.Path); err != nil {
			continue
		}
		a := App{Name: t.Client, Path: t.Path, Servers: []AppServer{}}
		cs, err := install.Add(t, "checkpost", s.Info.Port, false, true, nil)
		if err != nil {
			a.Problem = err.Error()
		}
		for _, c := range cs {
			x := AppServer{Name: c.Server, Guarded: c.Note == install.Already}
			if !x.Guarded {
				x.Note = c.Note
			}
			a.Servers = append(a.Servers, x)
		}
		out = append(out, a)
	}
	if h, err := os.UserHomeDir(); err == nil {
		for _, t := range install.HookTargets(h) {
			on, err := t.Hooked()
			a := App{Name: t.App, Path: t.Path, Own: true, Servers: []AppServer{{Name: "built-in tools", Guarded: on}}}
			if err != nil {
				a.Problem = err.Error()
			}
			out = append(out, a)
		}
	}
	reply(w, out)
}

// guard puts the guard in front of one app's servers, or takes it out.
func (s *Server) guard(w http.ResponseWriter, r *http.Request) {
	var v struct {
		Path string
		On   bool
	}
	if !body(w, r, &v) {
		return
	}
	var exe string
	h, err := os.UserHomeDir()
	if err == nil && v.On {
		exe, err = install.Keep(s.dir)
	}
	if err != nil {
		done(w, err)
		return
	}
	if v.On {
		if err := install.Menu(h, exe, true); err != nil {
			log.Printf("checkpost: no entry in the list of programs: %v", err)
		}
	}
	{
		for _, t := range install.HookTargets(h) {
			if t.Path == v.Path {
				done(w, t.Set(exe, v.On))
				return
			}
		}
	}
	for _, t := range s.targets() {
		if t.Path != v.Path {
			continue
		}
		if v.On {
			_, err = install.Add(t, exe, s.Info.Port, false, false, s.upstream)
		} else {
			_, err = install.Remove(t, false, s.E.Config().Upstreams)
		}
		done(w, err)
		return
	}
	http.Error(w, "This app was not found.", http.StatusNotFound)
}

var plainName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9 _.-]{0,59}$`)

// upstream remembers the address of a remote server under a name.
func (s *Server) upstream(name, addr string) error {
	u, err := url.Parse(addr)
	if err != nil || u.Host == "" || u.Scheme != "https" && u.Scheme != "http" {
		return fmt.Errorf("the address must start with https:// or http://")
	}
	if !plainName.MatchString(name) {
		return fmt.Errorf("the name may only use letters, digits, spaces, dots, dashes and underscores")
	}
	c := s.E.Config()
	if old := c.Upstreams[name]; old != "" && old != addr {
		return fmt.Errorf("the name %s is already used for %s", name, old)
	}
	m := map[string]string{}
	maps.Copy(m, c.Upstreams)
	m[name] = addr
	c.Upstreams = m
	return s.E.SetConfig(c)
}
