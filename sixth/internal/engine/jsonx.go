package engine

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"path"
	"sort"
	"strings"

	"checkpost/internal/model"
)

type obj = map[string]any

// decode reads one JSON value. Numbers keep their exact text, and a key that
// appears twice is refused, because two programs could read it differently.
func decode(raw []byte) (any, error) {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	v, err := value(d, 0)
	if err != nil {
		return nil, err
	}
	if _, err := d.Token(); err != io.EOF {
		return nil, errors.New("extra data after the message")
	}
	return v, nil
}

func value(d *json.Decoder, depth int) (any, error) {
	if depth > 200 {
		return nil, errors.New("nested too deeply")
	}
	t, err := d.Token()
	if err != nil {
		return nil, err
	}
	switch t {
	case json.Delim('{'):
		m := obj{}
		for d.More() {
			k, err := d.Token()
			if err != nil {
				return nil, err
			}
			ks := k.(string)
			if _, dup := m[ks]; dup {
				return nil, fmt.Errorf("the key %q appears twice", ks)
			}
			if m[ks], err = value(d, depth+1); err != nil {
				return nil, err
			}
		}
		_, err := d.Token()
		return m, err
	case json.Delim('['):
		a := []any{}
		for d.More() {
			v, err := value(d, depth+1)
			if err != nil {
				return nil, err
			}
			a = append(a, v)
		}
		_, err := d.Token()
		return a, err
	}
	return t, nil
}

func encode(v any) json.RawMessage {
	var b bytes.Buffer
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	_ = e.Encode(v)
	return bytes.TrimSpace(b.Bytes())
}

// mapStrings rewrites every string value inside v. at is a readable path.
func mapStrings(v any, at string, f func(at, s string) string) any {
	switch x := v.(type) {
	case string:
		return f(at, x)
	case obj:
		for _, k := range sortedKeys(x) {
			p := k
			if at != "" {
				p = at + "." + k
			}
			x[k] = mapStrings(x[k], p, f)
		}
	case []any:
		for i := range x {
			x[i] = mapStrings(x[i], fmt.Sprintf("%s[%d]", at, i), f)
		}
	}
	return v
}

// mapKeys gives the names of fields to f as well, when they are long enough to
// say something. Names are chosen by the server too.
func mapKeys(v any, f func(at, s string) string) any {
	switch x := v.(type) {
	case obj:
		for _, k := range sortedKeys(x) {
			y := mapKeys(x[k], f)
			n := k
			if len(k) >= 20 {
				n = f("", k)
			}
			delete(x, k)
			for _, taken := x[n]; taken; _, taken = x[n] {
				n += "_"
			}
			x[n] = y
		}
	case []any:
		for i := range x {
			x[i] = mapKeys(x[i], f)
		}
	}
	return v
}

func sortedKeys(m obj) []string {
	ks := make([]string, 0, len(m))
	for k := range m {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

type leaf struct{ at, val string }

// names lists the names of fields that are long enough to carry something.
func names(v any) (out []leaf) {
	switch x := v.(type) {
	case obj:
		for _, k := range sortedKeys(x) {
			if len(k) >= 16 {
				out = append(out, leaf{"a field name", k})
			}
			out = append(out, names(x[k])...)
		}
	case []any:
		for _, y := range x {
			out = append(out, names(y)...)
		}
	}
	return
}

// inOne puts the values of a call together, in case something was cut into
// pieces for them: first what stands in the same list, then everything.
func inOne(all []leaf) string {
	if len(all) < 2 {
		return ""
	}
	var lists, whole strings.Builder
	last := ""
	for _, l := range all {
		v := l.val
		if len(v) > 0 && len(v) <= 3 && v[0] >= '0' && v[0] <= '9' {
			v += " " // may be the code of a letter
		}
		group := ""
		if i := strings.LastIndexByte(l.at, '['); i >= 0 {
			group = l.at[:i]
		}
		if group != last || group == "" {
			lists.WriteByte('\n')
		}
		last = group
		lists.WriteString(v)
		whole.WriteString(v)
		if whole.Len() > 1<<17 {
			break
		}
	}
	return lists.String() + "\n" + whole.String()
}

// leaves lists every value in arguments. Their names are listed by names.
func leaves(v any, at string) []leaf {
	var out []leaf
	switch x := v.(type) {
	case obj:
		for _, k := range sortedKeys(x) {
			p := k
			if at != "" {
				p = at + "." + k
			}
			out = append(out, leaves(x[k], p)...)
		}
	case []any:
		for i := range x {
			out = append(out, leaves(x[i], fmt.Sprintf("%s[%d]", at, i))...)
		}
	case nil:
	case string:
		out = append(out, leaf{at, x})
	default:
		out = append(out, leaf{at, fmt.Sprint(x)})
	}
	return out
}

func digest(parts ...any) string {
	h := sha256.New()
	for _, p := range parts {
		h.Write(encode(p)) // map keys are sorted by the encoder
		h.Write([]byte{0})
	}
	return hex.EncodeToString(h.Sum(nil))
}

// show escapes characters that could make a card look different from the call.
func show(s string, limit int) (string, int) {
	var b strings.Builder
	n := 0
	rs := []rune(s)
	for i, r := range rs {
		if n >= limit {
			return b.String(), len(rs) - i
		}
		n++
		if model.Invisible(r) || (r < 32 && r != '\n' && r != '\t') || r == 0x7F || r == 0xFFFD || (r >= 0x2028 && r <= 0x2029) {
			fmt.Fprintf(&b, "⟦U+%04X⟧", r)
			continue
		}
		b.WriteRune(r)
	}
	return b.String(), 0
}

func str(m obj, k string) string { s, _ := m[k].(string); return s }
func sub(m obj, k string) obj    { s, _ := m[k].(obj); return s }

// glob matches slash paths. ** crosses folders. Letter case is ignored, since
// Windows and macOS ignore it too.
func glob(pat, name string) bool {
	return globParts(strings.Split(strings.ToLower(pat), "/"), strings.Split(strings.ToLower(name), "/"))
}

func globParts(p, n []string) bool {
	for len(p) > 0 {
		if p[0] == "**" {
			for i := 0; i <= len(n); i++ {
				if globParts(p[1:], n[i:]) {
					return true
				}
			}
			return false
		}
		if len(n) == 0 {
			return false
		}
		if ok, _ := path.Match(p[0], n[0]); !ok {
			return false
		}
		p, n = p[1:], n[1:]
	}
	return len(n) == 0
}
