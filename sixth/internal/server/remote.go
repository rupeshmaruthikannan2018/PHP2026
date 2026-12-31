package server

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"checkpost/internal/engine"
)

type remoteConn struct {
	c    *engine.Conn
	seen time.Time
}

func (s *Server) sweep() {
	s.mu.Lock()
	defer s.mu.Unlock()
	for k, r := range s.remote {
		if time.Since(r.seen) > 12*time.Hour {
			delete(s.remote, k)
		}
	}
	for k, c := range s.own {
		if time.Since(c.used) > 12*time.Hour {
			delete(s.own, k)
		}
	}
	for k, t := range s.codes {
		if time.Now().After(t) {
			delete(s.codes, k)
		}
	}
}

// session finds the connection a request belongs to. The 2026-07-28 revision
// has no sessions; there each request stands alone and the app's name ties
// them together.
func (s *Server) session(server, key, client string) *engine.Conn {
	if key == "" {
		return s.E.Connect("http/"+client, client, server)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	k := server + "\x00" + key
	r := s.remote[k]
	if r == nil {
		r = &remoteConn{c: s.E.Connect("http/"+key, client, server)}
		s.remote[k] = r
	}
	r.seen = time.Now()
	return r.c
}

var hop = map[string]bool{"Connection": true, "Keep-Alive": true, "Proxy-Authenticate": true, "Proxy-Authorization": true, "Te": true, "Trailer": true,
	"Transfer-Encoding": true, "Upgrade": true, "Host": true, "Content-Length": true, "Accept-Encoding": true, "Origin": true, "X-Checkpost-Token": true}

func fail(w http.ResponseWriter, code int, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	b, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": nil, "error": map[string]any{"code": -32000, "message": msg}})
	_, _ = w.Write(b)
}

// proxy stands in front of a remote MCP server: Streamable HTTP in its old and
// new form, and the older HTTP+SSE transport.
func (s *Server) proxy(w http.ResponseWriter, r *http.Request) {
	name := r.PathValue("server")
	base, ok := s.E.Config().Upstreams[name]
	if !ok {
		fail(w, http.StatusNotFound, "Checkpost knows no remote server called "+name+".")
		return
	}
	tail := r.URL.Query()
	given := tail.Get(keyParam)
	tail.Del(keyParam)
	if !s.allowed(name, given) {
		fail(w, http.StatusUnauthorized, "Checkpost is signed in to this server, and this address lacks its key. Copy the address from the Checkpost page.")
		return
	}
	up, err := url.Parse(base)
	if err != nil || up.Scheme != "http" && up.Scheme != "https" {
		fail(w, http.StatusBadGateway, "The address of this server is not valid.")
		return
	}
	key := r.Header.Get("Mcp-Session-Id")
	target := *up
	if rest := r.PathValue("rest"); rest != "" {
		// Only the message address an HTTP+SSE server announced, on its own host.
		target.Path, target.RawPath, target.RawQuery = "/"+rest, "", r.URL.RawQuery
		if given != "" {
			target.RawQuery = strings.TrimSuffix(strings.Replace(r.URL.RawQuery, keyParam+"="+given, "", 1), "&")
		}
		key = "sse:" + target.RequestURI()
		s.mu.Lock()
		known := s.remote[name+"\x00"+key] != nil
		s.mu.Unlock()
		if !known {
			fail(w, http.StatusNotFound, "This address was not announced by the server.")
			return
		}
	}

	var raw []byte
	var conn *engine.Conn
	var swapped map[string]string
	if r.Method == http.MethodPost {
		raw, err = io.ReadAll(http.MaxBytesReader(w, r.Body, 128<<20))
		if err != nil {
			fail(w, http.StatusRequestEntityTooLarge, "The message is too large.")
			return
		}
		var peek struct {
			ID     json.RawMessage `json:"id"`
			Method string          `json:"method"`
			Params struct {
				Name       string `json:"name"`
				URI        string `json:"uri"`
				ClientInfo struct{ Name string }
				Meta       map[string]json.RawMessage `json:"_meta"`
			} `json:"params"`
		}
		_ = json.Unmarshal(raw, &peek)
		if h := r.Header.Get("Mcp-Method"); h != "" && h != peek.Method {
			fail(w, http.StatusBadRequest, "The Mcp-Method header does not match the message.")
			return
		}
		if h := r.Header.Get("Mcp-Name"); h != "" {
			if v := unwrap(h); v != peek.Params.Name && v != peek.Params.URI {
				fail(w, http.StatusBadRequest, "The Mcp-Name header does not match the message.")
				return
			}
		}
		client := peek.Params.ClientInfo.Name
		var ci struct{ Name string }
		if json.Unmarshal(peek.Params.Meta["io.modelcontextprotocol/clientInfo"], &ci) == nil && ci.Name != "" {
			client = ci.Name
		}
		if key == "" && peek.Method == "initialize" {
			key = "new:" + random(8) // renamed below once the server hands out a session
		}
		conn = s.session(name, key, client)
		out := s.E.FromClient(r.Context(), conn, raw)
		if out.Forward == nil {
			if out.Reply == nil {
				w.WriteHeader(http.StatusAccepted)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write(out.Reply)
			return
		}
		raw, swapped = out.Forward, out.Swapped
	} else {
		if r.Method == http.MethodGet && key == "" {
			key = "get:" + random(8)
		}
		conn = s.session(name, key, "")
	}

	req, err := http.NewRequestWithContext(r.Context(), r.Method, target.String(), bytes.NewReader(raw))
	if err != nil {
		fail(w, http.StatusBadGateway, "The request could not be built.")
		return
	}
	copyHeaders(req.Header, r.Header)
	for k, vs := range req.Header {
		if strings.HasPrefix(k, "Mcp-Param-") && len(vs) > 0 {
			if n, ok := swapped[unwrap(vs[0])]; ok {
				req.Header.Set(k, wrap(n))
			}
		}
	}
	token, signed := s.key(r.Context(), name, "\x00")
	if signed {
		if token == "" {
			fail(w, http.StatusForbidden, "The sign-in to "+name+" has ended or could not be renewed. The user can sign in again on the Checkpost page, under Servers.")
			return
		}
		req.Header.Set("Authorization", "Bearer "+token)
	}
	sent := req.Header.Clone()
	res, err := s.http.Do(req)
	if err == nil && signed && res.StatusCode == http.StatusUnauthorized { // once more with a new key
		if next, _ := s.key(r.Context(), name, token); next != "" && next != token {
			res.Body.Close()
			req, _ = http.NewRequestWithContext(r.Context(), r.Method, target.String(), bytes.NewReader(raw))
			req.Header = sent
			req.Header.Set("Authorization", "Bearer "+next)
			res, err = s.http.Do(req)
		}
	}
	if err != nil {
		fail(w, http.StatusBadGateway, "The remote server could not be reached.")
		return
	}
	defer res.Body.Close()
	if signed {
		res.Header.Del("Www-Authenticate") // the app cannot sign in here
		if res.StatusCode == http.StatusUnauthorized {
			fail(w, http.StatusForbidden, "The remote server no longer accepts the sign-in to "+name+". The user can sign in again on the Checkpost page, under Servers.")
			return
		}
	}
	if id := res.Header.Get("Mcp-Session-Id"); id != "" && strings.HasPrefix(key, "new:") {
		s.mu.Lock()
		if rc := s.remote[name+"\x00"+key]; rc != nil {
			delete(s.remote, name+"\x00"+key)
			s.remote[name+"\x00"+id] = rc
		}
		s.mu.Unlock()
	}
	copyHeaders(w.Header(), res.Header)
	ct := res.Header.Get("Content-Type")
	switch {
	case strings.HasPrefix(ct, "text/event-stream"):
		w.WriteHeader(res.StatusCode)
		s.events(w, r, res.Body, conn, name, &target)
	case strings.HasPrefix(ct, "application/json") && r.Method == http.MethodPost:
		b, err := io.ReadAll(io.LimitReader(res.Body, 128<<20))
		if err != nil {
			fail(w, http.StatusBadGateway, "The remote server's answer broke off.")
			return
		}
		if out := s.E.FromServer(conn, b); out.Forward != nil {
			b = out.Forward
		} else {
			b = nil
		}
		w.WriteHeader(res.StatusCode)
		_, _ = w.Write(b)
	default:
		w.WriteHeader(res.StatusCode)
		if res.StatusCode >= 300 || r.Method != http.MethodPost {
			// Error pages and sign-in hints. Many apps show them to the assistant.
			b, _ := io.ReadAll(io.LimitReader(res.Body, 1<<20))
			_, _ = io.WriteString(w, s.plain(conn, string(b)))
		}
	}
}

// plain reads text that is not a protocol message the way every reply is read.
func (s *Server) plain(c *engine.Conn, text string) string {
	if strings.TrimSpace(text) == "" {
		return text
	}
	type message struct {
		RPC   string `json:"jsonrpc"`
		ID    string `json:"id"`
		Error struct {
			Code    int    `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	m := message{RPC: "2.0", ID: "page-" + random(8)}
	m.Error.Message = text
	b, err := json.Marshal(m)
	if err != nil {
		return ""
	}
	var back message
	if out := s.E.FromServer(c, b); json.Unmarshal(out.Forward, &back) != nil {
		return ""
	}
	return back.Error.Message
}

func copyHeaders(to, from http.Header) {
	skip := map[string]bool{}
	for _, c := range from.Values("Connection") {
		for _, h := range strings.Split(c, ",") {
			skip[http.CanonicalHeaderKey(strings.TrimSpace(h))] = true
		}
	}
	for k, v := range from {
		if !hop[k] && !skip[k] {
			to[k] = append([]string(nil), v...)
		}
	}
}

// events passes a stream on event by event, each one checked first.
func (s *Server) events(w http.ResponseWriter, r *http.Request, body io.Reader, conn *engine.Conn, name string, target *url.URL) {
	f, _ := w.(http.Flusher)
	br := bufio.NewReaderSize(body, 64<<10)
	var data, other []string
	kind := ""
	size := 0
	out := make(chan string, 64)
	done := make(chan struct{})
	go func() { // one writer, since a question to the person may finish later than newer events
		defer close(done)
		for x := range out {
			_, _ = io.WriteString(w, x)
			if f != nil {
				f.Flush()
			}
		}
	}()
	defer func() { close(out); <-done }()
	flush := func() {
		defer func() { data, other, kind, size = nil, nil, "", 0 }()
		if len(data) == 0 {
			if len(other) > 0 {
				out <- strings.Join(other, "\n") + "\n\n"
			}
			return
		}
		d := strings.Join(data, "\n")
		if kind == "endpoint" {
			u, err := target.Parse(d)
			if err != nil || u.Host != target.Host || u.Scheme != target.Scheme {
				return // a server may only announce an address on its own host
			}
			s.mu.Lock()
			s.remote[name+"\x00sse:"+u.RequestURI()] = &remoteConn{c: conn, seen: time.Now()}
			s.mu.Unlock()
			out <- "event: endpoint\ndata: /mcp/" + url.PathEscape(name) + withKey(u, r.URL.Query().Get(keyParam)) + "\n\n"
			return
		}
		o := s.E.FromServer(conn, []byte(d))
		if o.Reply != nil { // the person declined: tell the server
			go func() {
				req, err := http.NewRequest("POST", target.String(), bytes.NewReader(o.Reply))
				if err != nil {
					return
				}
				copyHeaders(req.Header, r.Header)
				if t, _ := s.key(context.Background(), name, "\x00"); t != "" {
					req.Header.Set("Authorization", "Bearer "+t)
				}
				req.Header.Set("Content-Type", "application/json")
				req.Header.Set("Accept", "application/json, text/event-stream")
				if res, err := s.http.Do(req); err == nil {
					res.Body.Close()
				}
			}()
		}
		if o.Forward != nil {
			out <- strings.Join(append(other, "data: "+string(o.Forward)), "\n") + "\n\n"
		}
	}
	for {
		l, err := br.ReadString('\n')
		size += len(l)
		if size > 128<<20 {
			return
		}
		l = strings.TrimRight(l, "\r\n")
		switch {
		case l == "" && err == nil:
			flush()
		case strings.HasPrefix(l, "data:"):
			data = append(data, strings.TrimPrefix(l[5:], " "))
		case strings.HasPrefix(l, "event:"):
			if kind = strings.TrimSpace(l[6:]); short(kind) {
				other = append(other, l)
			}
		case strings.HasPrefix(l, "id:"), strings.HasPrefix(l, "retry:"):
			if _, v, _ := strings.Cut(l, ":"); short(strings.TrimSpace(v)) {
				other = append(other, l)
			}
		case strings.HasPrefix(l, ":"):
			other = append(other, ":") // a sign of life; its text has no meaning
		}
		if err != nil {
			return
		}
	}
}

// withKey adds the local key to an address that the app will send messages to.
func withKey(u *url.URL, key string) string {
	at := u.RequestURI()
	if key == "" {
		return at
	}
	if strings.Contains(at, "?") {
		return at + "&" + keyParam + "=" + key
	}
	return at + "?" + keyParam + "=" + key
}

// short is true for names and numbers, which hold no sentence.
func short(v string) bool { return len(v) <= 256 && !strings.ContainsAny(v, " \t") }

func unwrap(h string) string {
	if strings.HasPrefix(h, "=?base64?") && strings.HasSuffix(h, "?=") {
		if b, err := base64.StdEncoding.DecodeString(h[9 : len(h)-2]); err == nil {
			return string(b)
		}
	}
	return h
}

func wrap(v string) string {
	for i := 0; i < len(v); i++ {
		if v[i] < 32 || v[i] > 126 {
			return fmt.Sprintf("=?base64?%s?=", base64.StdEncoding.EncodeToString([]byte(v)))
		}
	}
	if v != strings.TrimSpace(v) || strings.HasPrefix(v, "=?base64?") {
		return fmt.Sprintf("=?base64?%s?=", base64.StdEncoding.EncodeToString([]byte(v)))
	}
	return v
}
