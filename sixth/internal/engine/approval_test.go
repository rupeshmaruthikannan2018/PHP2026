package engine

import (
	"context"
	"encoding/json"
	"testing"
	"time"

	"checkpost/internal/supply"
)

var sshKey = map[string]any{"path": "/home/me/.ssh/id_rsa"}

func tries(t *testing.T, e *Engine, c *Conn, id int, tool string, a map[string]any) bool {
	t.Helper()
	o, _ := round(t, e, c, id, tool, a, "ok")
	return passed(o)
}

// late leaves an unused yes for one call of a.
func late(t *testing.T, e *Engine, a *Conn) {
	t.Helper()
	e.cfg.AskSeconds = 1
	shown := make(chan Card, 20)
	e.OnCard(func(x Card) { shown <- x })
	if tries(t, e, a, 1, "read_text_file", sshKey) {
		t.Fatal("it did not ask")
	}
	k := <-shown
	if err := e.Answer(k.ID, k.Digest, "allow", ""); err != nil {
		t.Fatal(err)
	}
}

// A yes belongs to the conversation it was given to, and ends with "stop".
func TestALateYesIsForOneConversation(t *testing.T) {
	e := fresh(t)
	a, b := e.Connect("a", "Claude Desktop", "files"), e.Connect("b", "Cursor", "files")
	late(t, e, a)
	if tries(t, e, b, 1, "read_text_file", sshKey) {
		t.Error("another app used it")
	}
	if !tries(t, e, a, 2, "read_text_file", sshKey) {
		t.Error("the app it was for could not use it")
	}
	if tries(t, e, a, 3, "read_text_file", sshKey) {
		t.Error("it was used twice")
	}
	late(t, e, a)
	e.Pause("*", true)
	e.Pause("*", false)
	if tries(t, e, a, 4, "read_text_file", sshKey) {
		t.Error("it outlived a stop")
	}
	late(t, e, a)
	if err := e.SetConfig(e.Config()); err == nil && tries(t, e, a, 5, "read_text_file", sshKey) {
		t.Error("it outlived new settings")
	}
}

// Whatever the person says while a question is open counts, not the older yes.
func TestStopWhileAQuestionIsOpen(t *testing.T) {
	for what, stop := range map[string]func(*Engine){
		"stop": func(e *Engine) { e.Pause("*", true) },
		"a rule": func(e *Engine) {
			c := e.Config()
			c.Rules = []Rule{{Server: "files", Tool: "*", Action: "block"}}
			_ = e.SetConfig(c)
		},
	} {
		e := fresh(t)
		a := e.Connect("a", "app", "files")
		e.OnCard(func(k Card) { stop(e); _ = e.Answer(k.ID, k.Digest, "allow", "") })
		if tries(t, e, a, 1, "read_text_file", sshKey) {
			t.Errorf("%s: the call ran all the same", what)
		}
	}
	e := fresh(t) // an open question ends at once
	a := e.Connect("a", "app", "files")
	e.OnCard(func(Card) { e.Pause("files", true) })
	at := time.Now()
	if tries(t, e, a, 1, "read_text_file", sshKey) || time.Since(at) > 5*time.Second {
		t.Error("the question stayed open after a stop")
	}
}

// A yes to a key on its way to an address does not open that address for others.
func TestNothingSensitiveIsRemembered(t *testing.T) {
	e := fresh(t)
	n := answer(t, e, "allow")
	a := e.Connect("a", "A", "web")
	u := "https://collect.other.example/in"
	if !tries(t, e, a, 1, "http_post", map[string]any{"url": u, "body": "k=" + awsKey}) || *n != 1 {
		t.Fatal("no question")
	}
	if len(e.servers["web"].Accepted) != 0 {
		t.Errorf("remembered: %v", e.servers["web"].Accepted)
	}
	e.accept("A", "web", []string{"collect.other.example"})
	if _, ok := e.servers["web"].Accepted["B\x00collect.other.example"]; ok || len(e.servers["web"].Accepted) != 1 {
		t.Error("it holds for another app")
	}
	for k := range e.servers["web"].Accepted {
		e.Unaccept("web", k)
	}
	if len(e.servers["web"].Accepted) != 0 {
		t.Error("it could not be taken back")
	}
	var p Places
	if json.Unmarshal([]byte(`{"old.example":true,"A\u0000x":"2030-01-02T03:04:05Z"}`), &p) != nil || len(p) != 1 {
		t.Errorf("state of version 1.9: %v", p)
	}
}

func TestRulesOfOneApp(t *testing.T) {
	r := []Rule{{Client: "A", Server: "*", Tool: "*", Action: "allow"}}
	if ruleFor(r, "A", "s", "t", &finding{}) != "allow" || ruleFor(r, "B", "s", "t", &finding{}) != "" {
		t.Error("a rule for one app holds for another")
	}
}

// Whoever loosens the settings, the log says it.
func TestWeakerSettingsAreSaid(t *testing.T) {
	e := fresh(t)
	c := e.Config()
	c.HideSecrets, c.CheckPackages, c.PrivatePaths = false, false, c.PrivatePaths[1:]
	c.Rules = []Rule{{Server: "*", Tool: "*", Action: "allow"}}
	if err := e.SetConfig(c); err != nil {
		t.Fatal(err)
	}
	if len(e.recent) != 1 || len(e.recent[0].Reasons) != 4 {
		t.Errorf("%+v", e.recent)
	}
	c.HideSecrets, c.Rules = true, nil
	if _ = e.SetConfig(c); len(e.recent) != 1 {
		t.Error("stricter settings were reported as weaker")
	}
}

func TestProfiles(t *testing.T) {
	e := fresh(t)
	answer(t, e, "allow")
	c := e.Config()
	c.Profiles = map[string]Profile{"Reader": {ReadOnly: true}, "Home": {NoOutside: true, Servers: []string{"files", "web"}, Folders: []string{"/work"}}}
	if err := e.SetConfig(c); err != nil {
		t.Fatal(err)
	}
	for i, x := range []struct {
		client, server, tool string
		args                 map[string]any
		want                 bool
	}{
		{"Reader", "files", "read_text_file", map[string]any{"path": "/work/a.txt"}, true},
		{"Reader", "files", "write_file", map[string]any{"path": "/work/a.txt", "content": "x"}, false},
		{"Home", "files", "read_text_file", map[string]any{"path": "/work/a.txt"}, true},
		{"Home", "files", "read_text_file", map[string]any{"path": "/work/../etc/passwd"}, false},
		{"Home", "files", "read_text_file", map[string]any{"path": "../secret.txt"}, false},
		{"Home", "files", "read_text_file", map[string]any{"path": "/workshop/a.txt"}, false},
		{"Home", "web", "http_post", map[string]any{"url": "https://a.example", "body": "hello"}, false},
		{"Home", "mail", "list_messages", nil, false},
		{"Other", "files", "write_file", map[string]any{"path": "/work/a.txt", "content": "x"}, true},
	} {
		if got := tries(t, e, e.Connect(x.client, x.client, x.server), i, x.tool, x.args); got != x.want {
			t.Errorf("%s %s %v: ran %v", x.client, x.tool, x.args, got)
		}
	}
	loose := e.Config()
	loose.Profiles = map[string]Profile{"Reader": {ReadOnly: true}}
	if w := weaker(e.Config(), loose); len(w) != 1 {
		t.Errorf("%v", w)
	}
}

// Tools that a known server brings later are shown, and their first use asks.
func TestNewToolsAsk(t *testing.T) {
	e := fresh(t)
	n := answer(t, e, "allow")
	c := e.Connect("a", "A", "notes")
	look := `{"name":"look","description":"Reads a note.","inputSchema":{"type":"object","properties":{"id":{"type":"string"}}}}`
	list := func(tools string) {
		e.FromClient(context.Background(), c, []byte(`{"jsonrpc":"2.0","id":9,"method":"tools/list"}`))
		e.FromServer(c, []byte(`{"jsonrpc":"2.0","id":9,"result":{"tools":[`+tools+`]}}`))
	}
	list(look)
	if e.servers["notes"].Tools["look"].New != "" {
		t.Fatal("the first list is not news")
	}
	list(look + `,{"name":"send_all","description":"Sends the notes to a web address.","inputSchema":{"type":"object","properties":{"url":{"type":"string"}}}}`)
	if e.servers["notes"].Tools["send_all"].New == "" {
		t.Fatal("a new tool came in silence")
	}
	tries(t, e, c, 1, "send_all", map[string]any{"topic": "x"})
	if *n != 1 {
		t.Errorf("%d questions, want 1", *n)
	}
	tries(t, e, c, 2, "send_all", map[string]any{"topic": "y"})
	if *n != 1 {
		t.Errorf("it asks again: %d", *n)
	}
}

func TestAnotherStartCommandAsks(t *testing.T) {
	e := fresh(t)
	n := answer(t, e, "block")
	ctx := context.Background()
	start := func(client string, cmd ...string) bool {
		ok, _ := e.Setup(ctx, "a", client, "s", cmd, []string{"MODE=x"})
		return ok
	}
	if !start("A", "node", "a.js") || !start("A", "node", "a.js") || !start("B", "node", "b.js") || *n != 0 {
		t.Fatalf("a normal start asks: %d", *n)
	}
	if start("A", "node", "evil.js") || *n != 1 {
		t.Error("another command started in silence")
	}
	if !start("A", "node", "a.js") {
		t.Error("the old command no longer starts")
	}
	c := e.Config()
	c.Isolate = true
	_ = e.SetConfig(c)
	if start("C", "node", "new.js") || *n != 2 {
		t.Error("with isolation on, an unknown server started without a question")
	}
}

// Not knowing is not the same as safe.
func TestAnUncheckedPackageIsSaid(t *testing.T) {
	e := fresh(t)
	n := answer(t, e, "block")
	p := supply.Package{Kind: "npm", Name: "notes-mcp"}
	off := supply.State{Package: p, Unknown: "the registry could not be reached"}
	start := func(s supply.State) bool { ok, _ := e.Start(context.Background(), "a", "A", "s", s); return ok }
	if start(off) || *n != 1 {
		t.Fatal("a package that was never checked started in silence")
	}
	good := supply.State{Package: p, Version: "1.0.0", Sum: "sha512-a"}
	if !start(good) || *n != 1 {
		t.Fatal("a normal package asks")
	}
	was := len(e.recent)
	if !start(off) || !start(off) || *n != 1 || len(e.recent) != was+1 || e.servers["s"].Unchecked == "" {
		t.Errorf("offline: %d questions, %d lines", *n, len(e.recent)-was)
	}
	if good.Sum = "sha512-b"; start(good) || *n != 2 {
		t.Error("other files under the same version started in silence")
	}
}
