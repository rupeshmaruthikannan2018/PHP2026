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
