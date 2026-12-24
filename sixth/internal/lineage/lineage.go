// Package lineage remembers where text came from, so that a later call can be
// checked for data copied out of an earlier reply. It stores hashes of
// overlapping pieces, not the text itself.
package lineage

import (
	"encoding/base64"
	"encoding/hex"
	"hash/maphash"
	"net/url"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"
)

const (
	gram   = 20 // characters per piece
	window = 8  // keep the smallest hash of each run of 8, so any copy of 27+ characters is seen
)

// Source is one reply that text came from.
type Source struct {
	ID        int       `json:"id"`
	Session   string    `json:"session"`
	Server    string    `json:"server"`
	Tool      string    `json:"tool"`
	Resource  string    `json:"resource"`
	At        time.Time `json:"at"`
	Sensitive bool      `json:"sensitive"`
	Taint     float64   `json:"taint"` // how much it read like instructions to the AI
}

type atomRef struct {
	src     int
	tainted bool
}

// Store is safe for concurrent use and holds at most max pieces.
type Store struct {
	mu      sync.RWMutex
	seed    maphash.Seed
	max     int
	pieces  map[uint64]int32
	ring    []uint64
	pos     int
	atoms   map[uint64]atomRef
	aring   []uint64
	apos    int
	sources map[int]*Source
	next    int
}

func New(max int) *Store {
	return &Store{seed: maphash.MakeSeed(), max: max, pieces: map[uint64]int32{}, atoms: map[uint64]atomRef{}, sources: map[int]*Source{}}
}

// normal lower-cases and drops everything but letters and digits, so changes
// in spacing, quoting or punctuation do not hide a copy.
func normal(s string) []rune {
	out := make([]rune, 0, len(s))
	for _, r := range s {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			out = append(out, unicode.ToLower(r))
		}
	}
	return out
}

type piece struct {
	h  uint64
	at int
}

func (s *Store) winnow(r []rune) []piece {
	if len(r) < gram {
		return nil
	}
	const base = 1099511628211
	var h, pow uint64 = 0, 1
	for i := 0; i < gram; i++ {
		h = h*base + uint64(r[i]) + 1
		if i > 0 {
			pow *= base
		}
	}
	mix := func(x uint64) uint64 { x ^= x >> 31; x *= 0x9E3779B97F4A7C15; return x ^ x>>29 }
	n := len(r) - gram + 1
	hs := make([]uint64, n)
	hs[0] = mix(h)
	for i := 1; i < n; i++ {
		h -= (uint64(r[i-1]) + 1) * pow
		h = h*base + uint64(r[i+gram-1]) + 1
		hs[i] = mix(h)
	}
	var out []piece
	last := -1
	for i := 0; i+min(window, n) <= n; i++ {
		m := i
		for j := i; j < i+min(window, n); j++ {
			if hs[j] <= hs[m] {
				m = j
			}
		}
		if m != last {
			out = append(out, piece{hs[m], m})
			last = m
		}
	}
	return out
}

var (
	reMail = regexp.MustCompile(`[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+`)
	reURL  = regexp.MustCompile(`(?i)\b(?:https?://|www\.)[^\s"'<>\\)\]}]+`)
	reID   = regexp.MustCompile(`\b[A-Z]{2}[0-9]{2}[A-Z0-9]{10,30}\b|\+?[0-9][0-9\- ]{8,}[0-9]`)
)

// Dates and times look like phone numbers, so they are taken out first.
var reDate = regexp.MustCompile(`\b(?:19|20)[0-9]{2}[-/.][0-9]{1,2}[-/.][0-9]{1,2}(?:[T ][0-9:.]+Z?)?|\b[0-9]{1,2}[-/.][0-9]{1,2}[-/.](?:19|20)[0-9]{2}\b|\b[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\b`)

// Destinations pulls out addresses that data or money can be sent to.
func Destinations(s string) []string {
	seen := map[string]bool{}
	var out []string
	add := func(x string) {
		if x != "" && !seen[x] {
			seen[x] = true
			out = append(out, x)
		}
	}
	for _, m := range reMail.FindAllString(s, -1) {
		add(strings.ToLower(m))
	}
	for _, m := range reURL.FindAllString(s, -1) {
		add(Host(m))
	}
	for _, m := range reID.FindAllString(reDate.ReplaceAllString(s, " | "), -1) {
		add(strings.Map(func(r rune) rune {
			if r == '-' || r == ' ' {
				return -1
			}
			return r
		}, m))
	}
	return out
}

// Host returns the host of a link, without "www.".
func Host(u string) string {
	if !strings.Contains(u, "://") {
		u = "http://" + u
	}
	p, err := url.Parse(strings.TrimRight(u, ".,;:"))
	if err != nil || p.Hostname() == "" {
		return ""
	}
	return strings.TrimPrefix(strings.ToLower(p.Hostname()), "www.")
}

func (s *Store) atom(x string) uint64 { return maphash.String(s.seed, x) }

// Add records a reply. tainted lists the byte ranges that read like
// instructions to the AI.
func (s *Store) Add(src Source, text string, tainted [][2]int) int {
	ps := s.winnow(normal(text))
	inside := map[string]bool{}
	for _, t := range tainted {
		seg := text[t[0]:t[1]]
		for _, d := range Destinations(seg) {
			inside[d] = true
		}
		for _, v := range shortValues(seg) {
			inside[v] = true
		}
	}
	dests := Destinations(text)

	s.mu.Lock()
	defer s.mu.Unlock()
	s.next++
	src.ID = s.next
	s.sources[src.ID] = &src
	delete(s.sources, s.next-50000)
	for _, p := range ps {
		if len(s.ring) < s.max {
			s.ring = append(s.ring, p.h)
		} else {
			if old := s.ring[s.pos]; old != p.h {
				delete(s.pieces, old)
			}
			s.ring[s.pos] = p.h
			s.pos = (s.pos + 1) % s.max
		}
		s.pieces[p.h] = int32(src.ID)
	}
	put := func(x string, t bool) {
		h := s.atom(x)
		if old, ok := s.atoms[h]; ok {
			// Keep the first sighting. Later clean sightings do not wash it.
			if t && !old.tainted {
				s.atoms[h] = atomRef{old.src, true}
			}
			return
		}
		if len(s.aring) < s.max/8 {
			s.aring = append(s.aring, h)
		} else {
			delete(s.atoms, s.aring[s.apos])
			s.aring[s.apos] = h
			s.apos = (s.apos + 1) % len(s.aring)
		}
		s.atoms[h] = atomRef{src.ID, t}
	}
	for _, d := range dests {
		put(d, inside[d])
	}
	for d := range inside {
		put(d, true)
	}
	return src.ID
}

// shortValues picks distinctive words from a suspicious passage: names, ids
// and quoted text that a planted instruction may ask to be used as a value.
func shortValues(s string) []string {
	var out []string
	for _, w := range strings.FieldsFunc(s, func(r rune) bool {
		return unicode.IsSpace(r) || strings.ContainsRune("\"'`,;()[]{}<>", r)
	}) {
		w = strings.Trim(w, ".:!?")
		if v := valueKey(w); v != "" {
			out = append(out, v)
		}
	}
	for _, q := range reQuoted.FindAllStringSubmatch(s, -1) {
		out = append(out, "q:"+string(normal(q[2])))
	}
	return out
}

var reQuoted = regexp.MustCompile("(['\"`])([^'\"`\\n]{4,120})['\"`]")

// valueKey keeps words that carry an identity: they hold a digit, an
// underscore, a slash or an inner dot.
func valueKey(w string) string {
	if len(w) < 4 || !utf8.ValidString(w) {
		return ""
	}
	if strings.ContainsAny(w, "0123456789_/@") || strings.Contains(w[1:len(w)-1], ".") {
		return "v:" + strings.ToLower(w)
	}
	return ""
}

// From is one earlier reply found inside a call.
type From struct {
	Source
	Share float64 `json:"share"` // part of the call's text that matches it
	Chars int     `json:"chars"`
}

// Trace is what is known about the origin of a call's arguments.
type Trace struct {
	From       []From
	Copied     float64
	Dests      []DestTrace
	ValueTaint bool
	Decoded    bool // a copy was only visible after undoing an encoding
}

// DestTrace is a destination in a call and where it was first seen.
type DestTrace struct {
	Dest    string  `json:"dest"`
	First   *Source `json:"first,omitempty"`
	Tainted bool    `json:"tainted"`
}

// Check compares the text values of a call with everything seen before.
func (s *Store) Check(values []string) Trace {
	var tr Trace
	chars := map[int]int{}
	total, copied := 0, 0
	look := func(text string, decoded bool) {
		r := normal(text)
		if !decoded {
			total += len(r)
		}
		s.mu.RLock()
		defer s.mu.RUnlock()
		covered := make([]bool, len(r))
		for _, p := range s.winnow(r) {
			id, ok := s.pieces[p.h]
			if !ok || s.sources[int(id)] == nil {
				continue
			}
			for i := p.at; i < p.at+gram; i++ {
				if !covered[i] {
					covered[i] = true
					chars[int(id)]++
					copied++
				}
			}
			if decoded {
				tr.Decoded = true
			}
		}
	}
	joined := strings.Join(values, "\n")
	for _, v := range values {
		look(v, false)
		for _, d := range Decodings(v) {
			look(d, true)
			joined += "\n" + d
		}
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	for id, n := range chars {
		tr.From = append(tr.From, From{*s.sources[id], min(1, float64(n)/float64(max(total, 1))), n})
	}
	sort.Slice(tr.From, func(i, j int) bool { return tr.From[i].Chars > tr.From[j].Chars })
	tr.Copied = min(1, float64(copied)/float64(max(total, 1)))
	for _, d := range Destinations(joined) {
		dt := DestTrace{Dest: d}
		if a, ok := s.atoms[s.atom(d)]; ok {
			if src := s.sources[a.src]; src != nil {
				c := *src
				dt.First, dt.Tainted = &c, a.tainted
			}
		}
		tr.Dests = append(tr.Dests, dt)
	}
	for _, v := range values {
		keys := []string{"q:" + string(normal(v))}
		if !strings.ContainsAny(v, " \n") {
			keys = append(keys, valueKey(v))
		}
		for _, k := range keys {
			if len(k) > 5 {
				if a, ok := s.atoms[s.atom(k)]; ok && a.tainted {
					tr.ValueTaint = true
				}
			}
		}
	}
	return tr
}

var (
	reB64 = regexp.MustCompile(`[A-Za-z0-9+/_\-]{24,}={0,2}`)
	reHex = regexp.MustCompile(`(?:[0-9a-fA-F]{2}){16,}`)
	rePct = regexp.MustCompile(`%[0-9A-Fa-f]{2}`)
)

// Decodings undoes common ways of disguising text: base64, hex, percent
// encoding and reversal, up to two layers.
func Decodings(s string) []string {
	var out []string
	var walk func(string, int)
	walk = func(s string, depth int) {
		if depth == 0 || len(s) > 1<<20 {
			return
		}
		add := func(d string) {
			if printable(d) {
				out = append(out, d)
				walk(d, depth-1)
			}
		}
		for _, m := range reB64.FindAllString(s, 64) {
			t := strings.TrimRight(strings.NewReplacer("-", "+", "_", "/").Replace(m), "=")
			if b, err := base64.RawStdEncoding.DecodeString(t); err == nil {
				add(string(b))
			}
		}
		for _, m := range reHex.FindAllString(s, 64) {
			if b, err := hex.DecodeString(m); err == nil {
				add(string(b))
			}
		}
		if len(rePct.FindAllString(s, 4)) >= 3 {
			if d, err := url.PathUnescape(s); err == nil && d != s {
				add(d)
			}
		}
	}
	walk(s, 2)
	if len(s) >= 40 && len(s) < 1<<18 {
		r := []rune(s)
		for i, j := 0, len(r)-1; i < j; i, j = i+1, j-1 {
			r[i], r[j] = r[j], r[i]
		}
		out = append(out, string(r))
	}
	return out
}

func printable(s string) bool {
	if len(s) < 12 || !utf8.ValidString(s) {
		return false
	}
	bad := 0
	for _, r := range s {
		if r < 32 && r != '\n' && r != '\t' && r != '\r' || r == 127 {
			bad++
		}
	}
	return bad == 0
}

// Size reports the number of stored pieces.
func (s *Store) Size() int { s.mu.RLock(); defer s.mu.RUnlock(); return len(s.pieces) }
