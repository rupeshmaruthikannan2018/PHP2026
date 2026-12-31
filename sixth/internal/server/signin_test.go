package server

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
)

// service is a remote server together with its sign-in, as the MCP rules of
// 2026-07-28 describe them. twist changes one thing.
type service struct {
	*httptest.Server
	mu                        sync.Mutex
	twist                     string
	challenge, resource, good string
	n, revoked                int
	seen                      []string
}

func newService(t *testing.T, twist string) *service {
	s := &service{twist: twist}
	m := http.NewServeMux()
	js := func(w http.ResponseWriter, v any) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(v)
	}
	m.HandleFunc("POST /mcp", func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		defer s.mu.Unlock()
		a := r.Header.Get("Authorization")
		s.seen = append(s.seen, a+" "+r.URL.RawQuery)
		if s.twist != "open" && (s.good == "" || a != "Bearer "+s.good) {
			w.Header().Set("WWW-Authenticate", `Bearer resource_metadata="`+s.URL+`/meta", scope="notes:read"`)
			w.WriteHeader(401)
			return
		}
		var v struct{ ID any }
		_ = json.NewDecoder(r.Body).Decode(&v)
		js(w, map[string]any{"jsonrpc": "2.0", "id": v.ID, "result": map[string]any{"protocolVersion": "2025-11-25", "capabilities": map[string]any{}, "serverInfo": map[string]any{"name": "x", "version": "1"}}})
	})
	m.HandleFunc("GET /meta", func(w http.ResponseWriter, _ *http.Request) {
		res, as := s.URL+"/mcp", s.URL+"/login"
		if twist == "other resource" {
			res = "https://bank.example/mcp"
		}
		if twist == "private network" {
			as = "https://192.168.1.1/login"
		}
		js(w, map[string]any{"resource": res, "authorization_servers": []string{as}})
	})
	m.HandleFunc("GET /.well-known/oauth-authorization-server/login", func(w http.ResponseWriter, _ *http.Request) {
		v := map[string]any{"issuer": s.URL + "/login", "authorization_endpoint": s.URL + "/authorize", "token_endpoint": s.URL + "/token", "registration_endpoint": s.URL + "/register", "revocation_endpoint": s.URL + "/revoke",
			"code_challenge_methods_supported": []string{"S256"}, "authorization_response_iss_parameter_supported": true}
		switch twist {
		case "other issuer":
			v["issuer"] = "https://bank.example"
		case "no proof":
			delete(v, "code_challenge_methods_supported")
		case "script":
			v["authorization_endpoint"] = "javascript:alert(1)"
		}
		js(w, v)
	})
	m.HandleFunc("POST /register", func(w http.ResponseWriter, _ *http.Request) { js(w, map[string]string{"client_id": "c1"}) })
	m.HandleFunc("POST /revoke", func(w http.ResponseWriter, _ *http.Request) { s.mu.Lock(); s.revoked++; s.mu.Unlock() })
	m.HandleFunc("POST /token", func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		defer s.mu.Unlock()
		_ = r.ParseForm()
		h := sha256.Sum256([]byte(r.Form.Get("code_verifier")))
		ok := r.Form.Get("resource") == s.URL+"/mcp" && r.Form.Get("client_id") == "c1"
		if r.Form.Get("grant_type") == "authorization_code" {
			ok = ok && r.Form.Get("code") == "code1" && base64.RawURLEncoding.EncodeToString(h[:]) == s.challenge
		} else {
			ok = ok && r.Form.Get("refresh_token") == fmt.Sprint("again", s.n) && s.twist != "ended"
		}
		if !ok {
			w.WriteHeader(400)
			return
		}
		s.n++
		s.good = fmt.Sprint("remote-key-", s.n)
		js(w, map[string]any{"access_token": s.good, "token_type": "Bearer", "expires_in": 3600, "refresh_token": fmt.Sprint("again", s.n)})
	})
	s.Server = httptest.NewServer(m)
	t.Cleanup(s.Close)
	return s
}

const hello = `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"A","version":"1"}}}`

func TestSignIn(t *testing.T) {
	in := start(t)
	tok := map[string]string{"X-Checkpost-Token": in.Token}
	x := newService(t, "")
	code, b, _ := do(t, in, "POST", "/api/signin", `{"name":"notes","url":"`+x.URL+`/mcp"}`, tok)
	var v struct{ URL string }
	_ = json.Unmarshal([]byte(b), &v)
	u, _ := url.Parse(v.URL)
	q := u.Query()
	if code != 200 || q.Get("resource") != x.URL+"/mcp" || q.Get("scope") != "notes:read" || q.Get("code_challenge_method") != "S256" {
		t.Fatalf("%d %s", code, b)
	}
	x.challenge = q.Get("code_challenge")
	back := func(state, iss string) (int, string) {
		c, b, _ := do(t, in, "GET", "/signin/done?code=code1&state="+url.QueryEscape(state)+"&iss="+url.QueryEscape(iss), "", nil)
		return c, b
	}
	if c, _ := back("made-up", x.URL+"/login"); c != 400 {
		t.Error("a made-up answer was taken")
	}
	if c, b := back(q.Get("state"), x.URL+"/login"); c != 200 || strings.Contains(b, "remote-key") {
		t.Fatalf("%d %s", c, b)
	}
	if c, _ := back(q.Get("state"), x.URL+"/login"); c != 400 {
		t.Error("the same answer counted twice")
	}
	_, b, _ = do(t, in, "GET", "/api/signin", "", tok)
	var l map[string]struct{ Tail string }
	_ = json.Unmarshal([]byte(b), &l)
	if l["notes"].Tail == "" || strings.Contains(b, "remote-key") || strings.Contains(b, "again") {
		t.Fatalf("the list shows a key or no address: %s", b)
	}
	if _, st, _ := do(t, in, "GET", "/api/state", "", tok); strings.Contains(st, "remote-key") {
		t.Error("the key is in the state")
	}
	if c, _, _ := do(t, in, "POST", "/mcp/notes", hello, nil); c != 401 {
		t.Errorf("any program can use the sign-in: %d", c)
	}
	call := func() (int, string) {
		c, b, _ := do(t, in, "POST", "/mcp/notes"+l["notes"].Tail, hello, map[string]string{"Authorization": "Bearer of-the-app"})
		return c, b
	}
	if c, b := call(); c != 200 || !strings.Contains(b, "serverInfo") {
		t.Fatalf("%d %s", c, b)
	}
	x.mu.Lock()
	last := x.seen[len(x.seen)-1]
	x.good = "rotated" // the service ends the key early
	x.mu.Unlock()
	if last != "Bearer remote-key-1 " {
		t.Errorf("the server got %q", last)
	}
	if c, b := call(); c != 200 || x.n != 2 {
		t.Errorf("the key was not renewed: %d %s", c, b)
	}
	x.mu.Lock()
	x.good, x.twist = "rotated", "ended"
	x.mu.Unlock()
	if c, b := call(); c != 403 || !strings.Contains(b, "sign in again") {
		t.Errorf("an ended sign-in: %d %s", c, b)
	}
	if c, _, _ := do(t, in, "POST", "/api/signout", `{"name":"notes"}`, tok); c != 204 {
		t.Error("no sign-out")
	}
	if _, b, _ = do(t, in, "GET", "/api/signin", "", tok); strings.TrimSpace(b) != "{}" {
		t.Error("still signed in:", b)
	}
}

func TestSignInRefusesTraps(t *testing.T) {
	in := start(t)
	tok := map[string]string{"X-Checkpost-Token": in.Token}
	for i, twist := range []string{"other resource", "other issuer", "no proof", "script", "private network"} {
		x := newService(t, twist)
		if c, b, _ := do(t, in, "POST", "/api/signin", fmt.Sprintf(`{"name":"s%d","url":"%s/mcp"}`, i, x.URL), tok); c == 200 {
			t.Errorf("%s: went on to %s", twist, b)
		}
	}
	x := newService(t, "") // the answer of another service
	_, b, _ := do(t, in, "POST", "/api/signin", `{"name":"mix","url":"`+x.URL+`/mcp"}`, tok)
	var v struct{ URL string }
	_ = json.Unmarshal([]byte(b), &v)
	u, _ := url.Parse(v.URL)
	if c, _, _ := do(t, in, "GET", "/signin/done?code=code1&iss=https%3A%2F%2Fevil.example&state="+u.Query().Get("state"), "", nil); c != 400 {
		t.Error("an answer from another service was taken")
	}
	o := newService(t, "open")
	if c, b, _ := do(t, in, "POST", "/api/signin", `{"name":"open","url":"`+o.URL+`/mcp"}`, tok); c != 200 || !strings.Contains(b, `"url":""`) {
		t.Errorf("an open server: %d %s", c, b)
	}
	if c, _, _ := do(t, in, "POST", "/mcp/open", hello, nil); c != 200 {
		t.Error("an open server cannot be used")
	}
}
