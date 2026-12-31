package server

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"checkpost/internal/install"
)

// Many remote servers want a sign-in in the browser. An app cannot do that
// through a local address: the key it gets would be meant for another place. So
// Checkpost signs in itself, keeps the key, and the app never holds it.

const keyParam = "checkpost_key"

// signin is what is kept for one remote server.
type signin struct {
	Addr    string    `json:"addr"`
	Open    bool      `json:"open,omitempty"`  // it asks for no sign-in
	Local   string    `json:"local,omitempty"` // part of the local address, so that other programs cannot use the sign-in by chance
	Issuer  string    `json:"issuer,omitempty"`
	Token   string    `json:"token_endpoint,omitempty"`
	Revoke  string    `json:"revocation_endpoint,omitempty"`
	ID      string    `json:"client_id,omitempty"`
	Secret  string    `json:"client_secret,omitempty"`
	Access  string    `json:"access,omitempty"`
	Refresh string    `json:"refresh,omitempty"`
	Scope   string    `json:"scope,omitempty"`
	Until   time.Time `json:"until,omitzero"`
	Since   time.Time `json:"since"`
	Ended   bool      `json:"ended,omitempty"` // the service no longer accepts it
}

type signing struct { // a sign-in that waits for the browser
	signin
	name, verifier, redirect string
	issParam                 bool
	at                       time.Time
}

type signins struct {
	mu     sync.Mutex
	byName map[string]*signin
	open   map[string]*signing // by state
	busy   sync.Mutex          // one renewal at a time
}

func (s *Server) loadSignins() {
	s.sign.byName, s.sign.open = map[string]*signin{}, map[string]*signing{}
	if b, err := os.ReadFile(filepath.Join(s.dir, "signin.json")); err == nil {
		_ = json.Unmarshal(b, &s.sign.byName)
	}
	install.Ready = s.ready
}

// saveSignins needs the lock.
func (s *Server) saveSignins() error {
	b, err := json.Marshal(s.sign.byName)
	if err != nil {
		return err
	}
	f := filepath.Join(s.dir, "signin.json")
	if err := os.WriteFile(f+".new", b, 0o600); err != nil {
		return err
	}
	return os.Rename(f+".new", f)
}

// ready tells the installer that a remote server can be guarded now.
func (s *Server) ready(name, addr string) (string, bool) {
	s.sign.mu.Lock()
	defer s.sign.mu.Unlock()
	g := s.sign.byName[name]
	if g == nil || g.Addr != addr {
		return "", false
	}
	if g.Open {
		return "", true
	}
	return "?" + keyParam + "=" + g.Local, true
}

// reachable refuses addresses that a hostile server could use to make this
// program look around in the own network.
func reachable(raw, near string) (*url.URL, error) {
	u, err := url.Parse(raw)
	if err != nil || u.Host == "" || u.User != nil || u.Fragment != "" {
		return nil, fmt.Errorf("the service named an address that is not valid")
	}
	home := func(h string) bool { ip := net.ParseIP(h); return h == "localhost" || ip != nil && ip.IsLoopback() }
	if n, err := url.Parse(near); err == nil && home(n.Hostname()) && home(u.Hostname()) && u.Scheme == "http" {
		return u, nil // a server on this computer that signs in on this computer
	}
	if u.Scheme != "https" {
		return nil, fmt.Errorf("the service named the address %s, which is not https", u.Host)
	}
	ips := []net.IP{net.ParseIP(u.Hostname())}
	if ips[0] == nil {
		ips, _ = net.LookupIP(u.Hostname()) // behind a company's proxy this may stay empty
	}
	for _, ip := range ips {
		if ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || ip.IsUnspecified() || ip.IsMulticast() {
			return nil, fmt.Errorf("the service named the address %s, which lies in a private network", u.Host)
		}
	}
	return u, nil
}

func (s *Server) fetch(ctx context.Context, raw, near string, into any) error {
	u, err := reachable(raw, near)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, "GET", u.String(), nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")
	res, err := s.http.Do(req)
	if err != nil {
		return errors.New("the service did not answer")
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return fmt.Errorf("the service answered %d", res.StatusCode)
	}
	return json.NewDecoder(io.LimitReader(res.Body, 1<<20)).Decode(into)
}

var param = regexp.MustCompile(`(?i)([a-z_]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))`)

func challenge(h string) map[string]string {
	out := map[string]string{}
	for _, m := range param.FindAllStringSubmatch(h, -1) {
		out[strings.ToLower(m[1])] = m[2] + m[3]
	}
	return out
}

// known lists where a description may lie: with the path put in, and at the root.
func wellKnown(raw, kind string) []string {
	u, err := url.Parse(raw)
	if err != nil {
		return nil
	}
	root, p := u.Scheme+"://"+u.Host, strings.TrimSuffix(u.EscapedPath(), "/")
	out := []string{root + "/.well-known/" + kind + p}
	if p != "" {
		out = append(out, root+p+"/.well-known/"+kind)
		if kind == "oauth-protected-resource" {
			out = append(out, root+"/.well-known/"+kind)
		}
	}
	return out
}

func same(a, b string) bool { return strings.TrimSuffix(a, "/") == strings.TrimSuffix(b, "/") }

func b64(n int) string {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}

// signIn looks what the server wants. It returns the address of the sign-in
// page, or nothing if the server is open to everybody.
func (s *Server) signIn(ctx context.Context, name, addr, clientID string) (string, error) {
	ctx, stop := context.WithTimeout(ctx, 25*time.Second)
	defer stop()
	if err := s.upstream(name, addr); err != nil {
		return "", err
	}
	if u, _ := url.Parse(addr); u.Scheme != "https" {
		if _, err := reachable(addr, addr); err != nil {
			return "", errors.New("a sign-in needs an address that starts with https://")
		}
	}
	req, err := http.NewRequestWithContext(ctx, "POST", addr, strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"Checkpost","version":"`+install.Version+`"}}}`))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	res, err := s.http.Do(req)
	if err != nil {
		return "", errors.New("the remote server could not be reached")
	}
	res.Body.Close()
	keep := func(g *signin) error {
		s.sign.mu.Lock()
		defer s.sign.mu.Unlock()
		s.sign.byName[name] = g
		return s.saveSignins()
	}
	if res.StatusCode/100 == 2 {
		return "", keep(&signin{Addr: addr, Open: true, Since: time.Now()})
	}
	if res.StatusCode != http.StatusUnauthorized {
		return "", fmt.Errorf("the remote server answered %d instead of asking for a sign-in", res.StatusCode)
	}
	ch := challenge(res.Header.Get("Www-Authenticate"))
	var prm struct {
		Resource string   `json:"resource"`
		Servers  []string `json:"authorization_servers"`
		Scopes   []string `json:"scopes_supported"`
	}
	places := wellKnown(addr, "oauth-protected-resource")
	if m := ch["resource_metadata"]; m != "" {
		places = []string{m}
	}
	err = errors.New("it does not say how to sign in")
	for _, p := range places {
		if err = s.fetch(ctx, p, addr, &prm); err == nil {
			break
		}
	}
	if err != nil {
		return "", fmt.Errorf("the sign-in cannot start: %w", err)
	}
	if !same(prm.Resource, addr) && !(prm.Resource != "" && strings.HasPrefix(addr, strings.TrimSuffix(prm.Resource, "/")+"/")) {
		return "", errors.New("the sign-in was stopped: the server describes itself as another one")
	}
	if len(prm.Servers) == 0 {
		return "", errors.New("the server names no place to sign in")
	}
	iss := prm.Servers[0]
	var as struct {
		Issuer    string   `json:"issuer"`
		Authorize string   `json:"authorization_endpoint"`
		Token     string   `json:"token_endpoint"`
		Register  string   `json:"registration_endpoint"`
		Revoke    string   `json:"revocation_endpoint"`
		Proof     []string `json:"code_challenge_methods_supported"`
		Iss       bool     `json:"authorization_response_iss_parameter_supported"`
		Auth      []string `json:"token_endpoint_auth_methods_supported"`
	}
	for _, p := range append(wellKnown(iss, "oauth-authorization-server"), wellKnown(iss, "openid-configuration")...) {
		if err = s.fetch(ctx, p, addr, &as); err == nil {
			break
		}
	}
	if err != nil {
		return "", fmt.Errorf("the sign-in page was not found: %w", err)
	}
	if as.Issuer != iss { // someone else's page
		return "", errors.New("the sign-in was stopped: the page describes itself as another one")
	}
	if !slices.Contains(as.Proof, "S256") {
		return "", errors.New("the sign-in was stopped: this service does not protect it well enough (PKCE is missing)")
	}
	for _, x := range []string{as.Authorize, as.Token} {
		if _, err := reachable(x, addr); err != nil {
			return "", err
		}
	}
	w := &signing{signin: signin{Addr: addr, Local: random(16), Issuer: as.Issuer, Token: as.Token, Revoke: as.Revoke, ID: clientID, Since: time.Now()},
		name: name, verifier: b64(48), issParam: as.Iss, redirect: fmt.Sprintf("http://127.0.0.1:%d/signin/done", s.Info.Port), at: time.Now()}
	if w.Scope = ch["scope"]; w.Scope == "" {
		w.Scope = strings.Join(prm.Scopes, " ")
	}
	if w.ID == "" {
		if as.Register == "" {
			return "", errors.New("this service only signs in apps that it knows; enter the client ID it gave you")
		}
		var c struct {
			ID     string `json:"client_id"`
			Secret string `json:"client_secret"`
		}
		ask, _ := json.Marshal(map[string]any{"client_name": "Checkpost", "redirect_uris": []string{w.redirect}, "grant_types": []string{"authorization_code", "refresh_token"},
			"response_types": []string{"code"}, "token_endpoint_auth_method": "none", "application_type": "native"})
		if err := s.send(ctx, as.Register, addr, "application/json", ask, &c); err != nil || c.ID == "" {
			return "", fmt.Errorf("the service did not accept Checkpost as an app: %w", or(err, errors.New("no client ID")))
		}
		w.ID, w.Secret = c.ID, c.Secret
	}
	state := b64(24)
	h := sha256.Sum256([]byte(w.verifier))
	u, _ := url.Parse(as.Authorize)
	q := u.Query()
	for k, v := range map[string]string{"response_type": "code", "client_id": w.ID, "redirect_uri": w.redirect, "state": state, "code_challenge": base64.RawURLEncoding.EncodeToString(h[:]),
		"code_challenge_method": "S256", "resource": addr, "scope": w.Scope} {
		if v != "" {
			q.Set(k, v)
		}
	}
	u.RawQuery = q.Encode()
	s.sign.mu.Lock()
	for k, v := range s.sign.open {
		if time.Since(v.at) > 10*time.Minute {
			delete(s.sign.open, k)
		}
	}
	s.sign.open[state] = w
	s.sign.mu.Unlock()
	return u.String(), nil
}

func or(a, b error) error {
	if a != nil {
		return a
	}
	return b
}

func (s *Server) send(ctx context.Context, raw, near, kind string, b []byte, into any) error {
	u, err := reachable(raw, near)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, "POST", u.String(), bytes.NewReader(b))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", kind)
	req.Header.Set("Accept", "application/json")
	res, err := s.http.Do(req)
	if err != nil {
		return errors.New("the service did not answer")
	}
	defer res.Body.Close()
	if res.StatusCode/100 != 2 {
		return refused(res.StatusCode)
	}
	if into == nil {
		return nil
	}
	return json.NewDecoder(io.LimitReader(res.Body, 1<<20)).Decode(into)
}

// refused is the status with which a service said no.
type refused int

func (r refused) Error() string { return fmt.Sprintf("the service answered %d", int(r)) }

// token asks for a new key and puts it into g.
func (s *Server) token(ctx context.Context, g *signin, form url.Values) error {
	form.Set("client_id", g.ID)
	form.Set("resource", g.Addr)
	if g.Secret != "" {
		form.Set("client_secret", g.Secret)
	}
	var t struct {
		Access  string `json:"access_token"`
		Refresh string `json:"refresh_token"`
		Kind    string `json:"token_type"`
		In      int    `json:"expires_in"`
	}
	if err := s.send(ctx, g.Token, g.Addr, "application/x-www-form-urlencoded", []byte(form.Encode()), &t); err != nil {
		return err
	}
	if t.Access == "" || !strings.EqualFold(t.Kind, "bearer") {
		return errors.New("the service sent no key")
	}
	g.Access, g.Until, g.Ended = t.Access, time.Time{}, false
	if t.Refresh != "" {
		g.Refresh = t.Refresh
	}
	if t.In > 0 {
		g.Until = time.Now().Add(time.Duration(t.In) * time.Second)
	}
	return nil
}

// signedIn is where the browser comes back to.
func (s *Server) signedIn(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	s.sign.mu.Lock()
	g := s.sign.open[q.Get("state")]
	delete(s.sign.open, q.Get("state"))
	s.sign.mu.Unlock()
	say := func(code int, title, text string) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(code)
		fmt.Fprintf(w, `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>%s</title><body style="font:18px/1.5 system-ui;max-width:32em;margin:15vh auto;padding:0 20px"><h1 style="font-size:26px">%s</h1><p>%s</p>`, html.EscapeString(title), html.EscapeString(title), html.EscapeString(text))
	}
	switch {
	case g == nil || time.Since(g.at) > 10*time.Minute:
		say(400, "This sign-in is no longer open", "Start it again on the Checkpost page.")
		return
	case q.Get("iss") != "" && q.Get("iss") != g.Issuer || g.issParam && q.Get("iss") == "":
		say(400, "The sign-in was stopped", "The answer came from another service than the one it was meant for.")
		return
	case q.Get("code") == "":
		say(400, "Not signed in", "The service did not give permission.")
		return
	}
	ctx, stop := context.WithTimeout(r.Context(), 25*time.Second)
	defer stop()
	if err := s.token(ctx, &g.signin, url.Values{"grant_type": {"authorization_code"}, "code": {q.Get("code")}, "redirect_uri": {g.redirect}, "code_verifier": {g.verifier}}); err != nil {
		say(502, "Not signed in", "The last step failed: "+err.Error()+".")
		return
	}
	s.sign.mu.Lock()
	if old := s.sign.byName[g.name]; old != nil && old.Local != "" && old.Addr == g.Addr {
		g.Local = old.Local // the address in the app's settings stays good
	}
	s.sign.byName[g.name] = &g.signin
	err := s.saveSignins()
	s.sign.mu.Unlock()
	if err != nil {
		say(500, "Not signed in", "The key could not be saved: "+err.Error())
		return
	}
	say(200, "Signed in to "+g.name, "Checkpost keeps the key. Your AI apps never see it. Close this page and go back to Checkpost.")
}

// key returns the key for a remote server, a fresh one if it is about to end or
// if the service has just refused the old one. have is false if there is none.
func (s *Server) key(ctx context.Context, name, refusedKey string) (key string, have bool) {
	s.sign.mu.Lock()
	g := s.sign.byName[name]
	if g == nil || g.Open {
		s.sign.mu.Unlock()
		return "", false
	}
	c := *g
	s.sign.mu.Unlock()
	if c.Ended {
		return "", true
	}
	if c.Access != refusedKey && (c.Until.IsZero() || time.Until(c.Until) > time.Minute) {
		return c.Access, true
	}
	s.sign.busy.Lock()
	defer s.sign.busy.Unlock()
	s.sign.mu.Lock()
	g = s.sign.byName[name]
	if g == nil {
		s.sign.mu.Unlock()
		return "", true
	}
	n := *g
	s.sign.mu.Unlock()
	if n.Access != c.Access { // renewed while this one waited
		return n.Access, true
	}
	err := error(refused(400))
	if n.Refresh != "" {
		err = s.token(context.WithoutCancel(ctx), &n, url.Values{"grant_type": {"refresh_token"}, "refresh_token": {n.Refresh}})
	}
	var no refused
	if err != nil && !errors.As(err, &no) { // away for a moment, not a refusal
		return "", true
	}
	if err != nil {
		n.Access, n.Refresh, n.Ended = "", "", true
	}
	s.sign.mu.Lock()
	defer s.sign.mu.Unlock()
	if s.sign.byName[name] != g {
		return "", true // signed out in the meantime
	}
	*g = n
	_ = s.saveSignins()
	return n.Access, true
}

func (s *Server) allowed(name, given string) bool {
	s.sign.mu.Lock()
	defer s.sign.mu.Unlock()
	g := s.sign.byName[name]
	return g == nil || g.Open || subtle.ConstantTimeCompare([]byte(g.Local), []byte(given)) == 1
}

// signOut gives the key back and forgets it.
func (s *Server) signOut(ctx context.Context, name string) error {
	s.sign.mu.Lock()
	g := s.sign.byName[name]
	delete(s.sign.byName, name)
	err := s.saveSignins()
	s.sign.mu.Unlock()
	if g == nil || g.Revoke == "" {
		return err
	}
	for _, t := range []string{g.Refresh, g.Access} {
		if t != "" {
			_ = s.send(ctx, g.Revoke, g.Addr, "application/x-www-form-urlencoded", []byte(url.Values{"token": {t}, "client_id": {g.ID}}.Encode()), nil)
		}
	}
	return err
}

func (s *Server) signAPI(a func(string, http.HandlerFunc)) {
	a("GET /api/signin", func(w http.ResponseWriter, _ *http.Request) {
		s.sign.mu.Lock()
		defer s.sign.mu.Unlock()
		out := map[string]any{}
		for n, g := range s.sign.byName { // never the key itself
			tail := ""
			if g.Local != "" {
				tail = "?" + keyParam + "=" + g.Local
			}
			out[n] = map[string]any{"addr": g.Addr, "open": g.Open, "ended": g.Ended, "scope": g.Scope, "since": g.Since, "tail": tail}
		}
		reply(w, out)
	})
	a("POST /api/signin", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Name, URL, Client string }
		if !body(w, r, &v) {
			return
		}
		at, err := s.signIn(r.Context(), strings.TrimSpace(v.Name), strings.TrimSpace(v.URL), strings.TrimSpace(v.Client))
		if err != nil {
			done(w, err)
			return
		}
		reply(w, map[string]string{"url": at})
	})
	a("POST /api/signout", func(w http.ResponseWriter, r *http.Request) {
		var v struct{ Name string }
		if body(w, r, &v) {
			done(w, s.signOut(r.Context(), v.Name))
		}
	})
}
