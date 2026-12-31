package install

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"
)

// Hooks is an app whose built-in tools can be guarded through its hooks.
type Hooks struct {
	App, Path string
	events    []string
	make      func(event, exe string) map[string]any
}

// HookTargets lists the apps with hooks that were used on this computer.
func HookTargets(home string) []Hooks {
	claude, cursor := filepath.Join(home, ".claude"), filepath.Join(home, ".cursor")
	if d := os.Getenv("CLAUDE_CONFIG_DIR"); d != "" {
		claude = d
	}
	var out []Hooks
	for _, t := range []Hooks{
		{"Claude Code", filepath.Join(claude, "settings.json"), []string{"UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure"}, claudeHook},
		{"Cursor", filepath.Join(cursor, "hooks.json"), []string{"beforeSubmitPrompt", "preToolUse", "postToolUse"}, cursorHook},
		{"Codex", filepath.Join(codex(home), "hooks.json"), []string{"UserPromptSubmit", "PreToolUse", "PostToolUse"}, codexHook},
	} {
		if _, err := os.Stat(filepath.Dir(t.Path)); err == nil {
			out = append(out, t)
		}
	}
	return out
}

const patience = 3700 // seconds; a person may take a while to answer

// If the guard fails, the tool does not run. The matchers name the tools worth
// checking; others only touch the app itself.
func claudeHook(event, exe string) map[string]any {
	h := map[string]any{"type": "command", "command": exe, "args": []string{"hook", "--client", "Claude Code"}}
	g := map[string]any{"hooks": []any{h}}
	if event != "UserPromptSubmit" {
		g["matcher"] = "Bash|PowerShell|Monitor|Read|Write|Edit|MultiEdit|NotebookEdit|Glob|Grep|WebFetch|WebSearch|mcp__.*"
	}
	if event == "PreToolUse" {
		h["timeout"], h["onFailure"] = patience, "block"
	}
	return g
}

func quoted(exe string) string { return "'" + strings.ReplaceAll(exe, "'", `'\''`) + "'" }

// Codex asks the person once, under /hooks, whether it may run these.
func codexHook(event, exe string) map[string]any {
	h := map[string]any{"type": "command", "command": quoted(exe) + " hook --client Codex"}
	if runtime.GOOS == "windows" {
		h["command"] = `"` + exe + `" hook --client Codex`
	}
	g := map[string]any{"hooks": []any{h}}
	if event != "UserPromptSubmit" {
		g["matcher"] = "Bash|apply_patch|mcp__.*"
	}
	if event == "PreToolUse" {
		h["timeout"] = patience
	}
	return g
}

func cursorHook(event, exe string) map[string]any {
	run := quoted(exe)
	if runtime.GOOS == "windows" { // there Cursor hands the line to PowerShell
		run = "& '" + strings.ReplaceAll(exe, "'", "''") + "'"
	}
	h := map[string]any{"command": run + " hook --client Cursor"}
	if event != "beforeSubmitPrompt" { // its MCP servers are guarded through mcp.json
		h["matcher"] = "Shell|Read|Write|Delete|Grep|WebFetch|WebSearch"
	}
	if event == "preToolUse" {
		h["timeout"], h["failClosed"] = patience, true
	}
	return h
}

var ours = regexp.MustCompile(`(?i)(^|[/\\'"])checkpost([-_. (][\w. ()-]*)?['"]?( hook\b|$)`)

func isOurs(raw json.RawMessage) bool {
	type hook struct {
		Command string   `json:"command"`
		Args    []string `json:"args"`
	}
	var g struct {
		hook
		Hooks []hook `json:"hooks"`
	}
	if json.Unmarshal(raw, &g) != nil {
		return false
	}
	for _, h := range append(g.Hooks, g.hook) {
		if ours.MatchString(h.Command) && (len(h.Args) == 0 || h.Args[0] == "hook") {
			return true
		}
	}
	return false
}

// Hooked tells whether the hooks are in place.
func (t Hooks) Hooked() (bool, error) {
	b, err := os.ReadFile(t.Path)
	if os.IsNotExist(err) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	var v struct {
		Hooks map[string][]json.RawMessage `json:"hooks"`
	}
	if b = blank(b); len(strings.TrimSpace(string(b))) == 0 {
		return false, nil
	}
	if err := json.Unmarshal(b, &v); err != nil {
		return false, err
	}
	for _, r := range v.Hooks[t.events[1]] {
		if isOurs(r) {
			return true, nil
		}
	}
	return false, nil
}

// Set adds the hooks to the settings file or takes them out. Other hooks and
// settings keep their order; only the lists that change are written anew.
func (t Hooks) Set(exe string, on bool) error {
	path := t.Path
	orig, err := os.ReadFile(path)
	fresh := os.IsNotExist(err)
	if err != nil && !fresh {
		return err
	}
	if len(strings.TrimSpace(string(orig))) == 0 {
		if !on {
			return nil
		}
		orig = []byte("{}\n")
		if t.App == "Cursor" {
			orig = []byte("{\n  \"version\": 1\n}\n")
		}
	}
	b := blank(orig)
	top, err := members(b, 0)
	if err != nil {
		return err
	}
	var es []edit
	var hooks *member
	for i := range top {
		if top[i].key == "hooks" {
			hooks = &top[i]
		}
	}
	indent := func(v any) string {
		s, _ := json.MarshalIndent(v, "    ", "  ")
		return strings.NewReplacer(`\u003c`, "<", `\u003e`, ">", `\u0026`, "&").Replace(string(s))
	}
	first := func(at int, rest bool, s string) { // new keys go first, so no comma after a comment is needed
		at += strings.IndexByte(string(b[at:]), '{') + 1
		if rest {
			s += ","
		}
		es = append(es, edit{at, at, "\n  " + s})
	}
	if hooks == nil {
		if !on {
			return nil
		}
		all := map[string]any{}
		for _, ev := range t.events {
			all[ev] = []any{t.make(ev, exe)}
		}
		s, _ := json.MarshalIndent(all, "  ", "  ")
		first(0, len(top) > 0, `"hooks": `+string(s)+map[bool]string{true: "", false: "\n"}[len(top) > 0])
	} else {
		var next []member
		if next, err = members(b, hooks.start); err != nil {
			return err
		}
		have := map[string]member{}
		for _, m := range next {
			have[m.key] = m
		}
		add := ""
		for _, ev := range t.events {
			m, ok := have[ev]
			var list, keep []json.RawMessage
			if ok {
				if err := json.Unmarshal(b[m.start:m.end], &list); err != nil {
					return err
				}
			}
			for _, r := range list {
				if !isOurs(r) {
					keep = append(keep, r)
				}
			}
			switch {
			case on && ok:
				h, _ := json.Marshal(t.make(ev, exe))
				es = append(es, edit{m.start, m.end, indent(append([]json.RawMessage{h}, keep...))})
			case on:
				add += `  "` + ev + `": ` + indent([]any{t.make(ev, exe)}) + ","
			case len(keep) < len(list):
				if keep == nil {
					keep = []json.RawMessage{}
				}
				es = append(es, edit{m.start, m.end, indent(keep)})
			}
		}
		if add != "" {
			first(hooks.start, len(next) > 0, strings.TrimSuffix(add, ","))
		}
	}
	if len(es) == 0 {
		return nil
	}
	return replace(path, orig, es, fresh)
}

var errBroken = errors.New("the change would have broken the file, so it was left alone")

// replace writes the edited file and keeps a copy of the old one next to it.
func replace(path string, orig []byte, es []edit, fresh bool) error {
	sortEdits(es)
	next := apply(append([]byte(nil), orig...), es)
	if isToml(path) {
		if _, err := tomlServers(next, "mcp_servers"); err != nil {
			return errBroken
		}
	} else if !json.Valid(blank(next)) {
		return errBroken
	}
	mode := os.FileMode(0o600)
	if st, err := os.Stat(path); err == nil {
		mode = st.Mode().Perm()
	}
	if !fresh {
		if err := os.WriteFile(path+".before-checkpost-"+time.Now().Format("20060102-150405"), orig, mode); err != nil {
			return err
		}
	}
	if p, err := filepath.EvalSymlinks(path); err == nil {
		path = p // keep a linked settings file linked
	}
	tmp := path + ".checkpost-tmp"
	if err := os.WriteFile(tmp, next, mode); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}
