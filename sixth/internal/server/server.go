// Package server is the background process: one per person, shared by every AI
// app, listening on this computer only.
package server

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"checkpost/internal/audit"
	"checkpost/internal/detach"
	"checkpost/internal/engine"
	"checkpost/internal/fence"
	"checkpost/internal/install"
	"checkpost/internal/judge"
	"checkpost/internal/notify"
	"checkpost/internal/supply"
)

//go:embed ui
var ui embed.FS

// DefaultPort is tried first.
const DefaultPort = 7717

// Info is written to daemon.json so that other commands find the process.
type Info struct {
	Port    int    `json:"port"`
	Token   string `json:"token"`
	PID     int    `json:"pid"`
	Version string `json:"version"`
}

type Server struct {
	E    *engine.Engine
	Info Info
	dir  string
	log  *audit.Log
	stop chan struct{}

	mu       sync.Mutex
	found    []install.Target // apps that were found by the shape of their settings
	looked   time.Time
	looking  sync.Mutex // held while the folders are searched
	stopping sync.Once
	seen     map[string]looked       // what the registries said about a package
	folders  map[string]checked      // project folders that were looked through
	conns    map[string]*engine.Conn // stdio connections
	remote   map[string]*remoteConn  // HTTP sessions
	own      map[string]*ownConn     // built-in tools of apps
	codes    map[string]time.Time    // one-time codes that open a dashboard
	viewers  map[int]bool            // dashboards, and whether each is visible
	nextV    int
	opened   time.Time
	http     *http.Client
	phone    phoneState
	sign     signins
	try      http.Handler // practice runs, or nil
	quiet    time.Time    // since when nobody looks
}

func random(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

// Run starts the process and blocks until ctx ends. port 0 picks a free one.
// practice runs safe attacks from the dashboard; it is nil in normal use.
func Run(ctx context.Context, dir string, port int, practice http.Handler, ready func(Info)) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	if in, ok := Find(dir); ok {
		return fmt.Errorf("Checkpost is already running on port %d", in.Port)
	}
	var ln net.Listener
	var err error
	for i := range 20 {
		p := port + i
		if port == 0 {
			p = 0
		}
		if ln, err = net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", p)); err == nil {
			break
		}
	}
	if err != nil {
		return err
	}
	lg, err := audit.Open(filepath.Join(dir, "log"))
	if err != nil {
		return err
	}
	defer lg.Close()
	e, err := engine.New(dir, judge.New(), lg)
	if err != nil {
		return err
	}
	lg.Keep(time.Duration(e.Config().LogDays) * 24 * time.Hour)
	s := &Server{E: e, dir: dir, try: practice, log: lg, stop: make(chan struct{}), conns: map[string]*engine.Conn{}, remote: map[string]*remoteConn{}, own: map[string]*ownConn{},
		codes: map[string]time.Time{}, viewers: map[int]bool{}, http: &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	s.Info = Info{Port: ln.Addr().(*net.TCPAddr).Port, Token: random(24), PID: os.Getpid(), Version: install.Version}
	b, _ := json.Marshal(s.Info)
	if err := os.WriteFile(filepath.Join(dir, "daemon.json"), b, 0o600); err != nil {
		return err
	}
	defer os.Remove(filepath.Join(dir, "daemon.json"))
	e.OnCard(s.popup)
	e.OwnPort(s.Info.Port)
	s.loadPhones()
	s.loadSignins()
	defer func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		if s.phone.srv != nil {
			_ = s.phone.srv.Close()
		}
	}()

	h := &http.Server{Handler: s.routes(), ReadHeaderTimeout: 10 * time.Second}
	go func() {
		t := time.NewTicker(3 * time.Second)
		defer t.Stop()
		for {
			select {
			case <-t.C:
				e.Sweep()
				s.sweep()
				if practice != nil && Idle > 0 && s.alone() > Idle {
					h.Close()
					return
				}
				if err := e.Save(); err != nil {
					log.Printf("checkpost: state could not be saved: %v", err)
				}
			case <-ctx.Done():
				h.Close()
				return
			case <-s.stop:
				time.Sleep(300 * time.Millisecond) // open pages are told first
				h.Close()
				return
			}
		}
	}()
	if ready != nil {
		ready(s.Info)
	}
	err = h.Serve(ln)
	if serr := e.Save(); serr != nil {
		return serr
	}
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}

// Idle ends practice when nobody looked at its page for so long; 0 means never.
var Idle time.Duration

// alone returns how long nobody has had the dashboard open.
func (s *Server) alone() time.Duration {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.viewers) > 0 || s.quiet.IsZero() {
		s.quiet = time.Now()
	}
	return time.Since(s.quiet)
}

// trial starts practice beside this process and returns a link to it.
func (s *Server) trial(w http.ResponseWriter, _ *http.Request) {
	dir := filepath.Join(s.dir, "practice")
	guard := filepath.Join(dir, "guard")
	in, ok := Find(guard)
	if !ok {
		exe, err := os.Executable()
		if err != nil {
			done(w, err)
			return
		}
		c := exec.Command(exe, "practice", "--dir", dir, "--quiet")
		detach.Set(c)
		if err := c.Start(); err != nil {
			done(w, err)
			return
		}
		go func() { _ = c.Wait() }()
		for range 200 {
			if in, ok = Find(guard); ok {
				break
			}
			time.Sleep(50 * time.Millisecond)
		}
	}
	l, err := Link(in)
	if err != nil {
		done(w, errors.New("practice did not start"))
		return
	}
	reply(w, map[string]string{"link": l})
}

// Find returns the running process, if any.
func Find(dir string) (Info, bool) {
	var in Info
	b, err := os.ReadFile(filepath.Join(dir, "daemon.json"))
	if err != nil || json.Unmarshal(b, &in) != nil || in.Port == 0 {
		return in, false
	}
	req, _ := http.NewRequest("GET", fmt.Sprintf("http://127.0.0.1:%d/api/ping", in.Port), nil)
	req.Header.Set("X-Checkpost-Token", in.Token)
	c := http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{Proxy: nil}}
	r, err := c.Do(req)
	if err != nil {
		return in, false
	}
	r.Body.Close()
	return in, r.StatusCode == 204
}

// local refuses requests that a web page could have caused: a wrong Host means
// DNS rebinding, a foreign Origin means another site.
func (s *Server) local(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host, port, err := net.SplitHostPort(r.Host)
		if err != nil || port != fmt.Sprint(s.Info.Port) || (host != "127.0.0.1" && host != "localhost") {
			http.Error(w, "wrong host", http.StatusForbidden)
			return
		}
		if o := r.Header.Get("Origin"); o != "" && r.URL.Path != "/signin/done" { // there, a one-time value says who comes back
			u, err := url.Parse(o)
			if err != nil || u.Host != r.Host || u.Scheme != "http" {
				http.Error(w, "wrong origin", http.StatusForbidden)
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}

func (s *Server) authed(f http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if subtle.ConstantTimeCompare([]byte(r.Header.Get("X-Checkpost-Token")), []byte(s.Info.Token)) != 1 {
			http.Error(w, "Open the dashboard with “checkpost open”.", http.StatusUnauthorized)
			return
		}
		f(w, r)
	}
}

func body[T any](w http.ResponseWriter, r *http.Request, v *T) bool {
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 128<<20)).Decode(v); err != nil {
		http.Error(w, "The request could not be read: "+err.Error(), http.StatusBadRequest)
		return false
	}
	return true
}

func reply(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

func done(w http.ResponseWriter, err error) {
	if err != nil {
		http.Error(w, err.Error(), http.StatusConflict)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

var static = func() http.Handler { f, _ := fs.Sub(ui, "ui"); return http.FileServerFS(f) }()

// page serves the dashboard's own files, which hold nothing private.
func page(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" && r.Method != "HEAD" {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	h := w.Header()
	h.Set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("Cache-Control", "no-store")
	static.ServeHTTP(w, r)
}

func (s *Server) routes() http.Handler {
	m := http.NewServeMux()
	m.HandleFunc("/", page)
	a := func(p string, f http.HandlerFunc) { m.HandleFunc(p, s.authed(f)) }
	m.HandleFunc("POST /api/login", s.login)
	a("GET /api/ping", func(w http.ResponseWriter, _ *http.Request) {
		s.mu.Lock()
		w.Header().Set("X-Pages", fmt.Sprint(len(s.viewers))) // dashboards that are open
		s.mu.Unlock()
		w.WriteHeader(204)
	})
	a("POST /api/code", func(w http.ResponseWriter, _ *http.Request) { reply(w, map[string]string{"code": s.code()}) })
	a("POST /api/stop", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(204)
		s.stopping.Do(func() { close(s.stop) })
	})
	a("GET /api/state", func(w http.ResponseWriter, _ *http.Request) { reply(w, s.E.State()) })
	a("GET /api/stream", s.stream)
	a("POST /api/visible", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			ID int
			On bool
		}
		if body(w, r, &v) {
			s.mu.Lock()
			if _, ok := s.viewers[v.ID]; ok {
				s.viewers[v.ID] = v.On
			}
			s.mu.Unlock()
			w.WriteHeader(204)
		}
	})
	a("POST /api/answer", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			ID             int64
			Digest, Choice string
			Remember       string
		}
		if body(w, r, &v) {
			done(w, s.E.Answer(v.ID, v.Digest, v.Choice, v.Remember))
		}
	})
	a("POST /api/pause", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			Server string
			On     bool
		}
		if body(w, r, &v) {
			s.E.Pause(v.Server, v.On)
			w.WriteHeader(204)
		}
	})
	a("POST /api/fence", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			Server          string
			Files, Net, Box bool
		}
		if body(w, r, &v) {
			done(w, s.E.Fence(v.Server, fence.Policy{Files: v.Files, Net: v.Net, Box: v.Box}))
		}
	})
	a("POST /api/review", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			Server, Tool string
			OK           bool
		}
		if body(w, r, &v) {
			done(w, s.E.Review(v.Server, v.Tool, v.OK))
		}
	})
	a("PUT /api/config", func(w http.ResponseWriter, r *http.Request) {
		var raw json.RawMessage
		if !body(w, r, &raw) {
			return
		}
		c := s.E.Config()
		var has struct{ Upstreams, Profiles json.RawMessage }
		_ = json.Unmarshal(raw, &has)
		if has.Upstreams != nil { // or entries that were taken out would stay
			c.Upstreams = nil
		}
		if has.Profiles != nil {
			c.Profiles = nil
		}
		if err := json.Unmarshal(raw, &c); err != nil {
			http.Error(w, "The settings could not be read: "+err.Error(), http.StatusBadRequest)
			return
		}
		done(w, s.E.SetConfig(c))
	})
	s.phoneAPI(a)
	if s.try != nil {
		a("/api/practice", s.try.ServeHTTP)
		a("/api/practice/ai", s.try.ServeHTTP)
	}
	if s.try == nil {
		a("POST /api/try", s.trial)
	}
	a("GET /api/apps", s.apps)
	a("POST /api/apps", s.guard)
	a("POST /api/upstream", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Name, URL string }
		if body(w, r, &v) {
			done(w, s.upstream(strings.TrimSpace(v.Name), strings.TrimSpace(v.URL)))
		}
	})
	a("POST /api/forget", func(w http.ResponseWriter, _ *http.Request) { s.E.Forget(); w.WriteHeader(204) })
	a("POST /api/unaccept", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Server, Place string }
		if body(w, r, &v) {
			s.E.Unaccept(v.Server, v.Place)
			w.WriteHeader(204)
		}
	})
	a("POST /api/goal", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Client, Text string }
		if body(w, r, &v) {
			s.E.SetGoal(v.Client, v.Text)
			w.WriteHeader(204)
		}
	})
	a("POST /api/known", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Texts []string }
		if body(w, r, &v) {
			done(w, s.E.LetThrough(v.Texts))
		}
	})
	a("GET /api/verify", func(w http.ResponseWriter, _ *http.Request) {
		n, last, err := audit.Verify(filepath.Join(s.dir, "log"))
		out := map[string]any{"lines": n, "last": last, "ok": err == nil}
		if err != nil {
			out["problem"] = err.Error()
		}
		reply(w, out)
	})
	a("POST /api/trap", func(w http.ResponseWriter, _ *http.Request) {
		t, err := s.E.NewTrap()
		if err != nil {
			done(w, err)
			return
		}
		reply(w, map[string]string{"text": t})
	})
	a("GET /api/check", func(w http.ResponseWriter, r *http.Request) {
		if d := r.URL.Query().Get("folder"); d != "" {
			fs, err := s.folder(filepath.Clean(d))
			if err != nil {
				http.Error(w, err.Error(), http.StatusBadRequest)
				return
			}
			reply(w, fs)
			return
		}
		reply(w, s.checkup())
	})
	a("GET /api/report", s.report)
	a("POST /api/report/check", s.reportCheck)
	a("POST /api/hook", s.hook)
	a("POST /shim/open", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			Agent, Client, Server, Program string
			Command, Env                   []string
			Start                          bool
		}
		if body(w, r, &v) {
			s.E.Program(v.Server, v.Program)
			var p fence.Policy
			no := ""
			if v.Start {
				if ok, why := s.E.Setup(r.Context(), v.Agent, v.Client, v.Server, v.Command, v.Env); !ok {
					no = why
				} else {
					p, no = s.E.Policy(v.Server)
				}
			}
			id := random(8)
			s.mu.Lock()
			s.conns[id] = s.E.Connect(v.Agent, v.Client, v.Server)
			s.mu.Unlock()
			cfg := s.E.Config()
			reply(w, map[string]any{"conn": id, "fence": p, "no": no, "packages": cfg.CheckPackages, "days": cfg.PackageDays})
		}
	})
	a("POST /shim/start", func(w http.ResponseWriter, r *http.Request) {
		var v struct {
			Agent, Client, Server string
			State                 supply.State
		}
		if body(w, r, &v) {
			ok, why := s.E.Start(r.Context(), v.Agent, v.Client, v.Server, v.State)
			reply(w, map[string]any{"ok": ok, "why": why})
		}
	})
	a("POST /shim/close", func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		delete(s.conns, r.Header.Get("X-Conn"))
		s.mu.Unlock()
		w.WriteHeader(204)
	})
	a("POST /shim/{side}", func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		c := s.conns[r.Header.Get("X-Conn")]
		s.mu.Unlock()
		if c == nil {
			http.Error(w, "unknown connection", http.StatusGone)
			return
		}
		raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 128<<20))
		if err != nil {
			http.Error(w, "the message is too large", http.StatusRequestEntityTooLarge)
			return
		}
		if r.PathValue("side") == "client" {
			reply(w, s.E.FromClient(r.Context(), c, raw))
		} else {
			reply(w, s.E.FromServer(c, raw))
		}
	})
	s.signAPI(a)
	s.coverAPI(a)
	m.HandleFunc("GET /signin/done", s.signedIn)
	m.HandleFunc("/mcp/{server}", s.proxy)
	m.HandleFunc("/mcp/{server}/{rest...}", s.proxy)
	return s.local(m)
}

func (s *Server) code() string {
	c := random(16)
	s.mu.Lock()
	defer s.mu.Unlock()
	s.codes[c] = time.Now().Add(time.Minute)
	return c
}

// login swaps a one-time code for the token, so the token itself never shows
// up in a command line or browser history.
func (s *Server) login(w http.ResponseWriter, r *http.Request) {
	var v struct{ Code string }
	if !body(w, r, &v) {
		return
	}
	s.mu.Lock()
	t, ok := s.codes[v.Code]
	delete(s.codes, v.Code)
	s.mu.Unlock()
	if !ok || time.Now().After(t) {
		http.Error(w, "This link was already used or is too old. Run “checkpost open” again.", http.StatusUnauthorized)
		return
	}
	reply(w, map[string]string{"token": s.Info.Token})
}

func (s *Server) stream(w http.ResponseWriter, r *http.Request) {
	f, ok := w.(http.Flusher)
	if !ok {
		http.Error(w, "streaming is not possible", 500)
		return
	}
	state, ch, cancel := s.E.Subscribe()
	defer cancel()
	far := r.Context().Value(phoneKey{}) != nil
	if far {
		state = forPhone(state)
	}
	s.mu.Lock()
	s.nextV++
	id := s.nextV
	if !far { // a phone does not keep the window on the computer from opening
		s.viewers[id] = true
	}
	s.mu.Unlock()
	defer func() { s.mu.Lock(); delete(s.viewers, id); s.mu.Unlock() }()
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-store")
	send := func(v any) bool {
		b, _ := json.Marshal(v)
		_, err := fmt.Fprintf(w, "data: %s\n\n", b)
		f.Flush()
		return err == nil
	}
	if !send(map[string]any{"kind": "state", "viewer": id, "phone": far, "practice": s.try != nil && !far, "fence": fence.Can(fence.Policy{Files: true, Net: true}), "version": install.Version, "data": state}) {
		return
	}
	t := time.NewTicker(15 * time.Second)
	defer t.Stop()
	for {
		select {
		case n := <-ch:
			if far && n.Kind == "config" {
				continue
			}
			if !send(n) {
				return
			}
		case <-t.C:
			if _, err := io.WriteString(w, ": still here\n\n"); err != nil {
				return
			}
			f.Flush()
		case <-s.stop:
			send(map[string]any{"kind": "stopped"})
			return
		case <-r.Context().Done():
			return
		}
	}
}

// popup opens a small window when a question arrives and no dashboard is in
// sight.
func (s *Server) popup(c engine.Card) {
	if !s.E.Config().Popup {
		return
	}
	s.mu.Lock()
	visible := time.Since(s.opened) < 5*time.Second // one is already on its way
	for _, v := range s.viewers {
		visible = visible || v
	}
	if !visible {
		s.opened = time.Now()
	}
	s.mu.Unlock()
	if visible {
		return
	}
	who := c.Client
	if who == "" {
		who = "Your AI app"
	}
	title := "Checkpost needs an answer"
	text := fmt.Sprintf("%s wants to use %s on %s.", who, c.Tool, c.Server)
	if c.Kind == "alarm" {
		title, text = "A trap key went off", fmt.Sprintf("%s tried to send it to %s. It was stopped.", who, c.Server)
	}
	if err := notify.Window(s.Link("?popup"), title, text); err != nil {
		log.Printf("checkpost: no window could be opened: %v", err)
	}
}

// Link returns an address that opens the dashboard once.
func (s *Server) Link(query string) string { return link(s.Info.Port, query, s.code()) }

func link(port int, query, code string) string {
	return fmt.Sprintf("http://127.0.0.1:%d/%s#%s", port, query, code)
}

// Link asks a running process for an address that opens the dashboard once.
func Link(in Info) (string, error) {
	var v struct{ Code string }
	if err := Call(in, "POST", "/api/code", nil, &v); err != nil {
		return "", err
	}
	return link(in.Port, "", v.Code), nil
}

var plain = &http.Client{Transport: &http.Transport{Proxy: nil, MaxIdleConnsPerHost: 32}}

// Call sends one request to a running process.
func Call(in Info, method, path string, send, get any) error {
	var rd io.Reader
	if send != nil {
		b, err := json.Marshal(send)
		if err != nil {
			return err
		}
		rd = strings.NewReader(string(b))
	}
	req, err := http.NewRequest(method, fmt.Sprintf("http://127.0.0.1:%d%s", in.Port, path), rd)
	if err != nil {
		return err
	}
	req.Header.Set("X-Checkpost-Token", in.Token)
	r, err := plain.Do(req)
	if err != nil {
		return err
	}
	defer r.Body.Close()
	if r.StatusCode >= 300 {
		b, _ := io.ReadAll(io.LimitReader(r.Body, 1000))
		return errors.New(strings.TrimSpace(string(b)))
	}
	if get != nil {
		return json.NewDecoder(r.Body).Decode(get)
	}
	return nil
}
