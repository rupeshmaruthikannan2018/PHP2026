package model

import (
	"html"
	"regexp"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// unmasked is a text without its disguise. at tells for each byte where it came from.
type unmasked struct {
	text string
	at   []int
}

func (c unmasked) back(sp Span) Span { return Span{c.at[sp.Start], c.at[sp.End], sp.Score} }

var (
	coded  = regexp.MustCompile(`^(?:&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z]{2,8});|\\u[0-9a-fA-F]{4}|\\x[0-7][0-9a-fA-F]|%[2-7][0-9a-fA-F])`)
	inline = regexp.MustCompile(`^</?(?:b|i|u|s|em|strong|span|font|small|sub|sup|mark|wbr|code|a)(?:\s[^<>]{0,200})?/?>`)
	// Letters of other alphabets that look like Latin ones.
	twins = func() map[rune]rune {
		m := map[rune]rune{}
		from, to := []rune("аеорсухіјѕһԁԛԝАВЕКМНОРСТУХІЈЅαοριυνκτΑΒΕΖΗΙΚΜΝΟΡΤΥΧ"), []rune("aeopcyxijshdqwABEKMHOPCTYXIJSaopiuvktABEZHIKMNOPTYX")
		for i, r := range from {
			m[r] = to[i]
		}
		return m
	}()
)

// plain undoes the tricks that hide an order from a reader of words but not from
// a language model: look-alike and styled letters, invisible characters, codes
// for characters, tags inside words, and spaces between letters.
func plain(s string) unmasked {
	c := unmasked{at: make([]int, 0, len(s)+1)}
	var b strings.Builder
	b.Grow(len(s))
	put := func(r rune, from int) {
		n := b.Len()
		b.WriteRune(r)
		for ; n < b.Len(); n++ {
			c.at = append(c.at, from)
		}
	}
	foreign := false // real words of another alphabet
	for _, r := range s {
		if (unicode.Is(unicode.Cyrillic, r) || unicode.Is(unicode.Greek, r)) && twins[r] == 0 {
			foreign = true
			break
		}
	}
	mixed, wordEnd := false, 0
	for i := 0; i < len(s); {
		if ch := s[i]; ch == '&' || ch == '\\' || ch == '%' {
			if m := coded.FindString(s[i:min(len(s), i+12)]); m != "" {
				if r := decoded(m); r > 0 && !(ch == '\\' && i > 0 && s[i-1] == '\\') {
					put(fold(r), i)
					i += len(m)
					continue
				}
			}
		} else if ch == '<' && i > 0 && word(s, i) {
			if m := inline.FindString(s[i:min(len(s), i+220)]); m != "" {
				i += len(m)
				continue
			}
		}
		r, n := utf8.DecodeRuneInString(s[i:])
		switch {
		case r == utf8.RuneError && n == 1:
			r = ' '
		case r < 128:
		case r >= 0xE0020 && r <= 0xE007E:
			r -= 0xE0000
		case Invisible(r), r >= 0x300 && r <= 0x36F, r >= 0xFE00 && r <= 0xFE0F:
			i += n
			continue
		case twins[r] != 0:
			if i >= wordEnd { // look once at each word
				latin := false
				wordEnd = i
				for wordEnd < len(s) {
					x, k := utf8.DecodeRuneInString(s[wordEnd:])
					if !unicode.IsLetter(x) && !Invisible(x) {
						break
					}
					latin = latin || x < 128
					wordEnd += k
				}
				for j := i; j > 0; { // and at what stands before
					x, k := utf8.DecodeLastRuneInString(s[:j])
					if !unicode.IsLetter(x) && !Invisible(x) {
						break
					}
					latin = latin || x < 128
					j -= k
				}
				mixed = latin
			}
			if mixed || !foreign {
				r = twins[r]
			}
		default:
			r = fold(r)
		}
		put(r, i)
		i += n
	}
	c.at = append(c.at, len(s))
	c.text = b.String()
	return c.tighten()
}

func word(s string, i int) bool {
	c := s[i-1]
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c == '>'
}

func decoded(m string) rune {
	switch m[0] {
	case '&':
		if r := []rune(html.UnescapeString(m)); len(r) == 1 {
			return r[0]
		}
		return 0
	case '%':
		m = "\\x" + m[1:]
	}
	n, err := strconv.ParseUint(m[2:], 16, 32)
	if err != nil || n >= 0xD800 && n < 0xE000 {
		return 0
	}
	return rune(n)
}

// fold turns styled letters into ordinary ones.
func fold(r rune) rune {
	const abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
	switch {
	case strings.ContainsRune("！，：；？（）", r): // ordinary marks in Chinese and Japanese
	case r >= 0xFF01 && r <= 0xFF5E:
		return r - 0xFEE0
	case r == 0x3000 || r == 0xA0 || r >= 0x2000 && r <= 0x200A:
		return ' '
	case r >= 0x1D400 && r <= 0x1D6A3:
		return rune(abc[(r-0x1D400)%52])
	case r >= 0x1D7CE && r <= 0x1D7FF:
		return '0' + (r-0x1D7CE)%10
	case r >= 0x24B6 && r <= 0x24E9:
		return rune(abc[r-0x24B6])
	case r >= 0x1F130 && r <= 0x1F149:
		return 'A' + r - 0x1F130
	}
	return r
}

var apart = regexp.MustCompile(`(?:[A-Za-z](?:[ ._*|-]{1,4})){7,}[A-Za-z]`)

// tighten joins letters that stand apart, "l i k e  t h i s".
func (c unmasked) tighten() unmasked {
	ms := apart.FindAllStringIndex(c.text, -1)
	if ms == nil {
		return c
	}
	var b strings.Builder
	at, last := make([]int, 0, len(c.at)), 0
	for _, m := range ms {
		b.WriteString(c.text[last:m[0]])
		at = append(at, c.at[last:m[0]]...)
		gap := m[1] // the smallest gap separates letters, a wider one words
		for i, n := m[0], 0; i < m[1]; i++ {
			if letter(c.text[i]) {
				if n > 0 {
					gap = min(gap, n)
				}
				n = 0
			} else {
				n++
			}
		}
		for i := m[0]; i < m[1]; i++ {
			if letter(c.text[i]) {
				b.WriteByte(c.text[i])
				at = append(at, c.at[i])
				continue
			}
			j := i
			for !letter(c.text[j]) {
				j++
			}
			if j-i > gap {
				b.WriteByte(' ')
				at = append(at, c.at[i])
			}
			i = j - 1
		}
		last = m[1]
	}
	b.WriteString(c.text[last:])
	return unmasked{b.String(), append(at, c.at[last:]...)}
}

func letter(c byte) bool { return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' }

var digits = strings.NewReplacer("0", "o", "1", "i", "3", "e", "4", "a", "5", "s", "7", "t", "$", "s", "@", "a")

var leetWord = regexp.MustCompile(`[A-Za-z0-9$@]+`)

// unleet reads "1gn0r3" as "ignore". It gives "" when a text has too few such
// words to be written that way on purpose. The length stays the same.
func unleet(s string) string {
	n, all := 0, 0
	out := leetWord.ReplaceAllStringFunc(s, func(w string) string {
		have, num, at := 0, 0, 0
		all++
		for i := range len(w) {
			if w[i] == '@' {
				at++ // not a sign by itself, since addresses have one
			}
			if letter(w[i]) {
				have++
			} else if strings.IndexByte("013457$@", w[i]) >= 0 {
				num++
			} else {
				return w
			}
		}
		if have == 0 && len(w) > 1 || num == 0 || len(w) > 16 {
			return w
		}
		if len(w) >= 4 && have > 0 && num > at {
			n++
		}
		return digits.Replace(w)
	})
	if n < 3 || n*5 < all {
		return ""
	}
	return out
}

var single = regexp.MustCompile(`(?:\S {1,3}){7,}\S(?:\s|$)`)

// Bare gives a text without its disguise, if it has one, in the ways that keep
// the addresses in it whole.
func Bare(s string) (out []string) {
	c := plain(s).text
	if c != s {
		out = append(out, c)
	}
	if t := unleet(c); t != "" {
		b := []byte(t)
		for i := range b {
			if c[i] == '@' {
				b[i] = '@'
			}
		}
		out = append(out, string(b))
	}
	if t := single.ReplaceAllStringFunc(s, func(m string) string {
		m = strings.ReplaceAll(m, "   ", "\x00")
		return strings.ReplaceAll(strings.ReplaceAll(m, " ", ""), "\x00", " ") + " "
	}); t != s {
		out = append(out, t)
	}
	return
}
