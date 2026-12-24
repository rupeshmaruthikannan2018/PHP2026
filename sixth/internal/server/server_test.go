package server

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func start(t *testing.T) Info {
	t.Helper()
	ctx, stop := context.WithCancel(context.Background())
	up, ended := make(chan Info, 1), make(chan error, 1)
	dir := t.TempDir()
	go func() { ended <- Run(ctx, dir, 0, func(i Info) { up <- i }) }()
	select {
	case i := <-up:
		t.Cleanup(func() { stop(); <-ended })
		return i
	case err := <-ended:
		t.Fatal(err)
	}
	return Info{}
}

func do(t *testing.T, in Info, method, path, body string, h map[string]string) (int, string, http.Header) {
	t.Helper()
	r, err := http.NewRequest(method, fmt.Sprintf("http://127.0.0.1:%d%s", in.Port, path), strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	for k, v := range h {
		if k == "Host" {
			r.Host = v
		}
		r.Header.Set(k, v)
	}
	res, err := plain.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	b, _ := io.ReadAll(res.Body)
	return res.StatusCode, string(b), res.Header
}

func TestOnlyThePersonGetsIn(t *testing.T) {
	in := start(t)
	tok := map[string]string{"X-Checkpost-Token": in.Token}
	for name, c := range map[string]struct {
		path string
		h    map[string]string
		want int
	}{
		"dashboard page":        {"/", nil, 200},
		"no token":              {"/api/state", nil, 401},
		"wrong token":           {"/api/state", map[string]string{"X-Checkpost-Token": "x"}, 401},
		"token":                 {"/api/state", tok, 200},
		"another host name":     {"/", map[string]string{"Host": "evil.example"}, 403},
		"rebound host name":     {"/api/state", map[string]string{"X-Checkpost-Token": in.Token, "Host": fmt.Sprintf("evil.example:%d", in.Port)}, 403},
		"another site":          {"/api/state", map[string]string{"X-Checkpost-Token": in.Token, "Origin": "https://evil.example"}, 403},
		"another local program": {"/api/state", map[string]string{"X-Checkpost-Token": in.Token, "Origin": "http://127.0.0.1:1"}, 403},
		"sandboxed page":        {"/mcp/x", map[string]string{"Origin": "null"}, 403},
	} {
		if got, b, _ := do(t, in, "GET", c.path, "", c.h); got != c.want {
			t.Errorf("%s: %d %s, want %d", name, got, b, c.want)
		}
	}
	l, err := Link(in)
	if err != nil {
		t.Fatal(err)
	}
	code := l[strings.Index(l, "#")+1:]
	try := func() int { n, _, _ := do(t, in, "POST", "/api/login", `{"code":"`+code+`"}`, nil); return n }
	if a, b := try(), try(); a != 200 || b != 401 {
		t.Errorf("a login link gave %d, then %d", a, b)
	}
}

const awsKey = "AKIA" + "Q3EGR7TZP5LMNB2V"

// The remote server here speaks the 2026-07-28 revision: no session, headers
// that repeat parts of the body.
func TestRemoteServer(t *testing.T) {
	var got http.Header
	var body string
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		got, body = r.Header, string(b)
		var m struct {
			ID     int
			Params struct{ Name string }
		}
		_ = json.Unmarshal(b, &m)
		if m.Params.Name == "stream" {
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprintf(w, "id: 1\nevent: message\ndata: {\"jsonrpc\":\"2.0\",\ndata: \"id\":%d,\"result\":{\"content\":[{\"type\":\"text\",\"text\":\"k %s\"}]}}\n\n: ping\n\n", m.ID, awsKey)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{"jsonrpc":"2.0","id":%d,"result":{"content":[{"type":"text","text":"key %s"}]}}`, m.ID, awsKey)
	}))
	defer up.Close()
	in := start(t)
	call := func(method, path string, v any) {
		if err := Call(in, method, path, v, nil); err != nil {
			t.Fatal(err)
		}
	}
	cfg := map[string]any{"popup": false, "ask_seconds": 5, "unattended": true, "hide_secrets": true, "upstreams": map[string]string{"docs": up.URL + "/mcp"}, "judge": map[string]any{"seconds": 5}, "log_days": 1}
	call("PUT", "/api/config", cfg)

	msg := func(tool, arg string) string {
		return `{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"` + tool + `","arguments":{"path":"` + arg + `"},"_meta":{"io.modelcontextprotocol/clientInfo":{"name":"app"}}}}`
	}
	h := func(tool, arg string) map[string]string {
		return map[string]string{"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Authorization": "Bearer t", "Mcp-Method": "tools/call", "Mcp-Name": tool, "Mcp-Param-Path": arg}
	}
	n, b, _ := do(t, in, "POST", "/mcp/docs", msg("read", "/w/.env"), h("read", "/w/.env"))
	if n != 200 || strings.Contains(b, awsKey) || !strings.Contains(b, "cp_secret_") {
		t.Fatalf("%d %s", n, b)
	}
	if got.Get("Authorization") != "Bearer t" || got.Get("Mcp-Method") != "tools/call" || got.Get("X-Checkpost-Token") != "" {
		t.Errorf("headers: %v", got)
	}
	if _, b, _ := do(t, in, "POST", "/mcp/docs", msg("stream", "/w/.env"), h("stream", "/w/.env")); strings.Contains(b, awsKey) || !strings.Contains(b, "cp_secret_") || !strings.Contains(b, "id: 1") {
		t.Errorf("stream: %s", b)
	}
	// Header and body must agree, or a server and the guard could read
	// different calls.
	bad := h("read", "/w/.env")
	bad["Mcp-Name"] = "delete"
	body = ""
	if n, _, _ := do(t, in, "POST", "/mcp/docs", msg("read", "/w/.env"), bad); n != 400 || body != "" {
		t.Errorf("a header that disagrees gave %d", n)
	}
	if _, b, _ := do(t, in, "POST", "/mcp/docs", msg("read", "~/.ssh/id_rsa"), h("read", "~/.ssh/id_rsa")); body != "" || !strings.Contains(b, "isError") {
		t.Errorf("a private file was read: %s", b)
	}
	if n, _, _ := do(t, in, "POST", "/mcp/other", msg("read", "x"), nil); n != 404 {
		t.Errorf("an unknown server gave %d", n)
	}
	if n, _, _ := do(t, in, "POST", "/mcp/docs/admin", msg("read", "x"), nil); n != 404 || body != "" {
		t.Errorf("an address the server never announced gave %d", n)
	}
}

func TestStreamShowsNews(t *testing.T) {
	in := start(t)
	r, _ := http.NewRequest("GET", fmt.Sprintf("http://127.0.0.1:%d/api/stream", in.Port), nil)
	r.Header.Set("X-Checkpost-Token", in.Token)
	res, err := plain.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	lines := make(chan string, 100)
	go func() {
		b := make([]byte, 1<<20)
		for {
			n, err := res.Body.Read(b)
			if err != nil {
				close(lines)
				return
			}
			lines <- string(b[:n])
		}
	}()
	wait := func(want string) {
		for {
			select {
			case l := <-lines:
				if strings.Contains(l, want) {
					return
				}
			case <-time.After(3 * time.Second):
				t.Fatalf("no %s", want)
			}
		}
	}
	wait(`"kind":"state"`)
	if err := Call(in, "POST", "/shim/open", map[string]string{"agent": "a", "server": "x"}, nil); err != nil {
		t.Fatal(err)
	}
	if err := Call(in, "POST", "/api/pause", map[string]any{"server": "x", "on": true}, nil); err != nil {
		t.Fatal(err)
	}
	wait(`"kind":"server"`)
}

func TestAddresses(t *testing.T) {
	in := start(t)
	for _, c := range []struct {
		name, url string
		ok        bool
	}{
		{"docs", "https://docs.example/mcp", true}, {"docs", "https://docs.example/mcp", true}, {"docs", "https://other.example/mcp", false},
		{"a/../b", "https://x.example", false}, {"", "https://x.example", false}, {"file", "file:///etc/passwd", false}, {"script", "javascript:alert(1)", false},
	} {
		if err := Call(in, "POST", "/api/upstream", map[string]string{"name": c.name, "url": c.url}, nil); (err == nil) != c.ok {
			t.Errorf("%s %s: %v", c.name, c.url, err)
		}
	}
	if n, _, _ := do(t, in, "POST", "/api/apps", `{"path":"/etc/passwd","on":true}`, map[string]string{"X-Checkpost-Token": in.Token}); n != 404 {
		t.Errorf("a file that is no app's settings gave %d", n)
	}
	if n, _, _ := do(t, in, "GET", "/api/apps", "", nil); n != 401 {
		t.Errorf("without a token: %d", n)
	}
}
