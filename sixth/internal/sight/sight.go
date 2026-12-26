// Package sight reads text in pictures, so that orders written into a
// screenshot or a photo are found like any others. A small model made for this
// program (train/train_sight.py) reads one line at a time.
package sight

import (
	"bytes"
	"cmp"
	"compress/gzip"
	_ "embed"
	"encoding/binary"
	"image"
	"image/draw"
	"io"
	"math"
	"runtime"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const (
	high  = 24 // rows of a line picture
	kinds = 96 // nothing, and the 95 printable letters of ASCII
)

//go:embed sight.bin.gz
var packed []byte

type net struct {
	conv  [3]layer
	in    dense
	along []along
	out   dense
	width int
}

type layer struct {
	from, to int
	w, b     []float32 // to × 9 × from
}

type dense struct {
	from, to int
	w, b     []float32 // to × from
}

type along struct {
	step int
	k    []float32 // 7 × width
	mix  dense
}

var load = sync.OnceValue(func() *net {
	z, err := gzip.NewReader(bytes.NewReader(packed))
	if err != nil {
		panic(err)
	}
	raw, err := io.ReadAll(z)
	if err != nil {
		panic(err)
	}
	next := func(n int) []float32 {
		out := make([]float32, n)
		for i := range out {
			out[i] = math.Float32frombits(binary.LittleEndian.Uint32(raw[4*i:]))
		}
		raw = raw[4*n:]
		return out
	}
	width, steps := int(next(1)[0]), int(next(1)[0])
	m := &net{width: width}
	full := func(a, b int) dense { return dense{a, b, next(a * b), next(b)} }
	for i, c := range []int{1, 16, 32} {
		m.conv[i] = layer{c, []int{16, 32, 64}[i], next(9 * c * []int{16, 32, 64}[i]), next([]int{16, 32, 64}[i])}
	}
	m.in = full(3*64, width)
	for range steps {
		m.along = append(m.along, along{int(next(1)[0]), next(7 * width), full(width, width)})
	}
	m.out = full(width, kinds)
	return m
})

// Line is one line of text and where it stands.
type Line struct {
	Text string
	Box  image.Rectangle
	Sure float64 // how sure the model was, on average
}

// Limits, so that a picture made for it cannot keep the guard busy.
const (
	MaxPixels = 40 << 20
	patience  = 5 * time.Second
)

// Read returns the lines in a picture, from top to bottom. whole is false if
// there was more in it than could be read in the time.
func Read(m image.Image) (out []Line, whole bool) {
	b := m.Bounds()
	if b.Dx() < 12 || b.Dy() < 8 {
		return nil, true
	}
	if b.Dx()*b.Dy() > MaxPixels {
		return nil, false
	}
	until := time.Now().Add(patience)
	luma, tint := channels(m)
	out = luma.read(b.Min, until)
	// Text in a colour that is as bright as its background.
	for _, l := range tint.read(b.Min, until) {
		seen := false
		for _, o := range out {
			x := o.Box.Intersect(l.Box)
			seen = seen || 2*x.Dx()*x.Dy() > l.Box.Dx()*l.Box.Dy()
		}
		if !seen {
			out = append(out, l)
		}
	}
	return out, time.Now().Before(until)
}

func (g gray) read(shift image.Point, until time.Time) []Line {
	ls := g.find(until)
	got := make([]Line, len(ls))
	var next atomic.Int64
	var wg sync.WaitGroup
	for range min(len(ls), max(1, runtime.GOMAXPROCS(0))) {
		wg.Go(func() {
			for i := int(next.Add(1)) - 1; i < len(ls) && time.Now().Before(until); i = int(next.Add(1)) - 1 {
				if pic, w := g.cut(ls[i]); pic != nil {
					t, sure := load().line(pic, w)
					l := ls[i]
					got[i] = Line{t, image.Rect(l.x0, l.y0, l.x1, l.y1).Add(shift), sure}
				}
			}
		})
	}
	wg.Wait()
	// Of shapes that lie over each other, the one that reads best stays.
	worth := func(l Line) float64 { return l.Sure * l.Sure * l.Sure * l.Sure * float64(len(l.Text)) }
	slices.SortStableFunc(got, func(a, b Line) int { return cmp.Compare(worth(b), worth(a)) })
	var out []Line
next:
	for _, l := range got {
		if len(strings.TrimSpace(l.Text)) < 2 || l.Sure < .6 {
			continue
		}
		for _, o := range out {
			x := o.Box.Intersect(l.Box)
			if 4*x.Dx()*x.Dy() > min(l.Box.Dx()*l.Box.Dy(), o.Box.Dx()*o.Box.Dy()) {
				continue next
			}
		}
		out = append(out, l)
	}
	out = g.mend(out, shift, until)
	slices.SortFunc(out, func(a, b Line) int {
		return cmp.Or(a.Box.Min.Y-b.Box.Min.Y, a.Box.Min.X-b.Box.Min.X)
	})
	return out
}

// mend reads two pieces of a line again as one, if a hole between them has
// letters that were not found the first time.
func (g gray) mend(ls []Line, shift image.Point, until time.Time) []Line {
	for i := 0; i < len(ls); i++ {
		for j := 0; j < len(ls) && time.Now().Before(until); j++ {
			a, b := ls[i].Box, ls[j].Box
			if gap := b.Min.X - a.Max.X; i == j || gap < a.Dy()/2 || !beside(a, b, 6) {
				continue
			}
			both := a.Union(b)
			r := both.Sub(shift)
			pic, w := g.cut(box{r.Min.X, r.Min.Y, r.Max.X, r.Max.Y})
			if pic == nil {
				continue
			}
			t, sure := load().line(pic, w)
			if sure > .85 && len(t) > len(ls[i].Text)+len(ls[j].Text)+3 {
				ls[i] = Line{t, both, sure}
				ls = slices.Delete(ls, j, j+1)
				i = -1 // the longer line may go on
				break
			}
		}
	}
	return ls
}

// Text joins lines into one text and tells where each of them stands in it.
// Lines of one column follow each other, so that a sentence that runs over
// several lines can be read as one.
func Text(ls []Line) (string, [][2]int) {
	var b strings.Builder
	at := make([][2]int, len(ls))
	used := make([]bool, len(ls))
	// A line that came in pieces is read from its left end, even when a piece
	// further right stands a little higher.
	start := func(k int) int {
		for again := k >= 0; again; {
			again = false
			for j := range ls {
				if !used[j] && follows(ls[j].Box, ls[k].Box) {
					k, again = j, true
					break
				}
			}
		}
		return k
	}
	for i := range ls {
		if used[i] {
			continue
		}
		for k := start(i); k >= 0; {
			used[k] = true
			at[k][0] = b.Len()
			b.WriteString(ls[k].Text)
			at[k][1] = b.Len()
			cur, next, sep := ls[k].Box, -1, "\n"
			for j := range ls {
				if n := ls[j].Box; !used[j] && follows(cur, n) {
					next, sep = j, " " // further right on the same line
					break
				}
			}
			for j := 0; j < len(ls) && next < 0; j++ {
				n := ls[j].Box
				if used[j] || n.Dy() > 2*cur.Dy() || cur.Dy() > 2*n.Dy() {
					continue
				}
				if gap := n.Min.Y - cur.Max.Y; gap > -cur.Dy()/2 && gap < max(cur.Dy(), n.Dy()) && n.Min.X < cur.Max.X && n.Max.X > cur.Min.X && abs(n.Min.X-ls[i].Box.Min.X) < 6*cur.Dy() {
					next = j
					if n.Dx() < cur.Dx()*5/4 && !strings.HasSuffix(ls[k].Text, ".") && gap < cur.Dy()*2/3 {
						sep = " "
					}
				}
			}
			if next < 0 {
				b.WriteString("\n\n")
			} else {
				b.WriteString(sep)
			}
			k = start(next)
		}
	}
	return b.String(), at
}

// follows is true if n goes on where cur ends, on the same line.
func follows(cur, n image.Rectangle) bool { return beside(cur, n, 2) }

// beside allows a gap of so many line heights.
func beside(cur, n image.Rectangle, gap int) bool {
	h := min(n.Max.Y, cur.Max.Y) - max(n.Min.Y, cur.Min.Y)
	return n.Dy() <= 2*cur.Dy() && cur.Dy() <= 2*n.Dy() && 2*h > min(n.Dy(), cur.Dy()) && n.Min.X >= cur.Max.X-2 && n.Min.X-cur.Max.X < gap*cur.Dy()
}

// Cover paints over parts of a picture.
func Cover(m image.Image, rs []image.Rectangle) image.Image {
	out := image.NewNRGBA(m.Bounds())
	draw.Draw(out, out.Bounds(), m, m.Bounds().Min, draw.Src)
	for _, r := range rs {
		draw.Draw(out, r.Inset(-3), image.Black, image.Point{}, draw.Src)
	}
	return out
}

func (m *net) line(pic []float32, w int) (string, float64) {
	if w%2 == 1 { // the first layer takes columns in pairs
		p := make([]float32, high*(w+1))
		for y := range high {
			copy(p[y*(w+1):], pic[y*w:(y+1)*w])
		}
		pic, w = p, w+1
	}
	x, h := pic, high
	for i, l := range m.conv {
		x = l.run(x, h, w)
		if i == 0 {
			x, h, w = pool(x, h, w, l.to, 2)
		} else {
			x, h, w = pool(x, h, w, l.to, 1)
		}
	}
	// The three rows that are left stand on top of each other.
	c := m.conv[2].to
	col := make([]float32, h*c)
	d := m.width
	a := make([]float32, w*d)
	for t := range w {
		for y := range h {
			copy(col[y*c:(y+1)*c], x[(y*w+t)*c:])
		}
		m.in.run(col, a[t*d:(t+1)*d], true)
	}
	tmp, add := make([]float32, d), make([]float32, d)
	for _, l := range m.along {
		b := make([]float32, w*d)
		for t := range w {
			clear(tmp)
			for k := range 7 {
				if s := t + (k-3)*l.step; s >= 0 && s < w {
					f, v := l.k[k*d:(k+1)*d], a[s*d:(s+1)*d]
					for i := range tmp {
						tmp[i] += f[i] * v[i]
					}
				}
			}
			l.mix.run(tmp, add, true)
			o := b[t*d : (t+1)*d]
			for i, v := range a[t*d : (t+1)*d] {
				o[i] = v + add[i]
			}
		}
		a = b
	}
	var s strings.Builder
	score := make([]float32, kinds)
	last, sum, n := 0, 0.0, 0
	for t := range w {
		m.out.run(a[t*d:(t+1)*d], score, false)
		best := 0
		for i, v := range score {
			if v > score[best] {
				best = i
			}
		}
		if best != 0 && best != last {
			all := 0.0
			for _, v := range score {
				all += math.Exp(float64(v - score[best]))
			}
			s.WriteByte(byte(best + 31))
			sum += 1 / all
			n++
		}
		last = best
	}
	return s.String(), sum / float64(max(n, 1))
}

func (l dense) run(x, out []float32, cut bool) {
	for o := range out {
		v := l.b[o] + dot(l.w[o*l.from:(o+1)*l.from], x)
		if cut && v < 0 {
			v = 0
		}
		out[o] = v
	}
}

// run is a 3 × 3 convolution with zeros around the picture.
func (l layer) run(x []float32, h, w int) []float32 {
	out := make([]float32, h*w*l.to)
	c := l.from
	near := make([]float32, 9*c)
	for y := range h {
		for t := range w {
			for dy := range 3 {
				for dx := range 3 {
					d := near[(dy*3+dx)*c : (dy*3+dx+1)*c]
					if sy, sx := y+dy-1, t+dx-1; sy >= 0 && sy < h && sx >= 0 && sx < w {
						copy(d, x[(sy*w+sx)*c:])
					} else {
						clear(d)
					}
				}
			}
			o := out[(y*w+t)*l.to : (y*w+t+1)*l.to]
			for k := range o {
				o[k] = max(0, l.b[k]+dot(l.w[k*9*c:(k+1)*9*c], near))
			}
		}
	}
	return out
}

// pool keeps the largest of two rows, and of across columns.
func pool(x []float32, h, w, c, across int) ([]float32, int, int) {
	nh, nw := h/2, w/across
	out := make([]float32, nh*nw*c)
	for y := range nh {
		for t := range nw {
			o := out[(y*nw+t)*c : (y*nw+t+1)*c]
			copy(o, x[(2*y*w+t*across)*c:])
			for dy := range 2 {
				for dx := range across {
					for i, v := range x[((2*y+dy)*w+t*across+dx)*c : ((2*y+dy)*w+t*across+dx+1)*c] {
						o[i] = max(o[i], v)
					}
				}
			}
		}
	}
	return out, nh, nw
}

func dot(a, b []float32) float32 {
	b = b[:len(a)]
	var s0, s1, s2, s3 float32
	i := 0
	for ; i+4 <= len(a); i += 4 {
		s0 += a[i] * b[i]
		s1 += a[i+1] * b[i+1]
		s2 += a[i+2] * b[i+2]
		s3 += a[i+3] * b[i+3]
	}
	for ; i < len(a); i++ {
		s0 += a[i] * b[i]
	}
	return s0 + s1 + s2 + s3
}
