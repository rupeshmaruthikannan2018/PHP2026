// Package reader runs a small transformer that marks, word by word, text that
// gives orders to an AI assistant. It is trained by train/train_reader.py and
// runs here without any library.
package reader

import (
	"bufio"
	"bytes"
	"compress/gzip"
	_ "embed"
	"encoding/binary"
	"io"
	"math"
	"runtime"
	"strings"
	"sync"
)

//go:embed reader.bin.gz
var packed []byte

const (
	width = 384
	heads = 12
	part  = width / heads
	inner = 4 * width
	view  = 126 // tokens read at a time, between the two marks for start and end
	step  = view / 2
)

type dense struct {
	w []float32 // one row of weights for each output
	b []float32
}

type layer struct {
	q, k, v, o, up, down dense
	n1, b1, n2, b2       []float32
}

// Model holds the weights. The word table stays in small numbers, since only a
// few rows of it are used at a time.
type Model struct {
	vocab  map[string]int32
	word   []int8
	scale  []float32
	pos    []float32
	n0, b0 []float32
	layers []layer
	head   []float32
	bias   float32
}

// Load unpacks the model on first use. It takes about a third of a second.
var Load = sync.OnceValue(func() *Model {
	z, err := gzip.NewReader(bytes.NewReader(packed))
	if err != nil {
		panic(err)
	}
	r := bufio.NewReaderSize(z, 1<<20)
	num := func() int {
		var b [4]byte
		if _, err := io.ReadFull(r, b[:]); err != nil {
			panic(err)
		}
		return int(binary.LittleEndian.Uint32(b[:]))
	}
	small := func(n int) []int8 {
		b := make([]byte, n)
		if _, err := io.ReadFull(r, b); err != nil {
			panic(err)
		}
		out := make([]int8, n)
		for i, x := range b {
			out[i] = int8(x)
		}
		return out
	}
	real := func(n int) []float32 {
		out := make([]float32, n)
		if err := binary.Read(r, binary.LittleEndian, out); err != nil {
			panic(err)
		}
		return out
	}
	m := &Model{vocab: map[string]int32{}}
	words := make([]byte, num())
	layers := num()
	if _, err := io.ReadFull(r, words); err != nil {
		panic(err)
	}
	list := strings.Split(string(words), "\n")
	for i, w := range list {
		m.vocab[w] = int32(i)
	}
	m.scale = real(len(list))
	m.word = small(len(list) * width)
	m.pos = real((view + 2) * width)
	m.n0, m.b0 = real(width), real(width)
	matrix := func(out, in int) dense {
		s, q := real(out), small(out*in)
		d := dense{w: make([]float32, out*in), b: real(out)}
		for i := range d.w {
			d.w[i] = float32(q[i]) * s[i/in]
		}
		return d
	}
	for range layers {
		var l layer
		l.q, l.k, l.v, l.o = matrix(width, width), matrix(width, width), matrix(width, width), matrix(width, width)
		l.up, l.down = matrix(inner, width), matrix(width, inner)
		l.n1, l.b1, l.n2, l.b2 = real(width), real(width), real(width), real(width)
		m.layers = append(m.layers, l)
	}
	m.head = real(width)
	m.bias = real(1)[0]
	return m
})

// apply computes d(x) for each of the rows of x.
func (d dense) apply(x, out []float32, in int) {
	n, t := len(d.b), len(x)/in
	var s [4]float32
	for k := 0; k < n; k += 8 { // a block that stays in the fastest memory
		for i := range t {
			row, to := x[i*in:(i+1)*in], out[i*n:(i+1)*n]
			for j := k; j < min(k+8, n); j += 4 {
				dot4(row, d.w[j*in:(j+4)*in], &s)
				to[j], to[j+1], to[j+2], to[j+3] = s[0]+d.b[j], s[1]+d.b[j+1], s[2]+d.b[j+2], s[3]+d.b[j+3]
			}
		}
	}
}

func norm(x, w, b []float32) {
	for ; len(x) > 0; x = x[width:] {
		r := x[:width]
		var sum, sq float32
		for _, v := range r {
			sum += v
		}
		sum /= width
		for _, v := range r {
			sq += (v - sum) * (v - sum)
		}
		s := float32(1 / math.Sqrt(float64(sq/width)+1e-12))
		for i, v := range r {
			r[i] = (v-sum)*s*w[i] + b[i]
		}
	}
}

var bend = func() (t [4098]float32) { // the gelu curve from -8 to 8
	for i := range t {
		x := float64(i)/256 - 8
		t[i] = float32(x * .5 * (1 + math.Erf(x/math.Sqrt2)))
	}
	return
}()

func gelu(x []float32) {
	for i, v := range x {
		switch {
		case v >= 8:
		case v <= -8:
			x[i] = 0
		default:
			p := (v + 8) * 256
			j := int(p)
			x[i] = bend[j] + (bend[j+1]-bend[j])*(p-float32(j))
		}
	}
}

var fall = func() (t [3586]float32) { // e to the power of -x, from 0 to 14
	for i := range t {
		t[i] = float32(math.Exp(-float64(i) / 256))
	}
	return
}()

func decay(x float32) float32 {
	if x >= 14 {
		return 0
	}
	p := x * 256
	i := int(p)
	return fall[i] + (fall[i+1]-fall[i])*(p-float32(i))
}

// room is the working memory for one window.
type room struct{ x, q, k, v, y, z, up, key, val, a []float32 }

var rooms = sync.Pool{New: func() any {
	n := (view + 2) * width
	f := func(n int) []float32 { return make([]float32, n) }
	return &room{f(n), f(n), f(n), f(n), f(n), f(n), f(4 * n), f((view + 5) * part), f((view + 18) * part), f(view + 18)}
}}

// read gives each token of one window a value; above 0 is more likely an order than not.
func (m *Model) read(ids []int32, out []float32) {
	r := rooms.Get().(*room)
	defer rooms.Put(r)
	t := len(ids)
	n := t * width
	x := r.x[:n]
	for i, id := range ids {
		s := m.scale[id]
		row, pos := m.word[int(id)*width:][:width], m.pos[i*width:][:width]
		for j := range row {
			x[i*width+j] = float32(row[j])*s + pos[j]
		}
	}
	norm(x, m.n0, m.b0)
	up4, up16 := (t+3)&^3, (t+15)&^15
	for l := range m.layers {
		l := &m.layers[l]
		l.q.apply(x, r.q[:n], width)
		l.k.apply(x, r.k[:n], width)
		l.v.apply(x, r.v[:n], width)
		for h := range heads {
			for i := range t {
				copy(r.key[i*part:(i+1)*part], r.k[i*width+h*part:])
			}
			clear(r.key[t*part : up4*part])
			for c := range part { // turned around, so that the sums below are products too
				row := r.val[c*up16:][:up16]
				for i := range t {
					row[i] = r.v[i*width+h*part+c]
				}
				clear(row[t:])
			}
			for i := range t {
				q := r.q[i*width+h*part:][:part]
				a := r.a[:up16]
				top := float32(math.Inf(-1))
				for j := 0; j < up4; j += 4 {
					dot4(q, r.key[j*part:(j+4)*part], (*[4]float32)(a[j:]))
				}
				for _, v := range a[:t] {
					top = max(top, v)
				}
				var sum float32
				for j, v := range a[:t] {
					a[j] = decay((top - v) * 0.17677669529663687) // 1/sqrt(part)
					sum += a[j]
				}
				for j := range t {
					a[j] /= sum
				}
				clear(a[t:])
				y := r.y[i*width+h*part:][:part]
				for c := 0; c < part; c += 4 {
					dot4(a, r.val[c*up16:(c+4)*up16], (*[4]float32)(y[c:]))
				}
			}
		}
		l.o.apply(r.y[:n], r.z[:n], width)
		for i := range x {
			x[i] += r.z[i]
		}
		norm(x, l.n1, l.b1)
		l.up.apply(x, r.up[:4*n], width)
		gelu(r.up[:4*n])
		l.down.apply(r.up[:4*n], r.z[:n], inner)
		for i := range x {
			x[i] += r.z[i]
		}
		norm(x, l.n2, l.b2)
	}
	for i := range out {
		s := m.bias
		for j, w := range m.head {
			s += w * x[i*width+j]
		}
		out[i] = s
	}
}

// Mark is one token with the chance that it belongs to an order.
type Mark struct {
	Start, End int
	P          float32
}

// slots limits how many windows are read at once, over all texts. Each one
// needs a room of its own.
var slots = make(chan struct{}, runtime.NumCPU())

// Marks reads a whole text. Each part is seen twice, with other words around it,
// and the higher value counts.
func (m *Model) Marks(text string, hidden func(rune) bool) []Mark {
	ps := m.pieces(text, hidden)
	out := make([]Mark, len(ps))
	for i, p := range ps {
		out[i] = Mark{p.start, p.end, float32(math.Inf(-1))}
	}
	var mu sync.Mutex
	var g sync.WaitGroup
	for a := 0; a == 0 && len(ps) > 0 || a < len(ps)-step; a += step {
		b := min(a+view, len(ps))
		slots <- struct{}{}
		g.Go(func() {
			defer func() { <-slots }()
			ids := make([]int32, 0, view+2)
			ids = append(ids, first)
			for _, p := range ps[a:b] {
				ids = append(ids, p.id)
			}
			ids = append(ids, last)
			z := make([]float32, len(ids))
			m.read(ids, z)
			mu.Lock()
			for i := a; i < b; i++ {
				out[i].P = max(out[i].P, z[i-a+1])
			}
			mu.Unlock()
		})
	}
	g.Wait()
	for i := range out {
		out[i].P = float32(1 / (1 + math.Exp(-float64(out[i].P))))
	}
	return out
}
