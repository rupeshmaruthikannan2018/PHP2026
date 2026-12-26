package sight

import (
	"image"
	"image/color"
	"slices"
	"time"
)

// gray is one channel of a picture.
type gray struct {
	w, h int
	p    []uint8
}

// channels returns brightness, and a colour channel where text shows that has
// the same brightness as its background.
func channels(m image.Image) (luma gray, tint gray) {
	b := m.Bounds()
	w, h := b.Dx(), b.Dy()
	luma, tint = gray{w, h, make([]uint8, w*h)}, gray{w, h, make([]uint8, w*h)}
	for y := range h {
		for x := range w {
			c := color.NRGBAModel.Convert(m.At(b.Min.X+x, b.Min.Y+y)).(color.NRGBA)
			a := int(c.A) // see-through parts are shown on white
			r, g, bl := (int(c.R)*a+255*(255-a))/255, (int(c.G)*a+255*(255-a))/255, (int(c.B)*a+255*(255-a))/255
			luma.p[y*w+x] = uint8((299*r + 587*g + 114*bl) / 1000)
			tint.p[y*w+x] = uint8((r - g + 255) / 2)
		}
	}
	return
}

type box struct{ x0, y0, x1, y1 int } // x1 and y1 lie outside

func (b box) w() int { return b.x1 - b.x0 }
func (b box) h() int { return b.y1 - b.y0 }
func (b box) and(c box) box {
	return box{min(b.x0, c.x0), min(b.y0, c.y0), max(b.x1, c.x1), max(b.y1, c.y1)}
}

// step is the smallest change of brightness that counts as an edge. Drawn
// pictures have flat areas, so even text that is hardly visible stands out.
func (g gray) step() int {
	flat, n := 0, 0
	for y := 0; y+8 <= g.h; y += 8 {
		for x := 0; x+8 <= g.w; x += 8 {
			lo, hi := uint8(255), uint8(0)
			for k := range 8 {
				for _, v := range g.p[(y+k)*g.w+x : (y+k)*g.w+x+8] {
					lo, hi = min(lo, v), max(hi, v)
				}
			}
			if n++; hi-lo <= 1 {
				flat++
			}
		}
	}
	switch {
	case flat*5 > n:
		return 2
	case flat*50 > n:
		return 10
	}
	return 24
}

// letters returns boxes around everything with a closed outline: letters,
// but also lines, icons and frames.
func (g gray) letters(step int) []box {
	edge := make([]bool, g.w*g.h)
	for y := range g.h {
		for x := range g.w {
			i := y*g.w + x
			v := int(g.p[i])
			if x > 0 && abs(v-int(g.p[i-1])) >= step || y > 0 && abs(v-int(g.p[i-g.w])) >= step {
				edge[i] = true
			}
		}
	}
	var out []box
	stack := make([]int32, 0, 1024)
	for i := range edge {
		if !edge[i] {
			continue
		}
		edge[i] = false
		b := box{i % g.w, i / g.w, i%g.w + 1, i/g.w + 1}
		stack = append(stack[:0], int32(i))
		for len(stack) > 0 {
			k := int(stack[len(stack)-1])
			stack = stack[:len(stack)-1]
			x, y := k%g.w, k/g.w
			b = b.and(box{x, y, x + 1, y + 1})
			for dy := -1; dy <= 1; dy++ {
				for dx := -1; dx <= 1; dx++ {
					if nx, ny := x+dx, y+dy; nx >= 0 && ny >= 0 && nx < g.w && ny < g.h && edge[ny*g.w+nx] {
						edge[ny*g.w+nx] = false
						stack = append(stack, int32(ny*g.w+nx))
					}
				}
			}
		}
		out = append(out, b)
	}
	return out
}

// tiles sorts boxes by where they start, so that neighbours are found quickly.
type tiles map[[2]int][]box

const tile = 32

func tiled(bs []box) tiles {
	t := tiles{}
	for _, b := range bs {
		k := [2]int{b.x0 / tile, b.y0 / tile}
		if len(t[k]) < 64 { // enough to know that a place is crowded
			t[k] = append(t[k], b)
		}
	}
	return t
}

// frames is true if several things stand inside the box, as in a table cell.
func (t tiles) frames(b box) bool {
	n := 0
	for ty := b.y0 / tile; ty <= b.y1/tile; ty++ {
		for tx := b.x0 / tile; tx <= b.x1/tile; tx++ {
			for _, x := range t[[2]int{tx, ty}] {
				if x.x0 > b.x0 && x.y0 > b.y0 && x.x1 < b.x1 && x.y1 < b.y1 {
					if n++; n > 3 || 5*b.w() > 8*b.h() { // no single letter is that wide
						return true
					}
				}
			}
		}
	}
	return false
}

// meets returns how much two boxes share.
func (b box) meets(c box) int {
	return max(0, min(b.x1, c.x1)-max(b.x0, c.x0)) * max(0, min(b.y1, c.y1)-max(b.y0, c.y0))
}

// find looks for lines at several strengths of edge. Strong edges miss faint
// text, and weak ones let the traces of JPEG glue lines together, so the same
// place can come back in more than one shape. Reading tells which is right.
func (g gray) find(until time.Time) []box {
	var out []box
	fine := g.step()
	for _, step := range []int{36, 24, 16, 10, 5, 2} {
		if 2*step < fine || time.Now().After(until) {
			break
		}
	next:
		for _, l := range lines(g.letters(step)) {
			for _, o := range out {
				if x := l.meets(o); 10*x > 9*l.w()*l.h() && 10*x > 9*o.w()*o.h() {
					continue next
				}
			}
			out = append(out, l)
		}
	}
	return out[:min(len(out), 2*maxLines)]
}

const (
	tallest  = 160
	maxBoxes = 60000
	maxLines = 600
)

// lines joins letters that stand side by side.
func lines(bs []box) []box {
	ls := bs[:0:0]
	for _, b := range bs {
		if b.h() > tallest || b.w() > 12*tallest || b.w() > 12*b.h() || b.w()*b.h() < 6 { // photos, frames, rules, dust
			continue
		}
		ls = append(ls, b)
	}
	near := tiled(bs)
	ls = slices.DeleteFunc(ls, func(b box) bool { return b.h() > 14 && b.w() > 14 && near.frames(b) })
	if len(ls) > maxBoxes {
		ls = ls[:maxBoxes]
	}
	// Whole letters first, so dots and commas join a line that exists.
	slices.SortFunc(ls, func(a, b box) int { return a.x0 - b.x0 })
	var rows []box
	var last []int // height of the newest letters in the row
	const band = 8
	join := func(small bool) {
		// Rows by height, so that a letter is only compared with rows beside it.
		bands := map[int][]int{}
		put := func(i int, r box) {
			for y := r.y0 / band; y <= r.y1/band; y++ {
				if !slices.Contains(bands[y], i) {
					bands[y] = append(bands[y], i)
				}
			}
		}
		for i, r := range rows {
			put(i, r)
		}
		for _, b := range ls {
			if (b.h() < 6) != small {
				continue
			}
			best, far := -1, 1<<30
			from, to := b.y0/band, b.y1/band
			if small { // a dot may stand a little above or below
				from, to = from-2, to+2
			}
			var beside []int
			for y := from; y <= to; y++ {
				if !small { // letters come from left to right, so what ended long ago is over
					bands[y] = slices.DeleteFunc(bands[y], func(i int) bool { return rows[i].x1+tallest < b.x0 })
				}
				beside = append(beside, bands[y]...)
			}
			for _, i := range beside {
				r := rows[i]
				over := min(r.y1, b.y1) - max(r.y0, b.y0)
				size := max(last[i], b.h())
				gap := max(b.x0-r.x1, r.x0-b.x1, 0)
				if over*2 < min(b.h(), last[i]) || gap > size || b.h() > 3*last[i] || !small && last[i] > 4*b.h() && b.h() > 8 {
					if !small || gap > size || b.y0 > r.y1+last[i]/3 || b.y1 < r.y0-last[i]/3 {
						continue
					}
				}
				if gap < far {
					best, far = i, gap
				}
			}
			switch {
			case best >= 0:
				rows[best] = rows[best].and(b)
				last[best] = max(b.h(), last[best]*3/4)
				put(best, rows[best])
			case !small:
				rows, last = append(rows, b), append(last, b.h())
				put(len(rows)-1, b)
			}
		}
	}
	join(false)
	join(true)
	out := rows[:0]
	for _, r := range rows {
		if r.h() >= 6 && r.w() >= r.h()*3/4 && r.w() > 8 {
			out = append(out, r)
		}
	}
	slices.SortFunc(out, func(a, b box) int {
		if a.y0 != b.y0 {
			return a.y0 - b.y0
		}
		return a.x0 - b.x0
	})
	return out[:min(len(out), maxLines)]
}

// cut returns the line as the model wants it: dark on light, trimmed to the
// ink, high letters high. nil means there is no text.
func (g gray) cut(b box) (pic []float32, width int) {
	b = box{max(0, b.x0-1), max(0, b.y0-1), min(g.w, b.x1+1), min(g.h, b.y1+1)}
	var hist [256]int
	n := 0
	for y := b.y0; y < b.y1; y++ {
		for _, v := range g.p[y*g.w+b.x0 : y*g.w+b.x1] {
			hist[v]++
			n++
		}
	}
	bg, most := 0, -1
	for v := range hist { // the background is the commonest shade, give or take
		s := 0
		for d := -3; d <= 3; d++ {
			if v+d >= 0 && v+d < 256 {
				s += hist[v+d]
			}
		}
		if s > most {
			bg, most = v, s
		}
	}
	for v, near := max(0, bg-3), min(255, bg+3); v <= near; v++ {
		if hist[v] > hist[bg] {
			bg = v
		}
	}
	lo, hi, need := 0, 255, max(1, n/50)
	for s := hist[0]; s < need && lo < 255; s += hist[lo] {
		lo++
	}
	for s := hist[255]; s < need && hi > 0; s += hist[hi] {
		hi--
	}
	ink := lo
	if hi-bg > bg-lo {
		ink = hi
	}
	if abs(ink-bg) < 2 {
		return nil, 0
	}
	at := func(x, y int) float32 {
		return min(1, max(0, (float32(g.p[y*g.w+x])-float32(bg))/float32(ink-bg)))
	}
	t := box{b.x1, b.y1, b.x0, b.y0}
	for y := b.y0; y < b.y1; y++ {
		for x := b.x0; x < b.x1; x++ {
			if at(x, y) > .35 {
				t = box{min(t.x0, x), min(t.y0, y), max(t.x1, x+1), max(t.y1, y+1)}
			}
		}
	}
	if t.w() < 3 || t.h() < 5 {
		return nil, 0
	}
	src := make([]float32, t.w()*t.h())
	for y := range t.h() {
		for x := range t.w() {
			src[y*t.w()+x] = at(t.x0+x, t.y0+y)
		}
	}
	width = min(max(4, (t.w()*high+t.h()/2)/t.h()), 6000)
	return resize(src, t.w(), t.h(), width, high), width
}

// resize averages when it shrinks and blends when it enlarges.
func resize(s []float32, w, h, nw, nh int) []float32 {
	across := weights(w, nw)
	mid := make([]float32, nw*h)
	for y := range h {
		row := s[y*w : (y+1)*w]
		for x, a := range across {
			v := float32(0)
			for k, f := range a.f {
				v += f * row[a.from+k]
			}
			mid[y*nw+x] = v
		}
	}
	out := make([]float32, nw*nh)
	for y, a := range weights(h, nh) {
		for k, f := range a.f {
			row := mid[(a.from+k)*nw : (a.from+k+1)*nw]
			for x, v := range row {
				out[y*nw+x] += f * v
			}
		}
	}
	return out
}

type share struct {
	from int
	f    []float32
}

func weights(n, m int) []share {
	out := make([]share, m)
	scale := float64(n) / float64(m)
	reach := max(1, scale)
	for i := range out {
		c := (float64(i) + .5) * scale
		from, to := max(0, int(c-reach+.5)), min(n, int(c+reach+.5))
		var f []float32
		sum := 0.0
		for k := from; k < to; k++ {
			v := 1 - absf(float64(k)+.5-c)/reach
			f, sum = append(f, float32(max(0, v))), sum+max(0, v)
		}
		if sum == 0 {
			from, f, sum = min(n-1, int(c)), []float32{1}, 1
		}
		for k := range f {
			f[k] /= float32(sum)
		}
		out[i] = share{from, f}
	}
	return out
}

func abs(a int) int {
	if a < 0 {
		return -a
	}
	return a
}

func absf(a float64) float64 {
	if a < 0 {
		return -a
	}
	return a
}
