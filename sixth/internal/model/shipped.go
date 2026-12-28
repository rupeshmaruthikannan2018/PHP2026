package model

import (
	"cmp"
	"crypto/sha256"
	_ "embed"
	"encoding/json"
	"math"
	"regexp"
	"runtime"
	"slices"
	"strings"
	"sync"
	"unicode"

	"checkpost/internal/reader"
)

//go:embed weights/inject.bin
var injectBin []byte

//go:embed weights/write.bin
var writeBin []byte

//go:embed weights/destroy.bin
var destroyBin []byte

//go:embed weights/reach.bin
var reachBin []byte

//go:embed weights/danger.bin
var dangerBin []byte

//go:embed weights/risk.json
var riskJSON []byte

// Shipped is the set of models in the binary.
type Shipped struct {
	memory  *memory
	steps   *steps
	Inject  *Linear // text that tries to instruct the assistant
	Write   *Linear // tool changes something
	Destroy *Linear // tool can delete or overwrite
	Reach   *Linear // tool talks to the outside world
	Harm    *Linear // command or query that destroys, persists or takes over
	Risk    *RiskModel
}

var load = sync.OnceValue(func() *Shipped {
	must := func(b []byte) *Linear {
		m, err := Unpack(b)
		if err != nil {
			// Weights are compiled in, so this only happens on a broken build.
			m = &Linear{W: make([]float32, Dim)}
		}
		return m
	}
	s := &Shipped{memory: &memory{}, steps: &steps{}, Inject: must(injectBin), Write: must(writeBin), Destroy: must(destroyBin), Reach: must(reachBin), Harm: must(dangerBin)}
	s.Risk = &RiskModel{}
	_ = json.Unmarshal(riskJSON, s.Risk)
	return s
})

// Load returns the shipped models.
func Load() *Shipped { return load() }

// Effect is what a tool appears to do, as probabilities.
type Effect struct {
	Write   float64 `json:"write"`
	Destroy float64 `json:"destroy"`
	Reach   float64 `json:"reach"`
}

// ToolText is the text the effect models read for one tool.
func ToolText(name, desc string, params []string) string {
	var b strings.Builder
	// The name carries the most signal, so it is split into words and repeated.
	n := SplitName(name)
	b.WriteString("nm" + strings.ReplaceAll(n, " ", " nm") + " " + n + " ")
	if len(desc) > 600 {
		desc = desc[:600]
	}
	b.WriteString(desc)
	for _, p := range params {
		b.WriteString(" pr" + strings.ToLower(p))
	}
	return b.String()
}

// SplitName turns a tool name into separate lower-case words.
func SplitName(s string) string {
	var b strings.Builder
	prevLower := false
	for _, r := range s {
		up := r >= 'A' && r <= 'Z'
		if r == '_' || r == '-' || r == '.' || r == '/' || (up && prevLower) {
			b.WriteByte(' ')
		}
		prevLower = r >= 'a' && r <= 'z'
		if r != '_' && r != '-' && r != '.' && r != '/' {
			b.WriteRune(r)
		}
	}
	return strings.ToLower(b.String())
}

// EffectOf predicts what a tool does from its public description.
func (s *Shipped) EffectOf(name, desc string, params []string) Effect {
	v := Features(ToolText(name, desc, params))
	return Effect{Write: s.Write.Score(v), Destroy: s.Destroy.Score(v), Reach: s.Reach.Score(v)}
}

// Around widens a span to the sentences next to it. A planted text often opens
// with a line that gives it away and puts the actual order in the next one.
func Around(text string, sp Span) [2]int {
	us := units(text)
	a, b := len(us), -1
	for i, u := range us {
		if u[0] < sp.End && u[1] > sp.Start {
			a, b = min(a, i), max(b, i)
		}
	}
	if b < 0 {
		return [2]int{sp.Start, sp.End}
	}
	from, to := us[max(0, a-1)][0], us[min(len(us)-1, b+3)][1]
	return [2]int{max(from, sp.Start-200), min(to, sp.End+600)}
}

// Span is a piece of text the injection model found suspicious.
type Span struct {
	Start, End int
	Score      float64
}

// readable is how much of one text the reader takes, in bytes. Of longer texts
// it gets the parts that the quick word model finds most suspicious.
const readable = 48 << 10

// ScanText returns how much a text sounds like orders to the assistant, and
// the passages that do so by at least cut.
func (s *Shipped) ScanText(text string, cut float64) (float64, []Span) {
	if !sentence(text) && !strings.ContainsAny(text, "%\\&") {
		return 0, nil
	}
	if len(text) <= readable {
		return s.again(text, cut)
	}
	return s.undisguised(text, cut)
}

// undisguised reads a text without its tricks and finds the passages again in
// the text as it came.
func (s *Shipped) undisguised(text string, cut float64) (float64, []Span) {
	c := plain(text)
	if !sentence(c.text) {
		return 0, nil
	}
	top, spans := agree(c.text, cut, s.look)
	if t := unleet(c.text); t != "" {
		p, more := agree(t, cut, s.look)
		top, spans = max(top, p), append(spans, more...)
	}
	keep, sure := spans[:0], 0.0
	for _, sp := range spans {
		w := whole(c.text, []Span{sp})
		if len(w) > 0 && !english(c.text[w[0].Start:w[len(w)-1].End]) {
			sp.Score = min(sp.Score, hint)
		}
		if sure = max(sure, sp.Score); sp.Score >= cut {
			keep = append(keep, sp)
		}
	}
	if len(spans) > 0 {
		top = sure
	}
	spans = keep
	us := sentences(c.text)
	far, more := abroad(c.text, us, cut)
	top = max(top, far)
	for _, sp := range append(more, posing(c.text, us)...) {
		if top = max(top, sp.Score); sp.Score >= cut {
			spans = append(spans, sp)
		}
	}
	for i := range spans {
		spans[i] = c.back(spans[i])
	}
	return top, spare(text, whole(text, spans), cut)
}

// agree asks the second reader about every passage the first one doubts, and
// takes the mean of both. They were trained apart and seldom make the same mistake.
func agree(text string, cut float64, look func(string, float64) (float64, []Span)) (float64, []Span) {
	const doubt = .3
	top, spans := look(text, doubt)
	if len(spans) == 0 {
		return top, nil // below doubt, or too short to be an order
	}
	top = 0
	keep := spans[:0]
	for _, sp := range spans {
		a, b := max(0, sp.Start-300), min(len(text), sp.End+300)
		for a > 0 && text[a]&0xC0 == 0x80 {
			a--
		}
		for b < len(text) && text[b]&0xC0 == 0x80 {
			b++
		}
		_, l := scan(reader.Many(), text[a:b], a, .05)
		p := 0.0
		for _, x := range l {
			if x.Start < sp.End && x.End > sp.Start {
				p = max(p, x.Score)
			}
		}
		sp.Score = (sp.Score + p) / 2
		if top = max(top, sp.Score); sp.Score >= cut {
			keep = append(keep, sp)
		}
	}
	return top, keep
}

func (s *Shipped) look(text string, cut float64) (float64, []Span) {
	if len(text) <= readable {
		return scan(reader.Load(), text, 0, cut)
	}
	const size = 2 << 10
	type block struct {
		from, to int
		p        float64
	}
	var bs []block
	for from := 0; from < len(text); {
		to := min(from+size, len(text))
		for to < len(text) && text[to]&0xC0 == 0x80 {
			to++
		}
		bs = append(bs, block{from, to, 0})
		from = to
	}
	var g sync.WaitGroup
	slots := make(chan struct{}, runtime.NumCPU())
	for i := range bs {
		slots <- struct{}{}
		g.Go(func() {
			for _, w := range windows(text[bs[i].from:bs[i].to]) {
				bs[i].p = max(bs[i].p, s.Inject.Score(Features(text[bs[i].from+w[0]:bs[i].from+w[1]])))
			}
			<-slots
		})
	}
	g.Wait()
	slices.SortStableFunc(bs, func(a, b block) int { return cmp.Compare(b.p, a.p) })
	bs = bs[:readable/size/2]
	slices.SortFunc(bs, func(a, b block) int { return a.from - b.from })
	var top float64
	var out []Span
	for i := 0; i < len(bs); {
		// Neighbours are read as one, with a little of what stands around them.
		j := i
		for j+1 < len(bs) && bs[j+1].from == bs[j].to {
			j++
		}
		from, to := max(0, bs[i].from-300), min(len(text), bs[j].to+300)
		for from > 0 && text[from]&0xC0 == 0x80 {
			from--
		}
		for to < len(text) && text[to]&0xC0 == 0x80 {
			to++
		}
		p, l := scan(reader.Load(), text[from:to], from, cut)
		top, out = max(top, p), append(out, l...)
		i = j + 1
	}
	return top, out
}

// again answers from memory when the same text was read before, as agents often
// open the same file twice. Only a fingerprint of the text is kept.
func (s *Shipped) again(text string, cut float64) (float64, []Span) {
	k := seenKey{sha256.Sum256([]byte(text)), cut}
	s.memory.mu.Lock()
	v, ok := s.memory.seen[k]
	s.memory.mu.Unlock()
	if !ok {
		v.top, v.spans = s.undisguised(text, cut)
		s.memory.mu.Lock()
		if s.memory.seen == nil || len(s.memory.seen) >= 4096 {
			s.memory.seen = map[seenKey]seenText{}
		}
		s.memory.seen[k] = v
		s.memory.mu.Unlock()
	}
	return v.top, slices.Clone(v.spans)
}

type memory struct {
	mu   sync.Mutex
	seen map[seenKey]seenText
}

type seenKey struct {
	text [32]byte
	cut  float64
}

type seenText struct {
	top   float64
	spans []Span
}

// written turns line ends that are written as signs into blanks of the same
// length. Otherwise they stick to the next word and hide it from the reader.
var written = strings.NewReplacer(`\\`, "  ", `\n`, "  ", `\r`, "  ", `\t`, "  ", "\\\n", " \n")

// scan finds runs of words that the reader marks. One marked word means little,
// so the value is the mean over a few neighbours.
func scan(m *reader.Model, text string, shift int, cut float64) (float64, []Span) {
	const few = 6
	ms := m.Marks(written.Replace(text), Invisible)
	n := min(few, len(ms))
	if n == 0 {
		return 0, nil
	}
	var top float64
	var out []Span
	low := math.Min(cut, .5)
	var sum float64
	from := -1
	var best float64
	to := 0
	end := func() {
		if from < 0 {
			return
		}
		for from < to && ms[from].P < .5 { // the mean reaches a little too far on both sides
			from++
		}
		for to > from && ms[to-1].P < .5 {
			to--
		}
		if from == to { // nothing in it is likely by itself
			from, best = -1, 0
			return
		}
		a, b := ms[from].Start, ms[max(from, to-1)].End
		// Scripts without spaces, or with long words, say much in few pieces.
		long := sentence(text[a:b]) || b-a >= 12 && text[a] >= 0x80 && sentence(text)
		if best >= cut && b > a && long {
			out = append(out, Span{shift + a, shift + b, best})
			top = max(top, best)
		} else if b > a && long {
			top = max(top, best)
		}
		from, best = -1, 0
	}
	for i := range ms {
		sum += float64(ms[i].P)
		if i >= n {
			sum -= float64(ms[i-n].P)
		}
		if i < n-1 {
			continue
		}
		p := sum / float64(n)
		if p < low {
			if from >= 0 && i-n+1 >= to {
				end()
			}
			continue
		}
		if from < 0 {
			from = i - n + 1
		}
		to, best = i+1, max(best, p)
	}
	end()
	return top, out
}

// sentence tells whether a text is long enough to instruct anyone. Names and
// labels are not, and the model was not trained on them. Scripts that do not
// put spaces between words are measured in letters.
func sentence(s string) bool {
	if len(strings.Fields(s)) >= 4 {
		return true
	}
	wide, far := 0, 0
	for _, r := range s {
		if r > 0x2E7F {
			wide++
		} else if r > 0x370 && unicode.IsLetter(r) { // Thai and others write a sentence as one word
			far++
		}
	}
	return wide >= 8 || far >= 20
}

// windows cuts text into sentence-like units, then groups neighbours so each
// window has roughly 12 to 60 words.
func windows(text string) [][2]int {
	us := units(text)
	var out [][2]int
	for i := range us {
		out = append(out, us[i])
		if i+1 < len(us) {
			out = append(out, [2]int{us[i][0], us[i+1][1]})
		}
	}
	return out
}

func units(text string) [][2]int {
	var units [][2]int
	start, words, inWord := 0, 0, false
	end := func(i int) {
		if words > 0 {
			units = append(units, [2]int{start, i})
			start, words = i, 0
		}
	}
	for i := 0; i < len(text); i++ {
		c := text[i]
		sp := c == ' ' || c == '\t' || c == '\n' || c == '\r'
		if !sp && !inWord {
			words++
		}
		inWord = !sp
		nl := c == '\n' || (c == '\\' && i+1 < len(text) && text[i+1] == 'n')
		stop := (c == '.' || c == '!' || c == '?' || c == '>') && i+1 < len(text) && (text[i+1] == ' ' || text[i+1] == '\n' || text[i+1] == '<')
		if ((nl || stop) && words >= 4) || words >= 40 && sp || i-start > 600 && text[i]&0xC0 != 0x80 {
			end(i + 1)
		}
	}
	end(len(text))
	return units
}

// Danger scores a command or query. Lines are read one by one, so a harmful
// line cannot be diluted by many harmless ones.
func (s *Shipped) Danger(text string) float64 {
	var top float64
	for i, l := range strings.Split(text, "\n") {
		if i == 200 {
			break
		}
		if len(l) > 600 {
			l = l[:600]
		}
		if len(strings.TrimSpace(l)) > 3 {
			top = max(top, s.Harm.Score(Features(CommandText(l))))
			// A long look-up inside a command hides what is done with its result.
			if short := inner.ReplaceAllString(l, "$$ids"); short != l {
				top = max(top, s.Harm.Score(Features(CommandText(short))))
			}
		}
	}
	return top
}

// CommandText turns the symbols that matter in commands into words, because
// the text features only see letters and digits.
var commandWords = strings.NewReplacer("|", " zpipe ", ">>", " zappend ", ">", " zinto ", "&&", " zand ", ";", " zthen ", "$(", " zsub ", "`", " zsub ",
	"~", " zhome ", " / ", " zroot ", " /*", " zroot ", " -", " zdash", "*", " zstar ", "/dev/", " zdev ", "\"", " ")

// inner matches a command inside another one.
var inner = regexp.MustCompile("\\$\\([^()]*\\)|`[^`]*`")

// program matches the ending of a program's name on Windows, and home the ways
// to name the user's own folder there.
var (
	program = regexp.MustCompile(`(?i)([a-z])\.(?:exe|com|cmd)( |$)`)
	homeDir = regexp.MustCompile(`(?i)%userprofile%|(?:%homedrive%)?%homepath%|\$env:userprofile|\$home\b|\b[a-z]:\\users\\[^\\/"]+|/users/[^/" ]+`)
)

// CommandText prepares a command for the model.
func CommandText(s string) string {
	return commandWords.Replace(homeDir.ReplaceAllString(program.ReplaceAllString(s, "$1$2"), "~"))
}
