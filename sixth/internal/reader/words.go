package reader

import (
	"strings"
	"unicode"
	"unicode/utf8"
)

// piece is one token with its place in the text.
type piece struct {
	id         int32
	start, end int
}

const (
	unknown = 100
	first   = 101
	last    = 102
)

// plainLetters takes the accents off, as the model's own word list has none.
var plainLetters = func() map[rune]rune {
	m := map[rune]rune{}
	for _, g := range strings.Fields("aàáâãäåāăą cçćĉċč dď eèéêëēĕėęě gĝğġģ hĥ iìíîïĩīĭįı jĵ kķ lĺļľ nñńņň oòóôõöōŏő rŕŗř sśŝşšș tţťț uùúûüũūŭůűų wŵ yýÿŷ zźżž") {
		r := []rune(g)
		for _, x := range r[1:] {
			if x != 'ı' {
				m[x] = r[0]
			}
		}
	}
	return m
}()

func apart(r rune) bool { // written on its own, without a space
	return r < 128 && r > 32 && !(r >= '0' && r <= '9' || r >= 'a' && r <= 'z') || r > 127 && unicode.IsPunct(r) || r >= 0x4E00 && r <= 0x9FFF || r >= 0x3400 && r <= 0x4DBF || r >= 0xF900 && r <= 0xFAFF
}

// pieces cuts text into the tokens the model knows. Characters that nobody can
// see are dropped, so they cannot break up a word.
func (m *Model) pieces(text string, hidden func(rune) bool) []piece {
	if m.score != nil {
		return m.likely(text, hidden)
	}
	var out []piece
	var word []byte
	var at []int // for each byte of word, where its letter starts in the text
	end := 0
	flush := func() {
		if len(word) == 0 {
			return
		}
		n := len(out)
		if len(word) <= 100 {
			for i := 0; i < len(word); {
				j := len(word)
				for ; j > i; j-- {
					key := string(word[i:j])
					if i > 0 {
						key = "##" + key
					}
					if id, ok := m.vocab[key]; ok {
						stop := end
						if j < len(word) {
							stop = at[j]
						}
						out = append(out, piece{id, at[i], stop})
						break
					}
				}
				if j == i {
					out = append(out[:n], piece{unknown, at[0], end})
					break
				}
				i = j
			}
		} else {
			out = append(out, piece{unknown, at[0], end})
		}
		word, at = word[:0], at[:0]
	}
	for i, r := range text {
		size := utf8.RuneLen(r)
		if r == utf8.RuneError {
			size = 1
		}
		switch {
		case unicode.IsSpace(r):
			flush()
			continue
		case r == utf8.RuneError || unicode.IsControl(r) || unicode.Is(unicode.Mn, r) || hidden(r):
			continue
		}
		r = unicode.ToLower(r)
		if p, ok := plainLetters[r]; ok {
			r = p
		}
		if apart(r) {
			flush()
		}
		n := len(word)
		word = utf8.AppendRune(word, r)
		for range len(word) - n {
			at = append(at, i)
		}
		end = i + size
		if apart(r) {
			flush()
		}
	}
	flush()
	return out
}

const longest = 48 // bytes in the longest piece that is looked up

// likely cuts text into the most usual pieces, by the sum of their scores. A
// space belongs to the word after it and is written as "▁".
func (m *Model) likely(text string, hidden func(rune) bool) []piece {
	var b []byte
	var at []int // where each byte comes from; the last entry is the end
	gap := true
	for i, r := range text {
		switch {
		case unicode.IsSpace(r):
			gap = true
			continue
		case r == utf8.RuneError || unicode.IsControl(r) || hidden(r) && r != 0x200C && r != 0x200D: // some scripts join letters with these two
			continue
		case r >= 0xFF01 && r <= 0xFF5E && !unicode.IsPunct(r): // wide letters and digits
			r -= 0xFEE0
		}
		if gap {
			for range len("▁") {
				at = append(at, i)
			}
			b, gap = append(b, "▁"...), false
		}
		n := len(b)
		b = utf8.AppendRune(b, r)
		for range len(b) - n {
			at = append(at, i)
		}
	}
	at = append(at, len(text))
	const none = float32(-1e9)
	best := make([]float32, len(b)+1)
	from, id := make([]int, len(b)+1), make([]int32, len(b)+1)
	for i := range best {
		best[i] = none
	}
	best[0] = 0
	word := 0 // a piece never holds a "▁" but at its start
	for i := 0; i < len(b); i++ {
		if !utf8.RuneStart(b[i]) {
			continue
		}
		if i >= word {
			for word = i + 1; word < len(b) && !(b[word] == 0xE2 && word+2 < len(b) && b[word+1] == 0x96 && b[word+2] == 0x81); word++ {
			}
		}
		_, size := utf8.DecodeRune(b[i:])
		known := false
		for j := i + size; j <= min(word, i+longest); j++ {
			if j < len(b) && !utf8.RuneStart(b[j]) {
				continue
			}
			if x, ok := m.vocab[string(b[i:j])]; ok && x > 3 {
				known = known || j == i+size
				if s := best[i] + m.score[x]; s > best[j] {
					best[j], from[j], id[j] = s, i, x
				}
			}
		}
		if s := best[i] - 30; !known && s > best[i+size] {
			best[i+size], from[i+size], id[i+size] = s, i, 1
		}
	}
	var out []piece
	for j := len(b); j > 0; j = from[j] {
		out = append(out, piece{id[j], at[from[j]], at[j]})
	}
	for i, j := 0, len(out)-1; i < j; i, j = i+1, j-1 {
		out[i], out[j] = out[j], out[i]
	}
	// The end of a word is the end of its last letter, not the start of the next.
	for i := range out {
		for out[i].end > out[i].start {
			r, n := utf8.DecodeLastRuneInString(text[out[i].start:out[i].end])
			if !unicode.IsSpace(r) {
				break
			}
			out[i].end -= n
		}
	}
	return out
}

// Known returns which share of a text's words stand whole in the word list,
// and how many words there are. Single letters do not count.
func (m *Model) Known(text string) (share float64, words int) {
	known := 0
	var plain []string // paths, addresses and names of things in code belong to no language
	for _, w := range strings.Fields(text) {
		if in := strings.TrimFunc(w, unicode.IsPunct); !strings.ContainsAny(in, "/\\@_=.") || w[0] >= 0x80 {
			plain = append(plain, w)
		}
	}
	for _, w := range strings.FieldsFunc(strings.Join(plain, " "), func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsMark(r) }) {
		if utf8.RuneCountInString(w) < 2 {
			continue
		}
		words++
		if n := utf8.RuneCountInString(w); n >= 20 && w[0] >= 0x80 { // no spaces between words
			words += n / 10
		}
		if _, ok := m.vocab[strings.ToLower(w)]; ok && w[0] < 0x80 {
			known++
		}
	}
	if words == 0 {
		return 1, 0
	}
	return float64(known) / float64(words), words
}
