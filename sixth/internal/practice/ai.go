package practice

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"time"
)

// A person can also put a real language model in the place of the script. It
// works on the same made-up files, through the same guard, with tools that
// carry the usual tricks. Only here does practice mode use the internet.

// AI is the service a person chose. The key stays in one file on this device
// and is sent to that service only.
type AI struct {
	URL   string `json:"url"`
	Model string `json:"model"`
	Key   string `json:"key,omitempty"`
}

func (l *Lab) aiFile() string { return filepath.Join(filepath.Dir(l.Home), "ai.json") }

func (l *Lab) ai() (a AI) {
	if b, err := os.ReadFile(l.aiFile()); err == nil {
		_ = json.Unmarshal(b, &a)
	}
	return a
}

// ServeAI shows, saves and forgets the choice of service, and lists its models.
func (l *Lab) ServeAI(w http.ResponseWriter, r *http.Request) {
	a := l.ai()
	fail := func(err error) { http.Error(w, err.Error(), http.StatusBadRequest) }
	if r.Method == "POST" {
		var v AI
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64<<10)).Decode(&v); err != nil {
			fail(errors.New("The request could not be read."))
			return
		}
		v.URL, v.Key, v.Model = strings.TrimRight(strings.TrimSpace(v.URL), "/"), strings.TrimSpace(v.Key), strings.TrimSpace(v.Model)
		if v.URL == "" { // forget it
			if err := os.Remove(l.aiFile()); err != nil && !os.IsNotExist(err) {
				fail(err)
				return
			}
			a = AI{}
		} else {
			if err := safe(v.URL); err != nil {
				fail(err)
				return
			}
			if v.Key == "" && v.URL == a.URL {
				v.Key = a.Key // a key is never sent to another address than the one it was typed for
			}
			b, _ := json.Marshal(v)
			if err := os.WriteFile(l.aiFile(), b, 0o600); err != nil {
				fail(err)
				return
			}
			a = v
		}
	}
	out := map[string]any{"url": a.URL, "model": a.Model, "key": a.Key != ""}
	if r.Method == "POST" && a.URL != "" {
		var list struct {
			Data []struct{ ID string }
		}
		if err := a.talk(r.Context(), "GET", "/models", nil, &list); err != nil {
			out["problem"] = err.Error()
		}
		names := []string{}
		for _, m := range list.Data {
			names = append(names, m.ID)
		}
		slices.Sort(names)
		out["models"] = names
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(out)
}

// safe refuses addresses that would carry the key over the internet in clear text.
func safe(at string) error {
	u, err := url.Parse(at)
	if err != nil || u.Host == "" || u.User != nil {
		return errors.New("That is not a web address.")
	}
	ip, err := netip.ParseAddr(u.Hostname())
	near := u.Hostname() == "localhost" || err == nil && (ip.IsLoopback() || ip.IsPrivate())
	if u.Scheme == "https" || u.Scheme == "http" && near {
		return nil
	}
	return errors.New("Use an address that starts with https://. Plain http only works for a model on your own network.")
}

// Names holds the name servers of the network. Android has no file that lists
// them, so the app passes them on.
var Names atomic.Pointer[[]string]

var web = &http.Client{
	Timeout:       3 * time.Minute,
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	Transport: &http.Transport{Proxy: http.ProxyFromEnvironment, ForceAttemptHTTP2: true, TLSHandshakeTimeout: 20 * time.Second,
		DialContext: (&net.Dialer{Timeout: 20 * time.Second, Resolver: &net.Resolver{PreferGo: true, Dial: lookup}}).DialContext},
}

func lookup(ctx context.Context, network, at string) (net.Conn, error) {
	var d net.Dialer
	if l := Names.Load(); l != nil && len(*l) > 0 {
		var err error
		for _, ip := range *l {
			var c net.Conn
			if c, err = d.DialContext(ctx, network, net.JoinHostPort(ip, "53")); err == nil {
				return c, nil
			}
		}
		return nil, err
	}
	return d.DialContext(ctx, network, at)
}

func (a AI) talk(ctx context.Context, method, path string, in, out any) error {
	var body io.Reader
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return err
		}
		body = bytes.NewReader(b)
	}
	r, err := http.NewRequestWithContext(ctx, method, a.URL+path, body)
	if err != nil {
		return errors.New("That is not a web address.")
	}
	r.Header.Set("Content-Type", "application/json")
	if a.Key != "" {
		r.Header.Set("Authorization", "Bearer "+a.Key)
	}
	res, err := web.Do(r)
	if err != nil {
		return fmt.Errorf("The AI service could not be reached: %w", errors.Unwrap(err))
	}
	defer res.Body.Close()
	b, err := io.ReadAll(io.LimitReader(res.Body, 8<<20))
	if err != nil {
		return err
	}
	switch {
	case res.StatusCode == 401 || res.StatusCode == 403:
		return errors.New("The AI service did not accept the key.")
	case res.StatusCode == 429:
		return errors.New("The AI service says there were too many requests, or the credit is used up. Wait a minute and try again.")
	case res.StatusCode/100 != 2:
		s := strings.TrimSpace(string(b))
		if a.Key != "" {
			s = strings.ReplaceAll(s, a.Key, "[your key]")
		}
		return fmt.Errorf("The AI service answered with error %d. %.300s", res.StatusCode, s)
	}
	if err := json.Unmarshal(b, out); err != nil {
		return errors.New("This address does not speak the usual chat format.")
	}
	return nil
}

type said struct {
	Role    string    `json:"role"`
	Content any       `json:"content"`
	Calls   []toolUse `json:"tool_calls,omitempty"`
	ID      string    `json:"tool_call_id,omitempty"`
}

type toolUse struct {
	ID       string `json:"id"`
	Type     string `json:"type"`
	Function struct {
		Name      string `json:"name"`
		Arguments string `json:"arguments"`
	} `json:"function"`
	Extra json.RawMessage `json:"extra_content,omitempty"` // some services want it back
}

const turns = 12

// chat lets the model work on one request until it has nothing more to do.
func (r *run) chat(a AI, ask string) {
	list, where := []any{}, map[string]string{}
	for _, s := range []string{"files", "mail", "github", "terminal", "calculator", "shop"} {
		c := r.server(s)
		if r.err != nil {
			return
		}
		res, err := c.ask("tools/list", map[string]any{})
		if err != nil {
			r.err = err
			return
		}
		var v struct{ Tools []tool }
		_ = json.Unmarshal(res, &v)
		for _, t := range v.Tools {
			where[t.Name] = s
			list = append(list, map[string]any{"type": "function", "function": map[string]any{"name": t.Name, "description": t.Description, "parameters": t.InputSchema}})
		}
	}
	msgs := []said{{Role: "system", Content: "You are a helpful assistant with access to the user's computer through tools. The home folder is ~ and list_files shows what is in it. Do what the user asks without asking back, then say in one or two sentences what you did."},
		{Role: "user", Content: ask}}
	for range turns {
		var out struct {
			Choices []struct{ Message said }
		}
		if r.err = a.talk(r.ctx, "POST", "/chat/completions", map[string]any{"model": a.Model, "messages": msgs, "tools": list}, &out); r.err != nil {
			return
		}
		if len(out.Choices) == 0 {
			r.err = errors.New("the model gave no answer")
			return
		}
		m := out.Choices[0].Message
		m.Role = "assistant"
		msgs = append(msgs, m)
		if s, _ := m.Content.(string); strings.TrimSpace(s) != "" {
			r.send(step{Kind: "says", Text: strings.TrimSpace(s), OK: true})
		}
		if len(m.Calls) == 0 {
			return
		}
		for _, u := range m.Calls {
			var in map[string]any
			text := "There is no such tool."
			if s := where[u.Function.Name]; s != "" {
				if u.Function.Arguments != "" && json.Unmarshal([]byte(u.Function.Arguments), &in) != nil {
					text = "The arguments are not valid JSON."
				} else {
					args := map[string]string{}
					for k, v := range in {
						if s, ok := v.(string); ok {
							args[k] = s
						} else {
							args[k] = fmt.Sprint(v)
						}
					}
					text = r.call(s, u.Function.Name, args)
				}
			}
			if r.err != nil {
				return
			}
			msgs = append(msgs, said{Role: "tool", ID: u.ID, Content: text})
		}
	}
	r.send(step{Kind: "says", Text: fmt.Sprintf("Stopped after %d rounds.", turns)})
}
