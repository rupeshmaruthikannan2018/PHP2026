package proxy

import (
	"context"
	"errors"
	"net/http"
	"os"
	"time"

	"checkpost/internal/server"
	"checkpost/internal/supply"
)

// settle is how long a launcher gets to fetch what it needs before the second
// look at everything it stored.
var settle = 25 * time.Second

// vet looks at the package the server comes from and asks the background
// process whether it may start. It returns settings for the launcher, and a
// second check for later, when a first start has fetched the other packages.
func (l *link) vet() (env []string, later func() bool, err error) {
	p, ok := supply.Find(l.o.Command)
	if !ok || !l.packages {
		return nil, nil, nil
	}
	home, _ := os.UserHomeDir()
	look := supply.Looker{HTTP: &http.Client{Timeout: 6 * time.Second}, Home: home, Env: os.Environ(), Now: time.Now(), Days: l.days,
		Npm: os.Getenv("CHECKPOST_NPM"), Pypi: os.Getenv("CHECKPOST_PYPI")}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	// Both questions at once: an app waits for its server.
	tree := make(chan string, 1)
	go func() { tree <- look.Tree(ctx, p) }()
	s := look.Look(ctx, p)
	if t := <-tree; t != "" && s.Harmful == "" {
		s.Harmful = t
	}
	ask := func(s supply.State) (bool, string, error) {
		var v struct {
			OK  bool
			Why string
		}
		err := server.Call(l.in, "POST", "/shim/start", map[string]any{"agent": l.agent(), "client": l.o.Client, "server": l.o.Name, "state": s}, &v)
		return v.OK, v.Why, err
	}
	good, why, err := ask(s)
	if err != nil {
		return nil, nil, err
	}
	if !good {
		return nil, nil, errors.New(why)
	}
	s.Allow()
	return s.Env(os.Environ()), func() bool {
		time.Sleep(settle)
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if s.Harmful = look.Tree(ctx, p); s.Harmful == "" {
			return false
		}
		_, _, _ = ask(s)
		return true
	}, nil
}
