// Package reader runs a small transformer that marks, word by word, text that
// gives orders to an AI assistant. It is trained by train/train_reader.py and
// runs here without any library.
package reader

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	_ "embed"
	"encoding/binary"
	"io"
	"math"
	"runtime"
	"strings"
	"sync"
	"weak"
)

//go:embed reader.bin.gz
var packed []byte

// The second model reads every language, with six layers and a larger word table.
//
//go:embed many.bin.gz
var packedMany []byte

//go:embed lasting.bin.gz
var packedLasting []byte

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
	word   []int8 // one number for each byte, or
	half   []byte // two numbers for each byte
	scale  []float32
	score  []float32 // how usual each piece is; only the model for every language has it
	first  int32     // the marks for start and end
	last   int32
	pos    []float32
	n0, b0 []float32
	layers []layer
	head   []float32
	bias   float32
	known  struct {
		sync.Mutex
		marks map[[32]byte][]float32
	}
}

// Load unpacks the model on first use. It takes about a third of a second.
var Load = sync.OnceValue(func() *Model { return unpack(packed, false) })

// Many is Load for the model that reads every language.
var Many = sync.OnceValue(func() *Model { return unpack(packedMany, true) })

// file is a packed model. The programmer packed it, so an error in it is a panic.
type file struct{ *bufio.Reader }

func open(packed []byte) file {
	z, err := gzip.NewReader(bytes.NewReader(packed))
	if err != nil {
		panic(err)
	}
	return file{bufio.NewReaderSize(z, 1<<20)}
}

func (f file) raw(n int) []byte {
	b := make([]byte, n)
	if _, err := io.ReadFull(f, b); err != nil {
		panic(err)
	}
	return b
}

func (f file) num() int { return int(binary.LittleEndian.Uint32(f.raw(4))) }

func (f file) small(n int) []int8 {
	out := make([]int8, n)
	for i, x := range f.raw(n) {
		out[i] = int8(x)
	}
	return out
}

func (f file) real(n int) []float32 {
	out := make([]float32, n)
	if err := binary.Read(f, binary.LittleEndian, out); err != nil {
		panic(err)
	}
	return out
}

// asked is the model for tools. It has layers of its own and shares the word
// table of Many. Each tool is asked about once, so it may leave the memory in between.
var asked struct {
	sync.Mutex
	at weak.Pointer[Model]
}

func lasting() *Model {
	asked.Lock()
	defer asked.Unlock()
	m := asked.at.Value()
	if m == nil {
		c := *Many()
		m = &c
		m.layers = nil
		open(packedLasting).layers(m, 6)
		asked.at = weak.Make(m)
	}
	return m
}

func unpack(packed []byte, many bool) *Model {
	r := open(packed)
	m := &Model{vocab: map[string]int32{}}
	size := r.num()
	layers := r.num()
	words := r.raw(size)
	list := strings.Split(string(words), "\n")
	for i, w := range list {
		m.vocab[w] = int32(i)
	}
	m.first, m.last = first, last
	if many {
		m.first, m.last = 2, 3
		m.score = r.real(len(list))
	}
	m.scale = r.real(len(list))
	if many {
		m.half = r.raw(len(list) * width / 2)
	} else {
		m.word = r.small(len(list) * width)
	}
	r.layers(m, layers)
	return m
}

// layers reads what comes after the word table.
func (f file) layers(m *Model, n int) {
	real, small := f.real, f.small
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
	for range n {
		var l layer
		l.q, l.k, l.v, l.o = matrix(width, width), matrix(width, width), matrix(width, width), matrix(width, width)
		l.up, l.down = matrix(inner, width), matrix(width, inner)
		l.n1, l.b1, l.n2, l.b2 = real(width), real(width), real(width), real(width)
		m.layers = append(m.layers, l)
	}
	m.head = real(width)
	m.bias = real(1)[0]
}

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
	x := m.think(ids, r)
	for i := range out {
		s := m.bias
		for j, w := range m.head {
			s += w * x[i*width+j]
		}
		out[i] = s
	}
}

// Undo tells how sure it is that a tool's work is hard to undo, from its name
// in separate words and what it says about itself.
func Undo(text string) float64 {
	m := lasting()
	ids := []int32{m.first}
	for _, p := range m.pieces(text, func(rune) bool { return false }) {
		if len(ids) == 31 { // as in training
			break
		}
		ids = append(ids, p.id)
	}
	ids = append(ids, m.last)
	r := rooms.Get().(*room)
	defer rooms.Put(r)
	x := m.think(ids, r)
	z := float64(m.bias)
	for j, w := range m.head {
		var sum float64
		for i := range ids {
			sum += float64(x[i*width+j])
		}
		z += float64(w) * sum / float64(len(ids))
	}
	return 1 / (1 + math.Exp(-z))
}

// think runs all layers and returns one row of numbers for each token.
func (m *Model) think(ids []int32, r *room) []float32 {
	t := len(ids)
	n := t * width
	x := r.x[:n]
	for i, id := range ids {
		s := m.scale[id]
		pos := m.pos[i*width:][:width]
		if m.half != nil {
			for j, b := range m.half[int(id)*width/2:][:width/2] {
				x[i*width+2*j] = float32(int(b&15)-8)*s + pos[2*j]
				x[i*width+2*j+1] = float32(int(b>>4)-8)*s + pos[2*j+1]
			}
			continue
		}
		for j, v := range m.word[int(id)*width:][:width] {
			x[i*width+j] = float32(v)*s + pos[j]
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
	return x
}

// Mark is one token with the chance that it belongs to an order.
type Mark struct {
	Start, End int
	P          float32
}

// slots limits how many windows are read at once, over all texts. Each one
// needs a room of its own.
var slots = make(chan struct{}, runtime.NumCPU())

// before reads one window, or takes its marks from memory. An agent that opens
// a file again after a small change pays only for the parts that are new.
func (m *Model) before(ids []int32) []float32 {
	b := make([]byte, 4*len(ids))
	for i, id := range ids {
		binary.LittleEndian.PutUint32(b[4*i:], uint32(id))
	}
	k := sha256.Sum256(b)
	m.known.Lock()
	z, ok := m.known.marks[k]
	m.known.Unlock()
	if ok {
		return z
	}
	z = make([]float32, len(ids))
	m.read(ids, z)
	m.known.Lock()
	if m.known.marks == nil || len(m.known.marks) >= 4096 { // about 2 MB
		m.known.marks = map[[32]byte][]float32{}
	}
	m.known.marks[k] = z
	m.known.Unlock()
	return z
}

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
			ids = append(ids, m.first)
			for _, p := range ps[a:b] {
				ids = append(ids, p.id)
			}
			ids = append(ids, m.last)
			z := m.before(ids)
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
