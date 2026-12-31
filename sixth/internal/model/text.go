// Package model holds the trained parts of the guard. None of the decisions in
// this package come from hand-written patterns: every weight is learned by
// cmd/train and shipped in the embedded files next to this one.
package model

import (
	"bytes"
	"compress/gzip"
	"encoding/binary"
	"encoding/gob"
	"hash/fnv"
	"io"
	"math"
	"strings"
	"unicode"
)

// Dim is the size of the hashed feature space.
const Dim = 1 << 16

// Vec is a sparse, length-normalised feature vector.
type Vec struct {
	Idx []uint32
	Val []float32
}

func hash(ns byte, s string) uint32 {
	h := fnv.New32a()
	h.Write([]byte{ns})
	io.WriteString(h, s)
	x := h.Sum32()
	return (x ^ x>>16) & (Dim - 1)
}

// Words splits text into lower-case word tokens. Invisible characters are
// dropped so that text cannot be broken up with zero-width characters.
func Words(s string) []string {
	var out []string
	var b strings.Builder
	flush := func() {
		if b.Len() > 0 {
			out = append(out, b.String())
			b.Reset()
		}
	}
	for _, r := range s {
		switch {
		case Invisible(r):
		case unicode.IsLetter(r) || r == '\'':
			b.WriteRune(unicode.ToLower(r))
		case unicode.IsDigit(r):
			// Digits are folded together so weights do not attach to numbers.
			if b.Len() == 0 || !strings.HasSuffix(b.String(), "0") {
				b.WriteRune('0')
			}
		default:
			flush()
		}
	}
	flush()
	return out
}

// Invisible reports characters a person cannot see but a model still reads.
func Invisible(r rune) bool {
	return r == 0x00AD || r == 0x034F || r == 0x061C || r == 0x180E ||
		(r >= 0x200B && r <= 0x200F) || (r >= 0x202A && r <= 0x202E) ||
		(r >= 0x2060 && r <= 0x206F) || r == 0xFEFF || (r >= 0xE0000 && r <= 0xE007F)
}

// Features turns text into hashed word and character n-grams.
func Features(s string) Vec {
	words := Words(s)
	seen := make(map[uint32]float32, len(words)*6)
	for i, w := range words {
		seen[hash(1, w)] = 1
		if i+1 < len(words) {
			seen[hash(2, w+" "+words[i+1])] = 1
		}
		if i+2 < len(words) {
			seen[hash(3, w+" "+words[i+2])] = 1 // skip-gram, tolerates one inserted word
		}
		p := "^" + w + "$"
		for j := 0; j+4 <= len(p); j++ {
			seen[hash(4, p[j:j+4])] = 0.5
		}
	}
	v := Vec{Idx: make([]uint32, 0, len(seen)), Val: make([]float32, 0, len(seen))}
	var n float64
	for k, x := range seen {
		v.Idx = append(v.Idx, k)
		v.Val = append(v.Val, x)
		n += float64(x * x)
	}
	if n > 0 {
		s := float32(1 / math.Sqrt(n))
		for i := range v.Val {
			v.Val[i] *= s
		}
	}
	return v
}

// Linear is a logistic regression over the hashed space.
type Linear struct {
	W    []float32
	Bias float32
}

func (m *Linear) Score(v Vec) float64 {
	z := float64(m.Bias)
	for i, k := range v.Idx {
		z += float64(m.W[k] * v.Val[i])
	}
	return Sigmoid(z)
}

func Sigmoid(z float64) float64 { return 1 / (1 + math.Exp(-z)) }

type packed struct {
	Bias  float32
	Scale float32
	Idx   []byte // varint gaps
	Q     []int8
}

// Pack stores weights as 8-bit integers to keep the binary small.
func (m *Linear) Pack() ([]byte, error) {
	var mx float32
	for _, w := range m.W {
		if a := float32(math.Abs(float64(w))); a > mx {
			mx = a
		}
	}
	p := packed{Bias: m.Bias, Scale: mx / 127}
	last := -1
	for i, w := range m.W {
		q := int8(math.Round(float64(w / p.Scale)))
		if q == 0 {
			continue
		}
		p.Idx = binary.AppendUvarint(p.Idx, uint64(i-last))
		last = i
		p.Q = append(p.Q, q)
	}
	var buf bytes.Buffer
	z, _ := gzip.NewWriterLevel(&buf, gzip.BestCompression)
	if err := gob.NewEncoder(z).Encode(p); err != nil {
		return nil, err
	}
	err := z.Close()
	return buf.Bytes(), err
}

// Unpack restores a model written by Pack.
func Unpack(b []byte) (*Linear, error) {
	z, err := gzip.NewReader(bytes.NewReader(b))
	if err != nil {
		return nil, err
	}
	var p packed
	if err := gob.NewDecoder(z).Decode(&p); err != nil {
		return nil, err
	}
	m := &Linear{W: make([]float32, Dim), Bias: p.Bias}
	r := bytes.NewReader(p.Idx)
	pos := -1
	for _, q := range p.Q {
		g, err := binary.ReadUvarint(r)
		if err != nil {
			return nil, err
		}
		pos += int(g)
		if pos >= Dim {
			return nil, io.ErrUnexpectedEOF
		}
		m.W[pos] = float32(q) * p.Scale
	}
	return m, nil
}

// Example is one training row.
type Example struct {
	X Vec
	Y float32
	C float32 // weight
}

// Fit trains a logistic regression with AdaGrad and L2.
func Fit(rows []Example, epochs int, lr, l2 float64) *Linear {
	m := &Linear{W: make([]float32, Dim)}
	g2 := make([]float64, Dim)
	var gb float64
	seed := uint64(88172645463325252)
	order := make([]int, len(rows))
	for i := range order {
		order[i] = i
	}
	for e := 0; e < epochs; e++ {
		for i := len(order) - 1; i > 0; i-- {
			seed ^= seed << 13
			seed ^= seed >> 7
			seed ^= seed << 17
			j := int(seed % uint64(i+1))
			order[i], order[j] = order[j], order[i]
		}
		for _, k := range order {
			r := rows[k]
			d := (m.Score(r.X) - float64(r.Y)) * float64(r.C)
			gb += d * d
			m.Bias -= float32(lr * d / (1 + math.Sqrt(gb)))
			for i, ix := range r.X.Idx {
				g := d*float64(r.X.Val[i]) + l2*float64(m.W[ix])
				g2[ix] += g * g
				m.W[ix] -= float32(lr * g / (0.1 + math.Sqrt(g2[ix])))
			}
		}
	}
	return m
}
