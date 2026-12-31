package secrets

import (
	"math/big"
	"regexp"
	"strings"
)

// Personal numbers have no fixed letters in front, but most carry a check
// digit. Only numbers that pass their own check count, so an order number or a
// timestamp is hardly ever mistaken for one.
var (
	cardNo  = regexp.MustCompile(`\b(?:2[2-7]|[4-6]\d)\d{2}(?:[ -]?\d{4}){3}\b|\b3[47]\d{2}[ -]?\d{6}[ -]?\d{5}\b`)
	ibanNo  = regexp.MustCompile(`\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b`)
	aadhaar = regexp.MustCompile(`\b[2-9]\d{3}([ -]?)\d{4}[ -]?\d{4}\b`)
	pan     = regexp.MustCompile(`\b[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]\b`)
	ssn     = regexp.MustCompile(`\b(\d{3})-(\d{2})-(\d{4})\b`)
	idWords = regexp.MustCompile(`(?i)aadha?ar|\buid(?:ai)?\b|आधार|ஆதார்`)
)

// Personal finds payment cards, bank accounts and identity numbers.
func Personal(s string) []Hit {
	var hits []Hit
	add := func(a, b int, kind string) {
		for _, h := range hits {
			if a < h.End && b > h.Start {
				return
			}
		}
		hits = append(hits, Hit{a, b, kind})
	}
	part := func(a, b int) bool { // a piece of something longer, such as 1.2345 or an id with dashes
		joins := func(c byte) bool { return strings.IndexByte("-./_=+&", c) >= 0 }
		alnum := func(i int) bool {
			return i >= 0 && i < len(s) && (s[i] >= '0' && s[i] <= '9' || s[i] >= 'a' && s[i] <= 'z' || s[i] >= 'A' && s[i] <= 'Z')
		}
		return a > 0 && (s[a-1] == '-' || s[a-1] == '.' || s[a-1] == '_') && alnum(a-2) || b < len(s) && joins(s[b]) && alnum(b+1) && s[b] != '&' && s[b] != '/'
	}
	for _, m := range ibanNo.FindAllStringIndex(s, 5000) {
		// The next word can look like one more group, so shorter readings count too.
		for b := m[1]; b-m[0] >= 15; b = m[0] + max(0, strings.LastIndexByte(s[m[0]:b], ' ')) {
			if iban(s[m[0]:b]) {
				add(m[0], b, "bank account number")
				break
			}
		}
	}
	for _, m := range cardNo.FindAllStringIndex(s, 5000) {
		if d := onlyDigits(s[m[0]:m[1]]); !part(m[0], m[1]) && luhn(d) && !dull(d) {
			add(m[0], m[1], "payment card number")
		}
	}
	for _, m := range aadhaar.FindAllStringSubmatchIndex(s, 5000) {
		d := onlyDigits(s[m[0]:m[1]])
		// One number in ten passes the check by chance, so a bare run of
		// digits needs the word next to it.
		near := idWords.MatchString(s[max(0, m[0]-60):m[0]])
		if (m[2] < m[3] && s[m[0]+4] == s[m[0]+9] || near) && !part(m[0], m[1]) && verhoeff(d) && !dull(d) {
			add(m[0], m[1], "Aadhaar number")
		}
	}
	for _, m := range pan.FindAllStringIndex(s, 5000) {
		if !part(m[0], m[1]) {
			add(m[0], m[1], "PAN")
		}
	}
	for _, m := range ssn.FindAllStringSubmatchIndex(s, 5000) {
		if a := s[m[2]:m[3]]; a != "000" && a != "666" && a < "900" && s[m[4]:m[5]] != "00" && s[m[6]:m[7]] != "0000" && !part(m[0], m[1]) {
			add(m[0], m[1], "social security number")
		}
	}
	return hits
}

// Plain is a personal number without its spaces and dashes.
func Plain(s string) string {
	return strings.Map(func(r rune) rune {
		if r == ' ' || r == '-' {
			return -1
		}
		return r
	}, s)
}

// Tail names a personal number by its last four letters.
func Tail(kind, s string) string {
	p := Plain(s)
	return kind + " ending in " + p[max(0, len(p)-4):]
}

func onlyDigits(s string) string {
	return strings.Map(func(r rune) rune {
		if r < '0' || r > '9' {
			return -1
		}
		return r
	}, s)
}

// dull is true for one digit over and over, written as filler.
func dull(d string) bool { return strings.Trim(d, d[:1]) == "" }

func luhn(d string) bool {
	sum := 0
	for i := range len(d) {
		n := int(d[len(d)-1-i] - '0')
		if i%2 == 1 {
			if n *= 2; n > 9 {
				n -= 9
			}
		}
		sum += n
	}
	return sum%10 == 0
}

func iban(s string) bool {
	s = strings.ReplaceAll(s, " ", "")
	if len(s) < 15 || len(s) > 34 {
		return false
	}
	var b strings.Builder
	for _, r := range s[4:] + s[:4] {
		if r >= 'A' && r <= 'Z' {
			b.WriteString([]string{"1", "2", "3"}[(r-'A'+10)/10-1])
			b.WriteByte(byte('0' + (r-'A'+10)%10))
		} else {
			b.WriteRune(r)
		}
	}
	n, ok := new(big.Int).SetString(b.String(), 10)
	return ok && new(big.Int).Mod(n, big.NewInt(97)).Int64() == 1
}

// verhoeff checks the last digit of an Aadhaar number.
func verhoeff(d string) bool {
	mul := func(a, b int) int { // in the group of turns and flips of a pentagon
		switch {
		case a < 5 && b < 5:
			return (a + b) % 5
		case a < 5:
			return (a+b)%5 + 5
		case b < 5:
			return (a-b+5)%5 + 5
		}
		return (a - b + 5) % 5
	}
	turn := [10]int{1, 5, 7, 6, 2, 8, 3, 0, 9, 4}
	c := 0
	for i := range len(d) {
		n := int(d[len(d)-1-i] - '0')
		for range i % 8 {
			n = turn[n]
		}
		c = mul(c, n)
	}
	return c == 0
}
