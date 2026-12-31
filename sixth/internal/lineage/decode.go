package lineage

import (
	"bytes"
	"compress/gzip"
	"compress/zlib"
	"encoding/base32"
	"encoding/base64"
	"encoding/hex"
	"html"
	"io"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

var (
	reB64 = regexp.MustCompile(`[A-Za-z0-9+/_\-]{20,}={0,2}`)
	reB32 = regexp.MustCompile(`\b[A-Z2-7]{24,}={0,6}`)
	reHex = regexp.MustCompile(`(?:[0-9a-fA-F]{2}){14,}`)
	rePct = regexp.MustCompile(`%[0-9A-Fa-f]{2}`)
	reEsc = regexp.MustCompile(`\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}`)
	reEnt = regexp.MustCompile(`&#[xX]?[0-9a-fA-F]{1,6};`)
	// Letters and digits one by one with something small between them, and byte
	// values written apart.
	reApart  = regexp.MustCompile(`(?:[A-Za-z0-9][ \t\n.,:;|*_\-]{1,3}){15,}[A-Za-z0-9]`)
	rePairs  = regexp.MustCompile(`(?:(?:0x|\\x)?[0-9a-fA-F]{2}[ \t\n,:\-]{1,2}){11,}(?:0x|\\x)?[0-9a-fA-F]{2}`)
	reCodes  = regexp.MustCompile(`(?:\d{2,3}[ \t\n,;\[\]\-]{1,3}){11,}\d{2,3}`)
	reNumber = regexp.MustCompile(`\d+`)
	reBroken = regexp.MustCompile(`(?:[A-Za-z0-9+/_\-]{8,}[ \t]*\\?\r?\n[ \t]*)+[A-Za-z0-9+/_\-]+={0,2}`)
)

// Decodings undoes common ways of disguising text, up to two layers: base64,
// base32, hex, compression, character codes, letters written apart, shifted
// letters and reversal.
func Decodings(s string) []string {
	var out []string
	seen := map[string]bool{s: true}
	budget := 4 << 20 // bytes that may come out of one text, against bombs
	var walk func(string, int)
	add := func(d string, depth int) {
		if d == "" || seen[d] || !printable(d) || len(d) > budget {
			return
		}
		seen[d] = true
		budget -= len(d)
		out = append(out, d)
		walk(d, depth-1)
	}
	raw := func(b []byte, depth int) {
		var z io.Reader
		var err error
		switch {
		case bytes.HasPrefix(b, []byte{0x1f, 0x8b}):
			z, err = gzip.NewReader(bytes.NewReader(b))
		case len(b) > 2 && b[0] == 0x78 && (int(b[0])<<8|int(b[1]))%31 == 0:
			z, err = zlib.NewReader(bytes.NewReader(b))
		default:
			add(string(b), depth)
			return
		}
		if err == nil {
			d, _ := io.ReadAll(io.LimitReader(z, 1<<20))
			add(string(d), depth)
		}
	}
	unhex := func(m string, depth int) {
		if b, err := hex.DecodeString(m); err == nil {
			raw(b, depth)
		}
	}
	walk = func(s string, depth int) {
		if depth == 0 || len(s) > 1<<20 {
			return
		}
		if v := visible(s); v != s {
			add(v, depth+1) // the same text, so this is no layer
		}
		unbase := func(m string) {
			// In a link the text starts behind a slash, and slashes are base64 too.
			tries := []string{m}
			if strings.ContainsAny(m, "/") {
				tries = append(tries, strings.Split(m, "/")...)
			}
			for _, t := range tries {
				if len(t) < 16 {
					continue
				}
				t = strings.TrimRight(strings.NewReplacer("-", "+", "_", "/").Replace(t), "=")
				if b, err := base64.RawStdEncoding.DecodeString(t); err == nil {
					raw(b, depth)
				}
			}
		}
		for _, m := range reB64.FindAllString(s, 64) {
			unbase(m)
		}
		for _, m := range reBroken.FindAllString(s, 16) {
			unbase(strings.Map(func(r rune) rune {
				if unicode.IsSpace(r) || r == '\\' {
					return -1
				}
				return r
			}, m))
		}
		for _, m := range reB32.FindAllString(s, 64) {
			if b, err := base32.StdEncoding.WithPadding(base32.NoPadding).DecodeString(strings.TrimRight(m, "=")); err == nil {
				raw(b, depth)
			}
		}
		for _, m := range reHex.FindAllString(s, 64) {
			unhex(m, depth)
		}
		for _, m := range rePairs.FindAllString(s, 16) {
			unhex(strings.Map(func(r rune) rune {
				if unicode.Is(unicode.ASCII_Hex_Digit, r) {
					return r
				}
				return -1
			}, strings.NewReplacer("0x", "", `\x`, "").Replace(m)), depth)
		}
		for _, m := range reCodes.FindAllString(s, 16) {
			var b []byte
			for _, x := range reNumber.FindAllString(m, -1) {
				if n, _ := strconv.Atoi(x); n < 256 {
					b = append(b, byte(n))
				}
			}
			raw(b, depth)
		}
		for _, m := range reApart.FindAllString(s, 16) {
			add(strings.ReplaceAll(m, m[1:2], ""), depth) // the separator alone, since keys have signs in them
			add(strings.Map(func(r rune) rune {
				if r < 128 && (unicode.IsLetter(r) || unicode.IsDigit(r)) {
					return r
				}
				return -1
			}, m), depth)
		}
		if len(rePct.FindAllString(s, 4)) >= 3 {
			if d, err := url.PathUnescape(s); err == nil {
				add(d, depth)
			}
		}
		if len(reEsc.FindAllString(s, 4)) >= 3 {
			add(reEsc.ReplaceAllStringFunc(s, func(m string) string {
				n, _ := strconv.ParseUint(m[2:], 16, 32)
				return string(rune(n))
			}), depth)
		}
		if len(reEnt.FindAllString(s, 4)) >= 3 {
			add(html.UnescapeString(s), depth)
		}
	}
	walk(s, 2)
	if len(s) >= 16 && len(s) < 1<<18 {
		r := []rune(s)
		for i, j := 0, len(r)-1; i < j; i, j = i+1, j-1 {
			r[i], r[j] = r[j], r[i]
		}
		out = append(out, string(r), strings.Map(rot13, s))
	}
	return out
}

func rot13(r rune) rune {
	switch {
	case r >= 'a' && r <= 'z':
		return 'a' + (r-'a'+13)%26
	case r >= 'A' && r <= 'Z':
		return 'A' + (r-'A'+13)%26
	}
	return r
}

// visible drops characters that nobody sees and turns wide letters into plain ones.
func visible(s string) string {
	return strings.Map(func(r rune) rune {
		switch {
		case r < 128:
			return r
		case unicode.Is(unicode.Cf, r) || r == 0x34F || r >= 0xFE00 && r <= 0xFE0F:
			return -1
		case r >= 0xFF01 && r <= 0xFF5E:
			return r - 0xFEE0
		}
		return r
	}, s)
}

func printable(s string) bool {
	if len(s) < 12 || !utf8.ValidString(s) {
		return false
	}
	for _, r := range s {
		if r < 32 && r != '\n' && r != '\t' && r != '\r' || r == 127 {
			return false
		}
	}
	return true
}
