// Package install puts the guard in front of the MCP servers an app already
// has, and takes it out again. Only the few values that change are touched, so
// comments, order and layout of the person's files stay as they are.
package install

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
)

// blank replaces comments and trailing commas with spaces, so positions in the
// result still match the original.
func blank(b []byte) []byte {
	out := bytes.Clone(b)
	str := false
	comma := -1
	for i := 0; i < len(out); i++ {
		c := out[i]
		if str {
			if c == '\\' {
				i++
			} else if c == '"' {
				str = false
			}
			continue
		}
		switch {
		case c == '"':
			str, comma = true, -1
		case c == '/' && i+1 < len(out) && out[i+1] == '/':
			for ; i < len(out) && out[i] != '\n'; i++ {
				out[i] = ' '
			}
		case c == '/' && i+1 < len(out) && out[i+1] == '*':
			for ; i < len(out) && !(out[i] == '*' && i+1 < len(out) && out[i+1] == '/'); i++ {
				if out[i] != '\n' {
					out[i] = ' '
				}
			}
			if i+1 < len(out) {
				out[i], out[i+1] = ' ', ' '
				i++
			}
		case c == ',':
			comma = i
		case c == '}' || c == ']':
			if comma >= 0 {
				out[comma] = ' '
			}
			comma = -1
		case c != ' ' && c != '\t' && c != '\n' && c != '\r':
			comma = -1
		}
	}
	if bytes.HasPrefix(out, []byte("\xef\xbb\xbf")) {
		copy(out, "   ")
	}
	return out
}

type member struct {
	key        string
	start, end int // position of the value
}

// members lists the keys of the object at b[at:].
func members(b []byte, at int) ([]member, error) {
	d := json.NewDecoder(bytes.NewReader(b[at:]))
	t, err := d.Token()
	if err != nil {
		return nil, err
	}
	if t != json.Delim('{') {
		return nil, fmt.Errorf("expected an object")
	}
	var out []member
	for d.More() {
		k, err := d.Token()
		if err != nil {
			return nil, err
		}
		var raw json.RawMessage
		if err := d.Decode(&raw); err != nil {
			return nil, err
		}
		end := at + int(d.InputOffset())
		out = append(out, member{k.(string), end - len(raw), end})
	}
	_, err = d.Token()
	return out, err
}

type edit struct {
	start, end int
	text       string
}

func apply(b []byte, es []edit) []byte {
	for i := len(es) - 1; i >= 0; i-- { // edits are collected front to back
		e := es[i]
		b = append(b[:e.start:e.start], append([]byte(e.text), b[e.end:]...)...)
	}
	return b
}

func text(v any) string {
	var b strings.Builder
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	_ = e.Encode(v)
	return strings.TrimSpace(b.String())
}
