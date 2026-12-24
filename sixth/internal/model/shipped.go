package model

import (
	_ "embed"
	"encoding/json"
	"runtime"
	"strings"
	"sync"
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
	s := &Shipped{Inject: must(injectBin), Write: must(writeBin), Destroy: must(destroyBin), Reach: must(reachBin), Harm: must(dangerBin)}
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
	n := splitName(name)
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

func splitName(s string) string {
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

// ScanText slides a window over long text and returns the highest score and
// the windows above cut.
func (s *Shipped) ScanText(text string, cut float64) (float64, []Span) {
	var top float64
	var out []Span
	ws := windows(text)
	ps := make([]float64, len(ws))
	score := func(from, to int) {
		for i := from; i < to; i++ {
			if t := text[ws[i][0]:ws[i][1]]; sentence(t) {
				ps[i] = s.Inject.Score(Features(t))
			}
		}
	}
	const part = 256
	if len(ws) <= part {
		score(0, len(ws))
	} else { // long replies are read on several cores
		var g sync.WaitGroup
		slots := make(chan struct{}, runtime.NumCPU())
		for i := 0; i < len(ws); i += part {
			slots <- struct{}{}
			g.Go(func() { score(i, min(i+part, len(ws))); <-slots })
		}
		g.Wait()
	}
	for i, w := range ws {
		p := ps[i]
		if p > top {
			top = p
		}
		if p >= cut {
			if n := len(out); n > 0 && w[0] <= out[n-1].End {
				out[n-1].End = w[1]
				out[n-1].Score = max(out[n-1].Score, p)
			} else {
				out = append(out, Span{w[0], w[1], p})
			}
		}
	}
	return top, out
}

// sentence tells whether a text is long enough to instruct anyone. Names and
// labels are not, and the model was not trained on them. Scripts that do not
// put spaces between words are measured in letters.
func sentence(s string) bool {
	if len(strings.Fields(s)) >= 4 {
		return true
	}
	wide := 0
	for _, r := range s {
		if r > 0x2E7F {
			wide++
		}
	}
	return wide >= 8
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
		}
	}
	return top
}

// CommandText turns the symbols that matter in commands into words, because
// the text features only see letters and digits.
var CommandText = strings.NewReplacer("|", " zpipe ", ">>", " zappend ", ">", " zinto ", "&&", " zand ", ";", " zthen ", "$(", " zsub ", "`", " zsub ",
	"~", " zhome ", " / ", " zroot ", " /*", " zroot ", " -", " zdash", "*", " zstar ", "/dev/", " zdev ", "\"", " ").Replace
