package install

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Codex keeps its servers in a TOML file, one table for each. This reads the
// tables and the few values that matter, with their positions, and skips the
// rest without understanding it.

type tomlServer struct {
	name string
	e    entry
	ms   []member // command, args and url
	note string   // why it cannot be changed
}

type toml struct {
	b  []byte
	at int
}

func isToml(path string) bool { return strings.HasSuffix(strings.ToLower(path), ".toml") }

var errToml = errors.New("the settings are not valid TOML")

// tomlServers lists the servers in the tables [key.NAME].
func tomlServers(b []byte, key string) ([]tomlServer, error) {
	p := &toml{b: b}
	if strings.HasPrefix(string(b), "\xef\xbb\xbf") {
		p.at = 3
	}
	var out []tomlServer
	by := map[string]int{}
	var table []string
	server := func(name string) *tomlServer {
		i, ok := by[name]
		if !ok {
			i = len(out)
			by[name], out = i, append(out, tomlServer{name: name})
		}
		return &out[i]
	}
	for {
		p.skip(true)
		if p.at >= len(b) {
			return out, nil
		}
		if b[p.at] == '[' {
			p.at++
			list := p.eat("[")
			k, err := p.key()
			if err != nil || !p.eat("]") || list && !p.eat("]") {
				return nil, p.fail()
			}
			if table = k; list {
				table = []string{""}
			}
			if len(table) == 2 && table[0] == key {
				server(table[1])
			}
		} else {
			k, err := p.key()
			if err != nil || !p.eat("=") {
				return nil, p.fail()
			}
			p.skip(false)
			start := p.at
			v, err := p.value()
			if err != nil {
				return nil, err
			}
			full := append(table[:len(table):len(table)], k...)
			switch {
			case len(full) < 2 && full[0] == key || len(full) == 2 && full[0] == key:
				// mcp_servers = {...} or name = {...}, all on one line
				if m, ok := v.(map[string]any); ok && len(full) == 1 {
					for n := range m {
						server(n).note = "written on one line, which Checkpost does not change; give it a table of its own"
					}
				} else if ok {
					server(full[1]).note = "written on one line, which Checkpost does not change; give it a table of its own"
				}
			case len(full) >= 3 && full[0] == key:
				s := server(full[1])
				field := strings.Join(full[2:], ".")
				switch field {
				case "command", "url":
					t, ok := v.(string)
					if !ok {
						return nil, p.fail()
					}
					if field == "url" {
						s.e.URL = t
					} else {
						s.e.Command = t
					}
					s.ms = append(s.ms, member{field, start, p.at})
				case "args":
					l, ok := v.([]any)
					if !ok {
						return nil, p.fail()
					}
					for _, x := range l {
						t, ok := x.(string)
						if !ok {
							return nil, p.fail()
						}
						s.e.Args = append(s.e.Args, t)
					}
					s.ms = append(s.ms, member{field, start, p.at})
				case "bearer_token_env_var", "env_http_headers", "http_headers_helper":
					s.fill("Authorization", "${"+field+"}")
				case "http_headers", "env":
					m, _ := v.(map[string]any)
					for k, x := range m {
						s.set(field, k, x)
					}
				default:
					if len(full) == 4 {
						s.set(full[2], full[3], v)
					}
				}
			}
		}
		// Nothing but a comment may follow on the same line.
		p.skip(false)
		if p.at < len(b) && b[p.at] != '\n' {
			return nil, p.fail()
		}
	}
}

func (s *tomlServer) set(table, k string, v any) {
	t, ok := v.(string)
	switch {
	case !ok:
	case table == "env":
		if s.e.Env == nil {
			s.e.Env = map[string]string{}
		}
		s.e.Env[k] = t
	case table == "http_headers":
		s.fill(k, t)
	case table == "env_http_headers":
		s.fill(k, "${"+t+"}")
	}
}

func (s *tomlServer) fill(k, v string) {
	if s.e.Headers == nil {
		s.e.Headers = map[string]string{}
	}
	s.e.Headers[k] = v
}

func (p *toml) fail() error {
	return fmt.Errorf("%w: line %d", errToml, 1+strings.Count(string(p.b[:min(p.at, len(p.b))]), "\n"))
}

// skip passes blanks and comments, and new lines if lines is set.
func (p *toml) skip(lines bool) {
	for p.at < len(p.b) {
		switch c := p.b[p.at]; {
		case c == ' ' || c == '\t' || c == '\r' || lines && c == '\n':
			p.at++
		case c == '#':
			for p.at < len(p.b) && p.b[p.at] != '\n' {
				p.at++
			}
		default:
			return
		}
	}
}

func (p *toml) eat(s string) bool {
	p.skip(false)
	if !strings.HasPrefix(string(p.b[p.at:min(len(p.b), p.at+len(s))]), s) {
		return false
	}
	p.at += len(s)
	return true
}

func bare(c byte) bool {
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_'
}

func (p *toml) key() (out []string, err error) {
	for {
		p.skip(false)
		if p.at >= len(p.b) {
			return nil, p.fail()
		}
		if c := p.b[p.at]; c == '"' || c == '\'' {
			s, err := p.str()
			if err != nil {
				return nil, err
			}
			out = append(out, s)
		} else {
			i := p.at
			for p.at < len(p.b) && bare(p.b[p.at]) {
				p.at++
			}
			if i == p.at {
				return nil, p.fail()
			}
			out = append(out, string(p.b[i:p.at]))
		}
		if !p.eat(".") {
			return out, nil
		}
	}
}

// value reads a string, a list or a table on one line. Numbers, dates and true
// or false come back as nil.
func (p *toml) value() (any, error) {
	if p.at >= len(p.b) {
		return nil, p.fail()
	}
	switch p.b[p.at] {
	case '"', '\'':
		return p.str()
	case '[':
		p.at++
		out := []any{}
		for {
			p.skip(true)
			if p.eat("]") {
				return out, nil
			}
			v, err := p.value()
			if err != nil {
				return nil, err
			}
			out = append(out, v)
			p.skip(true)
			if !p.eat(",") {
				if p.eat("]") {
					return out, nil
				}
				return nil, p.fail()
			}
		}
	case '{':
		p.at++
		out := map[string]any{}
		for {
			p.skip(true)
			if p.eat("}") {
				return out, nil
			}
			k, err := p.key()
			if err != nil || !p.eat("=") {
				return nil, p.fail()
			}
			p.skip(true)
			v, err := p.value()
			if err != nil {
				return nil, err
			}
			out[strings.Join(k, ".")] = v
			p.skip(true)
			if !p.eat(",") {
				if p.eat("}") {
					return out, nil
				}
				return nil, p.fail()
			}
		}
	}
	i := p.at
	for p.at < len(p.b) && (bare(p.b[p.at]) || strings.IndexByte("+.: ", p.b[p.at]) >= 0) {
		p.at++
	}
	if i == p.at {
		return nil, p.fail()
	}
	return nil, nil
}

func (p *toml) str() (string, error) {
	q := p.b[p.at]
	raw, long := q == '\'', strings.HasPrefix(string(p.b[p.at:min(len(p.b), p.at+3)]), strings.Repeat(string(q), 3))
	end := string(q)
	if long {
		end = strings.Repeat(end, 3)
	}
	p.at += len(end)
	if long {
		if strings.HasPrefix(string(p.b[p.at:min(len(p.b), p.at+2)]), "\r\n") {
			p.at += 2
		} else if p.at < len(p.b) && p.b[p.at] == '\n' {
			p.at++
		}
	}
	var s strings.Builder
	for p.at < len(p.b) {
		rest := p.b[p.at:]
		if rest[0] == q && strings.HasPrefix(string(rest[:min(3, len(rest))]), end) {
			p.at += len(end)
			for i := 0; long && i < 2 && p.at < len(p.b) && p.b[p.at] == q; i++ { // quotes just before the end
				s.WriteByte(q)
				p.at++
			}
			return s.String(), nil
		}
		if rest[0] == '\n' && !long {
			break
		}
		if rest[0] != '\\' || raw {
			s.WriteByte(rest[0])
			p.at++
			continue
		}
		if len(rest) < 2 {
			break
		}
		p.at += 2
		switch c := rest[1]; c {
		case 'b', 't', 'n', 'f', 'r', 'e', '"', '\\':
			s.WriteByte(map[byte]byte{'b': 8, 't': 9, 'n': 10, 'f': 12, 'r': 13, 'e': 27, '"': '"', '\\': '\\'}[c])
		case 'x', 'u', 'U':
			n := map[byte]int{'x': 2, 'u': 4, 'U': 8}[c]
			if len(rest) < 2+n {
				return "", p.fail()
			}
			v, err := strconv.ParseUint(string(rest[2:2+n]), 16, 32)
			if err != nil || !utf8.ValidRune(rune(v)) {
				return "", p.fail()
			}
			s.WriteRune(rune(v))
			p.at += n
		default: // a line that goes on after its end
			if !long || strings.IndexByte(" \t\r\n", c) < 0 {
				return "", p.fail()
			}
			for p.at < len(p.b) && strings.IndexByte(" \t\r\n", p.b[p.at]) >= 0 {
				p.at++
			}
		}
	}
	return "", p.fail()
}
