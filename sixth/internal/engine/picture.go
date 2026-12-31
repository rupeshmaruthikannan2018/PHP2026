package engine

import (
	"bytes"
	"encoding/base64"
	"image"
	"image/gif"
	"image/jpeg"
	"image/png"
	"strings"
	"unicode/utf8"

	_ "golang.org/x/image/webp"

	"checkpost/internal/model"
	"checkpost/internal/sight"
)

// picture is a PNG, JPEG, GIF or WebP that came as text, as MCP sends pictures.
type picture struct {
	head string // "data:image/png;base64," if it was there
	kind string
	img  image.Image
}

var starts = map[string]string{"iVBORw0KGgo": "png", "/9j/": "jpeg", "R0lGOD": "gif", "UklGR": "webp"}

// asPicture recognises a picture by its first bytes, since a server chooses
// the names of its own fields.
func asPicture(s string) *picture {
	p := picture{}
	if strings.HasPrefix(s, "data:image/") {
		i := strings.Index(s[:min(len(s), 100)], "base64,")
		if i < 0 {
			return nil
		}
		p.head, s = s[:i+7], s[i+7:]
	}
	for b, k := range starts {
		if strings.HasPrefix(s, b) {
			p.kind = k
		}
	}
	if p.kind == "" || len(s) < 80 {
		return nil
	}
	raw, err := unbase(s)
	if err != nil {
		return nil
	}
	c, _, err := image.DecodeConfig(bytes.NewReader(raw))
	if err != nil {
		return nil
	}
	if c.Width > 1<<15 || c.Height > 1<<15 || c.Width*c.Height > sight.MaxPixels {
		return &p // without the picture: nobody has read it
	}
	if p.img, _, err = image.Decode(bytes.NewReader(raw)); err != nil {
		return nil
	}
	return &p
}

func unbase(s string) ([]byte, error) {
	s = strings.NewReplacer("\n", "", "\r", "", " ", "").Replace(s)
	if b, err := base64.StdEncoding.DecodeString(s); err == nil {
		return b, nil
	}
	return base64.RawStdEncoding.DecodeString(strings.TrimRight(s, "="))
}

func (p *picture) encode(m image.Image) (string, bool) {
	var b bytes.Buffer
	var err error
	switch p.kind {
	case "png", "webp": // Go cannot write WebP, see asPNG
		err = png.Encode(&b, m)
	case "jpeg":
		err = jpeg.Encode(&b, m, &jpeg.Options{Quality: 90})
	default:
		err = gif.Encode(&b, m, nil)
	}
	return strings.Replace(p.head, "image/webp", "image/png", 1) + base64.StdEncoding.EncodeToString(b.Bytes()), err == nil
}

// seenIn is what a picture says and where.
type seenIn struct {
	text  string
	at    [][2]int
	lines []sight.Line
	whole bool
}

func (p *picture) read() (s seenIn) {
	if p.img == nil {
		return
	}
	s.lines, s.whole = sight.Read(p.img)
	s.text, s.at = sight.Text(s.lines)
	return
}

// where returns the places in the picture that show parts of the text.
func (s seenIn) where(spans []model.Span) (out []image.Rectangle) {
	for i, a := range s.at {
		for _, sp := range spans {
			if a[0] < sp.End && sp.Start < a[1] {
				out = append(out, s.lines[i].Box)
				break
			}
		}
	}
	return
}

// asPNG corrects the kind that is written next to a WebP picture which became
// a PNG when it was painted over.
func asPNG(v any) {
	switch x := v.(type) {
	case obj:
		png := false
		for _, y := range x {
			s, ok := y.(string)
			png = png || ok && strings.HasPrefix(s, "iVBORw0KGgo")
			asPNG(y)
		}
		for k, y := range x {
			if y == "image/webp" && png {
				x[k] = "image/png"
			}
		}
	case []any:
		for _, y := range x {
			asPNG(y)
		}
	}
}

// asText returns the text of a file that came in base64, such as a page, a
// letter or an SVG drawing.
func asText(s string) (string, bool) {
	if len(s) < 40 || len(s) > 16<<20 || strings.ContainsAny(s[:40], " {}<>\"") {
		return "", false
	}
	b, err := unbase(s)
	if err != nil || !utf8.Valid(b) || bytes.IndexByte(b, ' ') < 0 {
		return "", false
	}
	for _, c := range b {
		if c < 32 && c != '\n' && c != '\r' && c != '\t' {
			return "", false
		}
	}
	return string(b), true
}
