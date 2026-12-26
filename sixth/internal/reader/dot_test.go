package reader

import (
	"math"
	"math/rand/v2"
	"testing"
)

func TestDot(t *testing.T) {
	for _, n := range []int{16, 32, 384, 1536} {
		x, w := make([]float32, n), make([]float32, 4*n)
		for i := range w {
			w[i] = rand.Float32() - .5
		}
		for i := range x {
			x[i] = rand.Float32() - .5
		}
		var a, b [4]float32
		dot4(x, w, &a)
		dot4go(x, w, &b)
		for i := range a {
			if math.Abs(float64(a[i]-b[i])) > 1e-3 {
				t.Errorf("%d: %v %v", n, a, b)
			}
		}
	}
}

func BenchmarkDot(b *testing.B) {
	x, w := make([]float32, 384), make([]float32, 4*384)
	var o [4]float32
	b.SetBytes(4 * 384)
	for range b.N {
		dot4(x, w, &o)
	}
}
