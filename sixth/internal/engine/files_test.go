package engine

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func TestDamagedFiles(t *testing.T) {
	for _, junk := range []string{"", "\x00\x00\x00", "{\"ask_sec", "[]"} {
		dir := t.TempDir()
		path := filepath.Join(dir, "config.json")
		e, err := New(dir, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		c := e.Config()
		c.Rules = []Rule{{Server: "bank", Action: "block"}}
		for range 2 {
			if err := e.SetConfig(c); err != nil {
				t.Fatal(err)
			}
		}
		if err := os.WriteFile(path, []byte(junk), 0o600); err != nil {
			t.Fatal(err)
		}
		if e, err = New(dir, nil, nil); err != nil {
			t.Fatalf("%q stops the guard: %v", junk, err)
		}
		if r := e.Config().Rules; len(r) != 1 || r[0].Server != "bank" {
			t.Errorf("%q: the rules are lost: %v", junk, r)
		}
		if !strings.Contains(string(e.State()), "was damaged") {
			t.Errorf("%q: the person is not told", junk)
		}
		if b, _ := os.ReadFile(path + ".damaged"); string(b) != junk {
			t.Errorf("%q: the damaged file was not kept", junk)
		}
		if e, err = New(dir, nil, nil); err != nil || e.damage != "" || len(e.Config().Rules) != 1 {
			t.Errorf("%q: the next start is not normal: %v %q", junk, err, e.damage)
		}
		os.Remove(path + ".bak")
		os.WriteFile(path, []byte("{"), 0o600)
		os.WriteFile(filepath.Join(dir, "state.json"), []byte("{"), 0o600)
		if e, err = New(dir, nil, nil); err != nil || e.Config().AskSeconds != DefaultConfig().AskSeconds || !strings.Contains(e.damage, "state.json") {
			t.Errorf("without an earlier version: %v", err)
		}
	}
}

func TestSettingsSavedAtOnce(t *testing.T) {
	dir := t.TempDir()
	e, err := New(dir, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for i := range 40 {
		wg.Go(func() {
			c := e.Config()
			c.AskSeconds = 10 + i
			if err := e.SetConfig(c); err != nil {
				t.Error(err)
			}
		})
	}
	wg.Wait()
	c, note, err := ReadConfig(dir)
	if err != nil || note != "" || c.AskSeconds != e.Config().AskSeconds {
		t.Errorf("the disk has %d, in use is %d %s %v", c.AskSeconds, e.Config().AskSeconds, note, err)
	}
}

// Many calls and answers at the same moment must each keep their own text.
func TestManyAtOnce(t *testing.T) {
	e := fresh(t)
	answer(t, e, "block")
	var wg sync.WaitGroup
	for a := range 8 {
		wg.Go(func() {
			c := e.Connect(fmt.Sprintf("a%d", a), "app", fmt.Sprintf("s%d", a%3))
			for i := range 12 {
				want := fmt.Sprintf("page %d of book %d", i, a)
				o, r := round(t, e, c, i+1, "read_page", map[string]any{"page": want}, want)
				if !strings.Contains(string(o.Forward), want) || !strings.Contains(string(r.Forward), want) {
					t.Errorf("%s was lost or mixed up", want)
				}
			}
		})
	}
	wg.Wait()
}

// An odd value written by hand is not damage: the rules next to it stay.
func TestHandWrittenSettings(t *testing.T) {
	for in, want := range map[string]int{"2": 2, "0": DefaultConfig().AskSeconds, "-5": DefaultConfig().AskSeconds} {
		dir := t.TempDir()
		os.WriteFile(filepath.Join(dir, "config.json"), []byte(`{"ask_seconds":`+in+`,"rules":[{"server":"bank","action":"block"}]}`), 0o600)
		e, err := New(dir, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		if c := e.Config(); c.AskSeconds != want || len(c.Rules) != 1 || e.damage != "" {
			t.Errorf("%s: %d seconds, %d rules, %q", in, c.AskSeconds, len(c.Rules), e.damage)
		}
	}
}
