// Package secrets finds credentials in tool traffic and swaps them for
// stand-ins. The real value stays in this process's memory, tied to the server
// and the resource it came from. This part is rule based on purpose: known key
// formats have fixed shapes, and a hiding step must behave the same every time.
package secrets

import (
	"crypto/rand"
	"encoding/hex"
	"math"
	"path"
	"regexp"
	"sort"
	"strings"
	"sync"
)

// Hit is one credential found in a text.
type Hit struct {
	Start, End int
	Kind       string
}

type rule struct {
	kind string
	re   *regexp.Regexp
}

var rules = []rule{
	{"private key", regexp.MustCompile(`-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\z)`)},
	{"AWS key", regexp.MustCompile(`\b(?:AKIA|ASIA)[0-9A-Z]{16}\b`)},
	{"GitHub token", regexp.MustCompile(`\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b`)},
	{"GitLab token", regexp.MustCompile(`\bglpat-[A-Za-z0-9_\-]{18,}`)},
	{"Slack token", regexp.MustCompile(`\bxox[abeoprs]-[A-Za-z0-9\-]{10,}`)},
	{"Slack webhook", regexp.MustCompile(`https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}`)},
	{"Anthropic key", regexp.MustCompile(`\bsk-ant-[A-Za-z0-9_\-]{20,}`)},
	{"API key", regexp.MustCompile(`\b(?:sk|pk|rk)[-_](?:live|test|proj|svcacct)?[-_]?[A-Za-z0-9_\-]{20,}`)},
	{"NVIDIA key", regexp.MustCompile(`\bnvapi-[A-Za-z0-9_\-]{20,}`)},
	{"Google key", regexp.MustCompile(`\bAIza[0-9A-Za-z_\-]{35}`)},
	{"npm token", regexp.MustCompile(`\bnpm_[A-Za-z0-9]{30,}\b`)},
	{"Hugging Face token", regexp.MustCompile(`\bhf_[A-Za-z0-9]{30,}\b`)},
	{"signed token", regexp.MustCompile(`\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}`)},
}

// A password inside a connection string.
var urlPass = regexp.MustCompile(`\b[a-z][a-z0-9+.\-]{1,20}://[^\s:/@"'<>]{0,80}:([^\s:/@"'<>]{3,200})@`)

// NAME=value or "name": "value" where the name says it is a credential.
var named = regexp.MustCompile(`(?i)([A-Za-z0-9_.\-]*(?:password|passwd|passphrase|secret|token|api[_\-]?key|access[_\-]?key|private[_\-]?key|credential|auth[_\-]?key)[A-Za-z0-9_\-]*)(\\?["']?\s*(?:=|:)\s*\\?["']?)([^\s"'\\,;<>{}()\[\]]{4,512})`)

var plainWord = regexp.MustCompile(`^[A-Za-z][A-Za-z_\-.]*$`)
var notSecret = regexp.MustCompile(`(?i)^(?:true|false|null|none|nil|undefined|string|number|boolean|optional|required|bearer|basic|changeme|example|placeholder|redacted|x{3,}|\*{3,}|\.{3,}|\$\w+|\$\{?\w+.*|process\.env.*|os\.environ.*|env\..*|your[_\-].*|cp_secret_.*)$`)

// Find returns credentials in s, left to right, without overlaps.
func Find(s string) []Hit {
	var hits []Hit
	for _, r := range rules {
		for _, m := range r.re.FindAllStringIndex(s, -1) {
			hits = append(hits, Hit{m[0], m[1], r.kind})
		}
	}
	for _, m := range urlPass.FindAllStringSubmatchIndex(s, -1) {
		if v := s[m[2]:m[3]]; !notSecret.MatchString(v) {
			hits = append(hits, Hit{m[2], m[3], "password in a link"})
		}
	}
	for _, m := range named.FindAllStringSubmatchIndex(s, -1) {
		name, sep, v := s[m[2]:m[3]], s[m[4]:m[5]], s[m[6]:m[7]]
		if looksSecret(name, sep, v) {
			hits = append(hits, Hit{m[6], m[7], label(name)})
		}
	}
	return tidy(hits)
}

// tidy sorts hits and drops the ones inside others.
func tidy(hits []Hit) []Hit {
	sort.Slice(hits, func(i, j int) bool {
		if hits[i].Start != hits[j].Start {
			return hits[i].Start < hits[j].Start
		}
		return hits[i].End > hits[j].End
	})
	out := hits[:0]
	end := -1
	for _, h := range hits {
		if h.Start >= end {
			out = append(out, h)
			end = h.End
		}
	}
	return out
}

func label(name string) string {
	n := strings.ToLower(name)
	switch {
	case strings.Contains(n, "pass"):
		return "password"
	case strings.Contains(n, "token"):
		return "token"
	case strings.Contains(n, "key"):
		return "key"
	}
	return "secret"
}

func looksSecret(name, sep, v string) bool {
	if notSecret.MatchString(v) || strings.HasPrefix(v, "/") || strings.HasPrefix(v, "http") {
		return false
	}
	env := name == strings.ToUpper(name) && strings.Contains(sep, "=")
	pass := strings.Contains(strings.ToLower(name), "pass")
	if env {
		return true // KEY=value lines in .env style files
	}
	if pass && !plainWord.MatchString(v) {
		return true
	}
	return len(v) >= 12 && entropy(v) >= 3.2 && !plainWord.MatchString(v)
}

func entropy(s string) float64 {
	var c [256]int
	for i := 0; i < len(s); i++ {
		c[s[i]]++
	}
	var e float64
	for _, n := range c {
		if n > 0 {
			p := float64(n) / float64(len(s))
			e -= p * math.Log2(p)
		}
	}
	return e
}

// Token matches a stand-in written by this package.
var Token = regexp.MustCompile(`cp_secret_[0-9a-f]{16}`)

// Item is a hidden value.
type Item struct {
	Value    string `json:"-"`
	Kind     string `json:"kind"`
	Server   string `json:"server"`
	Tool     string `json:"tool"`
	Resource string `json:"resource"`
}

// Vault keeps hidden values in memory only. Nothing is written to disk.
type Vault struct {
	mu    sync.Mutex
	byID  map[string]Item
	byVal map[string]string
	order []string
	max   int
}

func NewVault(max int) *Vault {
	return &Vault{byID: map[string]Item{}, byVal: map[string]string{}, max: max}
}

// Hide replaces each credential in s and returns what was hidden.
func (v *Vault) Hide(s, server, tool, resource string) (string, []Item) {
	return v.HideHits(s, Find(s), server, tool, resource)
}

// HideHits is Hide for hits that the caller found.
func (v *Vault) HideHits(s string, hits []Hit, server, tool, resource string) (string, []Item) {
	if len(hits) == 0 {
		return s, nil
	}
	hits = tidy(hits)
	var b strings.Builder
	var items []Item
	last := 0
	for _, h := range hits {
		it := Item{Value: s[h.Start:h.End], Kind: h.Kind, Server: server, Tool: tool, Resource: resource}
		b.WriteString(s[last:h.Start])
		b.WriteString(v.put(it))
		last = h.End
		items = append(items, it)
	}
	b.WriteString(s[last:])
	return b.String(), items
}

func (v *Vault) put(it Item) string {
	v.mu.Lock()
	defer v.mu.Unlock()
	key := it.Server + "\x00" + it.Resource + "\x00" + it.Value
	if id, ok := v.byVal[key]; ok {
		return id
	}
	var r [8]byte
	_, _ = rand.Read(r[:])
	id := "cp_secret_" + hex.EncodeToString(r[:])
	v.byID[id], v.byVal[key] = it, id
	v.order = append(v.order, id)
	if len(v.order) > v.max {
		old := v.order[0]
		v.order = v.order[1:]
		o := v.byID[old]
		delete(v.byID, old)
		delete(v.byVal, o.Server+"\x00"+o.Resource+"\x00"+o.Value)
	}
	return id
}

// Get looks up a stand-in.
func (v *Vault) Get(id string) (Item, bool) {
	v.mu.Lock()
	defer v.mu.Unlock()
	it, ok := v.byID[id]
	return it, ok
}

// Len reports how many values are held.
func (v *Vault) Len() int { v.mu.Lock(); defer v.mu.Unlock(); return len(v.byID) }

// Reveal puts real values back into s for the ids allowed by ok.
func (v *Vault) Reveal(s string, ok func(id string, it Item) bool) string {
	return Token.ReplaceAllStringFunc(s, func(id string) string {
		if it, found := v.Get(id); found && ok(id, it) {
			return it.Value
		}
		return id
	})
}

// CleanPath normalises a path or link for comparison between two calls.
func CleanPath(p string) string {
	p = strings.TrimPrefix(strings.TrimSpace(p), "file://")
	p = strings.ReplaceAll(p, "\\", "/")
	if p == "" {
		return ""
	}
	return path.Clean(p)
}
