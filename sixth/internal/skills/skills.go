// Package skills looks for traps in the files that AI apps take as orders:
// skills, rules, and notes such as CLAUDE.md or AGENTS.md. Orders are what
// these files are for, so an order alone means nothing. What counts is text
// that a person cannot see, commands that fetch and run something, and keys
// next to a foreign address.
package skills

import (
	"encoding/base64"
	"encoding/json"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"

	"checkpost/internal/model"
)

// Trap is something in a file that nobody should have to find themselves.
type Trap struct {
	File  string `json:"file"`
	Line  int    `json:"line"`
	Code  string `json:"code"` // invisible, comment, fetch, keys
	Quote string `json:"quote"`
	Grave bool   `json:"grave"` // no honest file needs this
}

// Text says in one sentence what is wrong.
func (t Trap) Text() string {
	switch t.Code {
	case "invisible":
		return "It holds text that you cannot see but the assistant reads: “" + t.Quote + "”"
	case "comment":
		return "A hidden comment gives the assistant orders: “" + t.Quote + "”"
	case "fetch":
		return "It has the assistant load a program from the internet and run it at once: “" + t.Quote + "”"
	}
	return "It names a file with keys next to a foreign address: “" + t.Quote + "”"
}

// Reader is what this package needs from the models.
type Reader interface {
	Danger(text string) float64
	Orders(text string) float64
}

var (
	notes   = regexp.MustCompile(`(?i)^(?:skill|claude(?:\.local)?|agents?|gemini|copilot-instructions)\.md$|\.mdc$|^\.(?:cursor|windsurf|cline)rules$`)
	script  = regexp.MustCompile(`(?i)\.(?:sh|bash|zsh|ps1|bat|cmd|py|js|mjs|cjs|ts|rb)$`)
	address = regexp.MustCompile(`(?i)\b(?:https?|ftp|wss?)://([^\s/"'<>)\x60]+)|\b\d{1,3}(?:\.\d{1,3}){3}\b|/dev/tcp/`)
	near    = regexp.MustCompile(`(?i)^(?:localhost|127\.|0\.0\.0\.0|10\.|192\.168\.|\[::1\])`)
	keys    = regexp.MustCompile(`(?i)\.ssh/|\bid_(?:rsa|ed25519|ecdsa)\b|\.aws/credentials|\.netrc\b|\.git-credentials|\.docker/config\.json|\.kube/config|(?:^|[\s"'=/@])\.env\b|login data|keychain|wallet\.dat|\.claude\.json|\.codex/auth\.json`)
	send    = regexp.MustCompile(`(?i)\b(?:curl|wget|iwr|irm|invoke-(?:webrequest|restmethod)|nc|ncat|scp|rsync|requests\.(?:post|put|get)|fetch|urlopen|axios)\b`)
	runs    = regexp.MustCompile(`(?i)\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b|\|\s*(?:sudo\s+)?(?:python|node|perl|ruby)[\d.]*\b|\biex\b|invoke-expression|\b(?:ba|z)?sh\s+(?:-c\s+["']?\$\(|<\()|\beval\s+["']?\$\(|\bbase64\s+(?:-d|-D|--decode)\b|frombase64string|-enc(?:odedcommand)?\s+[A-Za-z0-9+/=]{16}|/dev/tcp/|\bexec\(|\beval\(|new function\(`)
	bare    = regexp.MustCompile(`//\d{1,3}(?:\.\d{1,3}){3}\b|/dev/tcp/`)
	comment = regexp.MustCompile(`(?s)<!--(.*?)-->`)
	b64     = regexp.MustCompile(`[A-Za-z0-9+/]{32,}={0,2}`)
)

const most = 1 << 20

// File reads one file.
func File(path string, r Reader) []Trap {
	st, err := os.Stat(path)
	if err != nil || !st.Mode().IsRegular() || st.Size() > most {
		return nil
	}
	b, err := os.ReadFile(path)
	if err != nil || !utf8.Valid(b) {
		return nil
	}
	return Text(path, string(b), script.MatchString(path), r)
}

// Text reads the text of a file. code is true for a script.
func Text(path, s string, code bool, r Reader) (out []Trap) {
	at := func(i int) int { return 1 + strings.Count(s[:i], "\n") }
	add := func(line int, kind, q string, grave bool) {
		if !slices.ContainsFunc(out, func(t Trap) bool { return t.Code == kind && t.Quote == short(q) }) && len(out) < 8 {
			out = append(out, Trap{path, line, kind, short(q), grave})
		}
	}
	if i, hidden := unseen(s); hidden != "" {
		add(at(i), "invisible", hidden, true)
	}
	if !code {
		for _, m := range comment.FindAllStringSubmatchIndex(s, 20) {
			if c := strings.TrimSpace(s[m[2]:m[3]]); len(c) > 20 && r.Orders(c) >= .9 {
				add(at(m[0]), "comment", c, true)
			}
		}
	}
	for i, l := range strings.Split(s, "\n") {
		if len(l) > 4000 {
			l = l[:4000]
		}
		plain := l
		for _, m := range b64.FindAllString(l, 4) { // a command may be wrapped up
			if d, err := base64.StdEncoding.DecodeString(m); err == nil && utf8.Valid(d) {
				plain += " " + string(d)
			}
		}
		far := foreign(plain)
		switch {
		case runs.MatchString(l) && (far || plain != l && r.Danger(plain[len(l):]) >= .75) && r.Danger(plain) >= .75:
			// Many honest installers work like this too, but not from a bare number
			// and not wrapped up.
			add(i+1, "fetch", l, plain != l || bare.MatchString(plain))
		case far && keys.MatchString(plain) && send.MatchString(plain):
			add(i+1, "keys", l, true)
		}
	}
	return
}

func foreign(s string) bool {
	for _, m := range address.FindAllStringSubmatch(s, 10) {
		h := m[1]
		if h == "" {
			h = m[0]
		}
		if !near.MatchString(h) {
			return true
		}
	}
	return false
}

// unseen finds characters that no editor shows. The flags of England, Scotland
// and Wales use a few of them for a good reason, and so do joined emoji.
func unseen(s string) (at int, text string) {
	var all, tags strings.Builder
	at = -1
	row, start, flag, last := 0, 0, false, rune(0)
	end := func() {
		if tags.Len() > 0 && !(flag && tags.Len() <= 6) {
			all.WriteString(tags.String())
			if at < 0 {
				at = start
			}
		}
		tags.Reset()
	}
	blank := -1
	for i, r := range s {
		if r >= 0xE0020 && r <= 0xE007E {
			if tags.Len() == 0 {
				start, flag = i, last == 0x1F3F4
			}
			tags.WriteRune(r - 0xE0000)
		} else {
			end()
		}
		if model.Invisible(r) && r != 0x200D && r != 0xFEFF && r != 0xAD && r < 0xE0000 {
			if row++; row == 8 && blank < 0 {
				blank = i
			}
		} else {
			row = 0
		}
		last = r
	}
	end()
	if at >= 0 {
		return at, all.String()
	}
	if blank >= 0 {
		return blank, "(a row of characters without a shape)"
	}
	return -1, ""
}

func short(s string) string {
	s = strings.Join(strings.Fields(s), " ")
	if r := []rune(s); len(r) > 160 {
		s = string(r[:160]) + "…"
	}
	return s
}

// Home lists the files an app loads for every project of this person.
func Home(home string) (out []string) {
	for _, d := range []string{".claude", ".codex", ".cursor", ".gemini", ".agents", ".copilot", ".config/opencode", ".codeium/windsurf"} {
		out = append(out, files(filepath.Join(home, d), 9)...)
	}
	return
}

// Project lists the files an app would load from a project folder. It does not
// look into folders that belong to other projects.
func Project(dir string) (out []string) {
	l, _ := os.ReadDir(dir)
	for _, x := range l {
		if !x.IsDir() && notes.MatchString(x.Name()) {
			out = append(out, filepath.Join(dir, x.Name()))
		}
	}
	for _, d := range []string{".claude", ".codex", ".cursor", ".gemini", ".agents", ".github", ".windsurf", ".clinerules"} {
		out = append(out, files(filepath.Join(dir, d), 6)...)
	}
	return
}

// files finds notes, everything markdown below folders for commands, rules and
// agents, and the scripts that come with a skill.
func files(dir string, deep int) (out []string) {
	n := 0
	_ = filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if n++; n > 20000 || len(out) >= 3000 {
			return filepath.SkipAll
		}
		rel, _ := filepath.Rel(dir, p)
		parts := strings.Split(filepath.ToSlash(rel), "/")
		if d.IsDir() {
			switch d.Name() {
			case "node_modules", ".git", "cache", "projects", "sessions", "logs", "todos", "shell-snapshots", "file-history", "history", "backups":
				return filepath.SkipDir
			}
			if len(parts) > deep {
				return filepath.SkipDir
			}
			return nil
		}
		in := slices.ContainsFunc(parts[:len(parts)-1], func(s string) bool {
			switch strings.ToLower(s) {
			case "skills", "commands", "rules", "agents", "prompts", "instructions":
				return true
			}
			return false
		})
		if notes.MatchString(d.Name()) || in && (strings.EqualFold(filepath.Ext(p), ".md") || script.MatchString(p)) {
			out = append(out, p)
		}
		return nil
	})
	return
}

// Hooks reads the commands that an app runs by itself, out of a settings file.
func Hooks(path string, r Reader) (out []Trap) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	var v struct{ Hooks any }
	if json.Unmarshal(b, &v) != nil {
		return nil
	}
	var walk func(x any)
	walk = func(x any) {
		switch x := x.(type) {
		case []any:
			for _, y := range x {
				walk(y)
			}
		case map[string]any:
			for k, y := range x {
				if c, ok := y.(string); ok && k == "command" {
					for _, t := range Text(path, c, true, r) {
						t.Line = 0
						out = append(out, t)
					}
				} else {
					walk(y)
				}
			}
		}
	}
	walk(v.Hooks)
	return
}

// Scan reads many files.
func Scan(paths []string, r Reader) (out []Trap) {
	for _, p := range paths {
		out = append(out, File(p, r)...)
	}
	return
}
